"""Offline end-to-end tests: provider.fetch_data() against canned HTML.

A fake requests-style session is injected through the provider's
`session` constructor argument, so no network access is needed.
"""

import pytest
import requests

from datetime import datetime, timedelta, timezone

from sfp_providers.affordableenergy_ca import AffordableEnergyCaProvider
from sfp_providers.citynews_ca import CityNewsCaProvider
from sfp_providers.gasbuddy_ca import GasBuddyStationProvider

class FakeResponse:
    encoding = "utf-8"

    def __init__(self, text, status_code=200, json_data=None):
        self.text = text
        self.status_code = status_code
        self._json_data = json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(str(self.status_code))

    def iter_content(self, chunk_size=1, **kwargs):
        data = self.text.encode("utf-8")
        for start in range(0, len(data), chunk_size):
            yield data[start:start + chunk_size]

    def json(self):
        if self._json_data is None:
            raise ValueError("No JSON here")
        return self._json_data


class FakeSession:
    """Maps URL -> HTML; any other URL is a 404."""

    def __init__(self, pages):
        self.pages = pages
        self.requested = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        if url in self.pages:
            return FakeResponse(self.pages[url])
        return FakeResponse("", status_code=404)

from zoneinfo import ZoneInfo

_EASTERN = ZoneInfo("America/Toronto")


def _eastern_today():
    return datetime.now(_EASTERN).date()


def _fmt_date(d):
    # "Oct 6, 2026" -- no zero-padding so it matches the site's format
    return d.strftime("%b") + " " + str(d.day) + ", " + str(d.year)


def _gaswizard_html(first, second):
    """Build a minimal gaswizard.ca/toronto-style fixture.

    first/second are (date, price, change_markup) tuples in page order.
    """
    items = []
    for d, price, extra in (first, second):
        items.append(
            '<li><div><span class="daytext">' + d.strftime("%A") + "</span> - "
            '<span class="datetext">' + _fmt_date(d) + "</span></div>"
            '<div class="fueltype"><div class="fueltitle">Regular</div>'
            '<div class="fuelprice"><span class="fuel-price-value">' + price + "</span>"
            + extra + "</div></div></li>"
        )
    return (
        '<ul class="single-city-prices "><h2 class="entry-title">Toronto</h2>'
        + "".join(items)
        + "</ul>"
    )


# Fixture modelled on the live gaswizard.ca/toronto markup. Dates are dynamic:
# the provider only trusts entries[0] when it is dated *tomorrow*.
_TODAY = _eastern_today()
GASWIZARD_TORONTO_HTML = _gaswizard_html(
    (_TODAY + timedelta(days=1), "188.9",
     '<div class="price-direction pd-up"><span class="price-text">+1&#162;</span></div>'),
    (_TODAY, "187.9",
     '<div class="price-direction pd-up"><span class="price-text">+2&#162;</span></div>'),
)


CITYNEWS_TORONTO_HTML = (
    '<a href="http://www.en-pro.com/">En-Pro</a> tells CityNews that prices '
    "are expected to fall 7 cent(s) at 12:01am on September 27, 2026 to an "
    "average of 181.9 cent(s)/litre at local stations."
)

CITYNEWS_KITCHENER_HTML = (
    '<div class="float-start">No Change</div> '
    '<a href="http://www.en-pro.com/">En-Pro</a> tells CityNews that prices '
    "are expected to remain unchanged at 12:01am on September 28, 2026 "
    "holding at an average of 181.9 cent(s)/litre at local stations."
)

def test_gaswizard_toronto_end_to_end():
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": GASWIZARD_TORONTO_HTML})
    data = AffordableEnergyCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(1.0)  # 188.9 - 187.9
    assert data["tomorrow_price"] == pytest.approx(188.9)
    assert data["current_price"] == pytest.approx(187.9)
    assert data["trend"] == "rising"
    assert data["provider_name"] == "Affordable Energy (Gas Wizard)"


def test_citynews_toronto_end_to_end():
    session = FakeSession({"https://toronto.citynews.ca/gas-prices/": CITYNEWS_TORONTO_HTML})
    data = CityNewsCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(-7.0)
    assert data["tomorrow_price"] == pytest.approx(181.9)
    assert data["current_price"] == pytest.approx(188.9)
    assert data["trend"] == "falling"


def test_citynews_kitchener_no_change_end_to_end():
    session = FakeSession({"https://kitchener.citynews.ca/gas-prices/": CITYNEWS_KITCHENER_HTML})
    data = CityNewsCaProvider("kitchener", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(0.0)
    assert data["tomorrow_price"] == pytest.approx(181.9)
    assert data["trend"] == "stable"


def test_gaswizard_layout_change_fails_soft():
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": "<html>redesigned</html>"})
    data = AffordableEnergyCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is False
    assert data["state"] is None


def test_citynews_falls_back_to_second_url_slug():
    session = FakeSession(
        {"https://toronto.citynews.ca/toronto-gas-prices/": CITYNEWS_TORONTO_HTML}
    )
    data = CityNewsCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is True
    assert session.requested == [
        "https://toronto.citynews.ca/gas-prices/",
        "https://toronto.citynews.ca/toronto-gas-prices/",
    ]


CALGARY_PAGE_HTML = """
<html><body>
<td align="center" id="gasbuddy_12661"></td>
<script src="https://df.gasbuddy.com/feed.gdf?k=KEY123&amp;ia=1&amp;i=12661"></script>
</body></html>
"""

CALGARY_FEED_JS = (
    "document.getElementById('city126610').innerHTML='Calgary';"
    "document.getElementById('price126610').innerHTML='169.1';"
    "document.getElementById('trend_img126610').src="
    "'https://df.gasbuddy.com/images/sm_trend_down.gif';"
)

CALGARY_FEED_URL = (
    "https://df.gasbuddy.com/feed.gdf?k=KEY123&ia=1&i=12661"
    "&url=calgary.citynews.ca%2Fcalgary-gas-prices%2F"
)


def test_citynews_calgary_gasbuddy_widget_end_to_end():
    session = FakeSession(
        {
            "https://calgary.citynews.ca/calgary-gas-prices/": CALGARY_PAGE_HTML,
            CALGARY_FEED_URL: CALGARY_FEED_JS,
        }
    )
    provider = CityNewsCaProvider("calgary", session=session)
    data = provider.fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(169.1)
    assert data["current_price"] == pytest.approx(169.1)
    assert data["trend"] == "falling"
    assert data["city"] == "calgary"
    # the gasbuddy layout reports a current average, not a forecast change
    assert provider.sensor_name == "Current Average Price"
    assert provider.allow_stale_on_failure is True
    # widget page slug wins over the soft-404 "gas-prices/" article
    assert session.requested[0] == "https://calgary.citynews.ca/calgary-gas-prices/"


def test_citynews_calgary_without_widget_fails_soft():
    # A Calgary page with no GasBuddy widget must not crash.
    session = FakeSession(
        {
            "https://calgary.citynews.ca/calgary-gas-prices/": "<html>no price here</html>",
            "https://calgary.citynews.ca/gas-prices/": "<html>no price here</html>",
        }
    )
    data = CityNewsCaProvider("calgary", session=session).fetch_data()

    assert data["is_valid"] is False


def test_citynews_unknown_city_does_not_fall_back_to_toronto():
    # Regression (#95): an unknown city must never show Toronto's data
    # under its own name -- and must not even fetch the Toronto page.
    session = FakeSession({"https://toronto.citynews.ca/gas-prices/": CITYNEWS_TORONTO_HTML})
    data = CityNewsCaProvider("vancouver", session=session).fetch_data()

    assert data["is_valid"] is False
    assert data["city"] == "vancouver"
    assert session.requested == []


GASWIZARD_NO_CHANGE_HTML = _gaswizard_html(
    (_TODAY + timedelta(days=1), "181.9", " ---"),
    (_TODAY, "181.9",
     '<div class="price-direction pd-down"><span class="price-text">-7&#162;</span></div>'),
)



def test_gaswizard_no_change_day_still_parses():
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": GASWIZARD_NO_CHANGE_HTML})
    data = AffordableEnergyCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(0.0)
    assert data["tomorrow_price"] == pytest.approx(181.9)
    assert data["current_price"] == pytest.approx(181.9)
    assert data["trend"] == "stable"
    assert _fmt_date(_TODAY + timedelta(days=1)) in data["effective_date_str"]


def test_gaswizard_forecast_not_published_yet(caplog):
    # Regression test: when the site's newest entry is *today* (tomorrow's
    # forecast not published yet), the provider must report invalid instead
    # of silently passing off today-vs-yesterday as the forecast change.
    html = _gaswizard_html(
        (_TODAY, "187.9", " ---"),
        (_TODAY - timedelta(days=1), "187.9",
         '<div class="price-direction pd-up"><span class="price-text">+2&#162;</span></div>'),
    )
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": html})
    data = AffordableEnergyCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is False
    assert data["state"] is None
    assert data["tomorrow_price"] is None
    # Today's price is known even without a forecast -- it powers the
    # "Today's Price" entity.
    assert data["current_price"] == pytest.approx(187.9)
    # This is a routine transient state, not an error: it must not log at
    # WARNING or above (HA surfaces those in the error-log UI).
    import logging
    assert not [
        r for r in caplog.records
        if r.name == "sfp_providers.affordableenergy_ca"
        and r.levelno >= logging.WARNING
    ]

GASBUDDY_HOME_HTML = (
    '<html><head><script>window.gbcsrf = "tok123";</script></head></html>'
)

GASBUDDY_GRAPHQL_STATION = {
    "id": "205748",
    "name": "Costco",
    "phone": "905-555-0100",
    "priceUnit": "¢/L",
    "currency": "CAD",
    "latitude": 43.94,
    "longitude": -78.83,
    "address": {
        "line1": "90 Windfields Farm Dr E",
        "line2": None,
        "locality": "Oshawa",
        "region": "ON",
        "postalCode": "L1H 0A1",
        "country": "CA",
    },
    "prices": [
        {"fuelProduct": "regular_gas", "longName": "Regular (85-87 Octane)",
         "credit": {"price": 164.9, "formattedPrice": "164.9",
                    "postedTime": "2026-10-07T18:30:00Z", "nickname": "member"},
         "cash": {"price": 164.9, "formattedPrice": "164.9",
                  "postedTime": "2026-10-07T18:30:00Z", "nickname": "member"}},
        {"fuelProduct": "premium_gas", "longName": "Premium (91-93 Octane)",
         "credit": {"price": 179.9, "formattedPrice": "179.9",
                    "postedTime": "2026-10-07T18:30:00Z", "nickname": "member"},
         "cash": {"price": 179.9, "formattedPrice": "179.9",
                  "postedTime": "2026-10-07T18:30:00Z", "nickname": "member"}},
    ],
}


class FakeGasBuddySession(FakeSession):
    """Fakes GasBuddy's GraphQL flow: GET /home (CSRF token) + POST /graphql."""

    def __init__(self, station=None, post_status=200, post_responses=None):
        super().__init__({})
        self.station = station
        self.post_status = post_status
        # Optional per-call script: list of (status, json) for the POST.
        self.post_responses = list(post_responses or [])
        self.get_count = 0
        self.post_count = 0
        self.posted_with = None  # (url, json, headers)

    def get(self, url, **kwargs):
        self.get_count += 1
        return FakeResponse(GASBUDDY_HOME_HTML)

    def post(self, url, json=None, **kwargs):
        self.post_count += 1
        self.posted_with = (url, json, kwargs.get("headers"))
        if self.post_responses:
            status, body = self.post_responses.pop(0)
            return FakeResponse("", status_code=status, json_data=body)
        return FakeResponse(
            "", status_code=self.post_status,
            json_data={"data": {"station": self.station}},
        )

@pytest.fixture(autouse=True)
def _clear_gasbuddy_station_cache():
    GasBuddyStationProvider._clear_station_cache()
    yield
def test_gasbuddy_shares_one_fetch_across_grades_for_same_station():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    GasBuddyStationProvider("205748", "regular", session=session).fetch_data()
    GasBuddyStationProvider("205748", "premium", session=session).fetch_data()
    assert session.post_count == 1  # 同一站点，第二次该吃缓存
    assert session.get_count == 1  # CSRF token 也只取一次


def test_gasbuddy_rate_limited_fails_soft():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION, post_status=429)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_station_end_to_end():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(164.9)
    assert data["current_price"] == pytest.approx(164.9)
    assert data["tomorrow_price"] is None
    assert data["station_name"] == "Costco"
    assert data["city"] == "Oshawa"
    assert data["phone"] == "905-555-0100"
    assert data["latitude"] == pytest.approx(43.94)
    assert data["longitude"] == pytest.approx(-78.83)

    url, payload, headers = session.posted_with
    assert url == "https://www.gasbuddy.com/graphql"
    assert payload["operationName"] == "GetStation"
    assert payload["variables"] == {"id": "205748"}
    assert "GetStation" in payload["query"]
    assert headers["gbcsrf"] == "tok123"


def test_gasbuddy_amount_reported_as_cents_per_litre():
    """Price is already in cents/L (e.g. 168.9) -- pass it through raw
    with the \u00a2/L unit; never divide."""
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"]["price"] = 168.9
    session = FakeGasBuddySession(station)
    provider = GasBuddyStationProvider("205748", session=session)
    data = provider.fetch_data()

    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(168.9)
    assert data["current_price"] == pytest.approx(168.9)
    assert provider.native_unit_of_measurement == "\u00a2/L"


def test_gasbuddy_zero_price_is_valid():
    """Regression (#96): 0.0 is a present price, not 'no price' -- the
    or-chain must distinguish None (missing) from 0 (present), and keep
    the credit entry's postedTime that belongs to that 0 price."""
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"] = {
        "price": 0.0, "formattedPrice": "0.0",
        "postedTime": "2026-10-07T19:00:00Z", "nickname": "member",
    }
    station["prices"][0]["cash"] = {
        "price": 150.0, "formattedPrice": "150.0",
        "postedTime": "2026-10-07T18:00:00Z", "nickname": "member",
    }
    session = FakeGasBuddySession(station)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["current_price"] == pytest.approx(0.0)
    assert "2026-10-07T19:00:00Z" in data["last_reported_str"]


def test_gasbuddy_zero_cash_price_used_when_credit_missing():
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"] = {"price": None, "postedTime": None}
    station["prices"][0]["cash"] = {
        "price": 0.0, "formattedPrice": "0.0",
        "postedTime": "2026-10-07T18:00:00Z", "nickname": "member",
    }
    session = FakeGasBuddySession(station)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["current_price"] == pytest.approx(0.0)


def test_gasbuddy_both_prices_missing_is_invalid():
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"] = {"price": None, "postedTime": None}
    station["prices"][0]["cash"] = {"price": None, "postedTime": None}
    session = FakeGasBuddySession(station)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()

    assert data["is_valid"] is False


def _gasbuddy_with_credit_price(price):
    """Station payload whose regular credit price is *price* (any JSON value)."""
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"] = {
        "price": price, "formattedPrice": str(price),
        "postedTime": "2026-10-07T18:30:00Z", "nickname": "member",
    }
    station["prices"][0]["cash"] = {
        "price": None, "formattedPrice": None,
        "postedTime": None, "nickname": None,
    }
    return station


def test_gasbuddy_string_price_is_invalid():
    """Regression (security audit F3): a non-numeric string price used
    to become the sensor state verbatim."""
    session = FakeGasBuddySession(_gasbuddy_with_credit_price("CANARY-PRICE"))
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False
    assert data["state"] is None


def test_gasbuddy_list_price_is_invalid():
    """Regression (security audit F3): a JSON array is not a price."""
    session = FakeGasBuddySession(_gasbuddy_with_credit_price(["CANARY-PRICE"]))
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False
    assert data["state"] is None


def test_gasbuddy_bool_price_is_invalid():
    """JSON true is not 1.0 ¢/L -- bool is rejected before float()."""
    session = FakeGasBuddySession(_gasbuddy_with_credit_price(True))
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_implausible_price_is_invalid():
    """A price far above any Canadian pump price is a broken payload."""
    session = FakeGasBuddySession(_gasbuddy_with_credit_price(9999.9))
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_numeric_string_price_is_coerced():
    """A numeric string still coerces via float() -- only non-numeric
    or non-scalar values are rejected."""
    session = FakeGasBuddySession(_gasbuddy_with_credit_price("164.9"))
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is True
    assert data["current_price"] == pytest.approx(164.9)


def test_gasbuddy_garbage_credit_price_does_not_fall_back_to_cash():
    """Credit stays authoritative when present: a garbage credit price
    invalidates the payload instead of silently switching to cash."""
    import copy
    station = copy.deepcopy(GASBUDDY_GRAPHQL_STATION)
    station["prices"][0]["credit"] = {
        "price": "CANARY-PRICE", "formattedPrice": "CANARY-PRICE",
        "postedTime": "2026-10-07T18:30:00Z", "nickname": "member",
    }
    session = FakeGasBuddySession(station)
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_missing_station_fails_soft():
    session = FakeGasBuddySession(None)
    data = GasBuddyStationProvider("999999", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_graphql_errors_fail_soft():
    session = FakeGasBuddySession(
        GASBUDDY_GRAPHQL_STATION,
        post_responses=[(200, {"errors": [{"message": "boom"}]})],
    )
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_missing_grade_fails_soft():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)  # regular + premium only
    data = GasBuddyStationProvider("205748", "diesel", session=session).fetch_data()
    assert data["is_valid"] is False


def test_gasbuddy_refreshes_stale_token_on_403_then_succeeds():
    """A 403 on the first POST drops the CSRF token and retries once
    with a fresh one -- the Cloudflare-challenge recovery path."""
    session = FakeGasBuddySession(
        GASBUDDY_GRAPHQL_STATION,
        post_responses=[
            (403, None),
            (200, {"data": {"station": GASBUDDY_GRAPHQL_STATION}}),
        ],
    )
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(164.9)
    assert session.post_count == 2
    assert session.get_count == 2  # token refetched after the 403


def test_gasbuddy_csrf_token_extraction():
    from sfp_providers.gasbuddy_ca import _extract_csrf_token
    assert _extract_csrf_token(GASBUDDY_HOME_HTML) == "tok123"
    assert _extract_csrf_token("<html>no token here</html>") is None
    assert _extract_csrf_token("") is None


def test_gasbuddy_force_refresh_bypasses_shared_station_cache():
    """Manual refresh must hit the network even when the shared
    per-station JSON cache is still warm -- otherwise the refresh button
    is a no-op for up to 20 minutes."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    provider.get_data()  # warms both the TTL cache and the shared station cache
    assert session.post_count == 1

    provider.get_data()  # TTL cache hit -- no network
    assert session.post_count == 1

    provider.get_data(force_refresh=True)  # must bypass BOTH cache layers
    assert session.post_count == 2


def test_check_station_grades_all_offered():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", "regular", session=session)
    valid, missing = provider.check_station_grades(["regular", "premium"])
    assert valid is True
    assert missing == []
    assert session.post_count == 1  # one request covers all grades


def test_check_station_grades_reports_missing_grade():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)  # regular + premium only
    provider = GasBuddyStationProvider("205748", "regular", session=session)
    valid, missing = provider.check_station_grades(["regular", "diesel"])
    assert valid is True
    assert missing == ["diesel"]


def test_check_station_grades_invalid_station():
    session = FakeGasBuddySession(None)
    provider = GasBuddyStationProvider("999999", "regular", session=session)
    valid, missing = provider.check_station_grades(["regular"])
    assert valid is False


def test_cache_hit_marks_status_ok_not_unknown():
    """Regression: in steady state every poll is served from the TTL cache
    (no network attempt), which used to leave last_fetch_status None -- so
    the per-device "Update status" sensor sat at Unknown indefinitely
    (seen live next to a healthy "Last updated")."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    provider.get_data()  # real fetch
    assert session.post_count == 1

    # Simulate "after a restart": status unknown, cache hydrated and fresh.
    provider._last_fetch_status = None
    provider._last_attempt_at = datetime.now(timezone.utc)

    data = provider.get_data()
    assert data["from_cache"] is True
    assert session.post_count == 1  # no network attempt...
    assert provider.last_fetch_status == "ok"  # ...but the serving was healthy
    assert provider.last_fetch_was_forced is False


def test_merge_fetch_cache_slot_keeps_other_entries_slots():
    """Regression: the old full-overwrite save let one config entry's
    stale in-memory snapshot wipe another entry's persisted slots
    (seen live: a warm GasBuddy slot vanished across restarts, leaving
    the price sensor at Unknown with nothing to fall back on)."""
    from sfp_providers.base import merge_fetch_cache_slot
    on_disk = {"gasbuddy:191273:regular": {"data": {"state": 165.9}, "fetched_at": 1.0}}
    slot = {"data": {"state": 1.0}, "fetched_at": 2.0}
    merged = merge_fetch_cache_slot(dict(on_disk), "affordableenergy_ca:toronto", slot)
    assert merged["gasbuddy:191273:regular"]["data"]["state"] == 165.9
    assert merged["affordableenergy_ca:toronto"]["data"]["state"] == 1.0


def test_merge_fetch_cache_slot_incoming_wins_on_overlap():
    """Only the owning entry ever writes its own provider key, and its
    fresh slot is always the freshest for that key."""
    from sfp_providers.base import merge_fetch_cache_slot
    on_disk = {"gasbuddy:191273:regular": {"data": {"state": 160.0}, "fetched_at": 1.0}}
    slot = {"data": {"state": 165.9}, "fetched_at": 2.0}
    merged = merge_fetch_cache_slot(dict(on_disk), "gasbuddy:191273:regular", slot)
    assert merged["gasbuddy:191273:regular"]["data"]["state"] == 165.9


def test_interleaved_entry_saves_do_not_roll_back_each_other():
    """Regression: callers used to pass their whole setup-time snapshot
    to the merge, so entry A's save reverted entry B's slot to the
    stale copy A loaded at setup (merge ``update`` overwrites, it does
    not only add). Saving only the caller's own slot -- the merge API
    now takes a single key/slot, so a whole snapshot cannot be passed
    -- keeps both entries' fresh values regardless of save order."""
    from sfp_providers.base import merge_fetch_cache_slot
    on_disk = {
        "a": {"data": {"state": 1.0}, "fetched_at": 1.0},
        "b": {"data": {"state": 1.0}, "fetched_at": 1.0},
    }
    # B polls and saves its own slot; A (whose snapshot still holds
    # b=1.0) polls afterwards and saves only its own slot.
    on_disk = merge_fetch_cache_slot(
        on_disk, "b", {"data": {"state": 2.0}, "fetched_at": 2.0})
    on_disk = merge_fetch_cache_slot(
        on_disk, "a", {"data": {"state": 2.0}, "fetched_at": 3.0})
    assert on_disk["a"]["data"]["state"] == 2.0
    assert on_disk["b"]["data"]["state"] == 2.0


# 追加到 tests/test_providers.py

def test_all_provider_modules_import_cleanly():
    """Guards against NameError-in-annotations bugs that Python 3.14's
    deferred annotation evaluation (PEP 649) can silently mask -- this
    failed to catch citynews_ca.py using Dict/List/Optional/Tuple
    without importing them, since nothing introspected the annotations."""
    import importlib
    for module_name in (
        "base", "vendor_widgets", "citynews_ca",
        "affordableenergy_ca", "gasbuddy_ca", "nrcan_gc_ca",
    ):
        importlib.import_module(f"sfp_providers.{module_name}")

class FakeTextPostSession(FakeSession):
    """POST returns a plain-text (non-JSON) response, simulating a bot-block page."""

    def __init__(self, text="<html>blocked</html>"):
        super().__init__({})
        self.text_response = text

    def post(self, url, data=None, **kwargs):
        resp = FakeResponse(self.text_response)

        def _raise_json_error():
            import json
            raise json.JSONDecodeError("Expecting value", self.text_response, 0)

        resp.json = _raise_json_error
        return resp

def test_gasbuddy_non_json_response_fails_soft():
    session = FakeTextPostSession()
    data = GasBuddyStationProvider("205748", session=session).fetch_data()
    assert data["is_valid"] is False

def test_city_lists_are_well_formed():
    """Cheap, no-network sanity check on each provider's own city list."""
    from sfp_providers.affordableenergy_ca import AffordableEnergyCaProvider
    from sfp_providers.citynews_ca import CityNewsCaProvider
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider

    for provider_cls in (CityNewsCaProvider, AffordableEnergyCaProvider,
                         NrcanGcCaProvider):
        cities = provider_cls.get_supported_cities()
        assert cities, f"{provider_cls.__name__} returned an empty city list"
        assert len(cities) == len(set(cities)), f"{provider_cls.__name__} has duplicate cities"
        assert all(c == c.lower() for c in cities), f"{provider_cls.__name__} has non-lowercase city slugs"


# ---------------------------------------------------------------------------
# Fetch-cache (provider.get_data) tests -- all offline via injected sessions.
# ---------------------------------------------------------------------------

def _valid_gaswizard_provider(session=None):
    session = session or FakeSession(
        {"https://gaswizard.ca/gas-prices/toronto/": GASWIZARD_TORONTO_HTML}
    )
    provider = AffordableEnergyCaProvider("toronto", session=session)
    provider.cache_ttl = timedelta(minutes=60)
    return provider, session


def test_get_data_caches_within_ttl():
    provider, session = _valid_gaswizard_provider()
    first = provider.get_data()
    assert first["is_valid"] is True
    assert first["from_cache"] is False

    second = provider.get_data()
    assert second["is_valid"] is True
    assert second["from_cache"] is True
    assert len(session.requested) == 1  # second call hit no network


def test_get_data_refetches_after_ttl():
    provider, session = _valid_gaswizard_provider()
    provider.get_data()
    # Pretend the last attempt was 2h ago.
    provider._last_attempt_at = datetime.now(timezone.utc) - timedelta(hours=2)
    data = provider.get_data()
    assert data["from_cache"] is False
    assert len(session.requested) == 2


def test_get_data_force_refresh_bypasses_cache():
    provider, session = _valid_gaswizard_provider()
    provider.get_data()
    data = provider.get_data(force_refresh=True)
    assert data["from_cache"] is False
    assert len(session.requested) == 2


def test_get_data_failed_fetch_without_cache_returns_invalid():
    class _FailSession(FakeSession):
        def get(self, url, **kwargs):
            self.requested.append(url)
            return FakeResponse("", status_code=500)

    provider = AffordableEnergyCaProvider("toronto", session=_FailSession({}))
    provider.cache_ttl = timedelta(minutes=60)
    data = provider.get_data()
    assert data["is_valid"] is False
    assert "stale" not in data


def test_gaswizard_does_not_serve_stale_forecast():
    # Warm the cache with a valid forecast, then the site stops publishing
    # tomorrow's entry: must stay invalid/unknown, never a stale forecast.
    provider, _ = _valid_gaswizard_provider()
    assert provider.get_data()["is_valid"] is True

    today_only = _gaswizard_html(
        (_TODAY, "187.9", " ---"),
        (_TODAY - timedelta(days=1), "187.9", " ---"),
    )
    provider._session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": today_only})
    provider._last_attempt_at = None  # force a real refetch
    data = provider.get_data()
    assert data["is_valid"] is False
    assert "stale" not in data


def test_gasbuddy_serves_stale_price_on_rate_limit():
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", "regular", session=session)
    provider.cache_ttl = timedelta(minutes=30)
    first = provider.get_data()
    assert first["is_valid"] is True
    assert first["state"] == pytest.approx(164.9)

    class _RateLimitedSession(FakeGasBuddySession):
        def post(self, url, json=None, **kwargs):
            self.post_count += 1
            return FakeResponse("", status_code=429)

    provider._session = _RateLimitedSession(None)
    GasBuddyStationProvider._clear_station_cache()  # force the POST to run
    provider._last_attempt_at = None
    second = provider.get_data()
    assert second["is_valid"] is True
    assert second["stale"] is True
    assert second["from_cache"] is True
    assert second["state"] == pytest.approx(164.9)


@pytest.mark.parametrize("status_code", [403, 429])
def test_fetch_status_rate_limited(status_code):
    """HTTP 429 (and 403 used for bot-protection) is tracked distinctly
    from generic failures, and the internal flag never leaks into the
    payload that becomes entity attributes."""

    class _LimitedSession(FakeGasBuddySession):
        def post(self, url, json=None, **kwargs):
            return FakeResponse("", status_code=status_code)

    GasBuddyStationProvider._clear_station_cache()
    provider = GasBuddyStationProvider("205748", session=_LimitedSession(None))
    provider.cache_ttl = timedelta(minutes=30)
    data = provider.get_data(force_refresh=True)
    assert data["is_valid"] is False
    assert provider.last_fetch_status == "rate_limited"
    assert "rate_limited" not in data


def test_fetch_status_ok_on_success():
    GasBuddyStationProvider._clear_station_cache()
    provider = GasBuddyStationProvider(
        "205748", session=FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    )
    assert provider.last_fetch_status is None  # no attempt yet
    data = provider.get_data(force_refresh=True)
    assert data["is_valid"] is True
    assert provider.last_fetch_status == "ok"


def test_fetch_status_error_on_server_error():
    class _BrokenSession(FakeGasBuddySession):
        def post(self, url, json=None, **kwargs):
            return FakeResponse("", status_code=500)

    GasBuddyStationProvider._clear_station_cache()
    provider = GasBuddyStationProvider("205748", session=_BrokenSession(None))
    provider.cache_ttl = timedelta(minutes=30)
    data = provider.get_data(force_refresh=True)
    assert data["is_valid"] is False
    assert provider.last_fetch_status == "error"


def test_rate_limited_records_whether_forced():
    """The threshold-hint is only shown for *automatic* polls -- a manual
    press that hits the limit needs no such suggestion."""

    class _LimitedSession(FakeGasBuddySession):
        def post(self, url, json=None, **kwargs):
            return FakeResponse("", status_code=429)

    GasBuddyStationProvider._clear_station_cache()
    provider = GasBuddyStationProvider("205748", session=_LimitedSession(None))
    provider.cache_ttl = timedelta(minutes=30)

    provider.get_data(force_refresh=True)
    assert provider.last_fetch_status == "rate_limited"
    assert provider.last_fetch_was_forced is True

    GasBuddyStationProvider._clear_station_cache()
    provider._last_attempt_at = None  # force another real attempt
    provider.get_data()
    assert provider.last_fetch_status == "rate_limited"
    assert provider.last_fetch_was_forced is False


def test_source_url_defaults_to_none():
    """A provider with no stable per-device URL reports None."""
    from sfp_providers.base import BaseFuelPriceProvider

    class _NoUrlProvider(BaseFuelPriceProvider):
        @property
        def name(self):
            return "No URL"

        def _parse_data(self):
            return {"is_valid": True}

    assert _NoUrlProvider("toronto").source_url is None


def test_gasbuddy_source_url_points_at_station_page():
    # Pattern live-verified: /station/<id> renders the station's page.
    assert (
        GasBuddyStationProvider("191273").source_url
        == "https://www.gasbuddy.com/station/191273"
    )


def test_gaswizard_source_url_points_at_city_page():
    assert (
        AffordableEnergyCaProvider("toronto").source_url
        == "https://gaswizard.ca/gas-prices/toronto/"
    )
    # Unknown city uses its own name as slug (e.g. newly discovered sitemap
    # cities not yet in the curated map), like _parse_data does.
    assert (
        AffordableEnergyCaProvider("atlantis").source_url
        == "https://gaswizard.ca/gas-prices/atlantis/"
    )


def test_citynews_source_url_remembers_winning_page():
    provider = CityNewsCaProvider("toronto")
    assert provider.source_url is None  # nothing parsed yet

    session = FakeSession({"https://toronto.citynews.ca/gas-prices/": CITYNEWS_TORONTO_HTML})
    provider = CityNewsCaProvider("toronto", session=session)
    data = provider.fetch_data()
    assert data["is_valid"] is True
    assert provider.source_url == "https://toronto.citynews.ca/gas-prices/"


def test_summarize_fetch_status_priority():
    from sfp_providers.base import summarize_fetch_status

    assert summarize_fetch_status(["ok", "ok"]) == "ok"
    assert summarize_fetch_status(["ok", "rate_limited"]) == "rate_limited"
    assert summarize_fetch_status(["ok", "error"]) == "error"
    assert summarize_fetch_status(["rate_limited", "error"]) == "rate_limited"
    assert summarize_fetch_status([None, None]) is None
    assert summarize_fetch_status([]) is None


def test_gasbuddy_cache_key_includes_grade():
    a = GasBuddyStationProvider("205748", "regular")
    b = GasBuddyStationProvider("205748", "premium")
    assert a.cache_key != b.cache_key


def test_fresh_cache_slot_only_for_real_fetches():
    """The persist rule shared by setup-preview and sensor updates."""
    from sfp_providers.base import fresh_cache_slot

    provider = GasBuddyStationProvider("205748", session=FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION))
    before = datetime.now(timezone.utc).timestamp()
    slot = fresh_cache_slot(provider, {"is_valid": True, "state": 164.9})
    assert slot is not None
    assert slot["data"] == {"is_valid": True, "state": 164.9}
    assert before <= slot["fetched_at"] <= datetime.now(timezone.utc).timestamp()

    # TTL-cache hits, invalid payloads and empty data are never persisted.
    assert fresh_cache_slot(provider, {"is_valid": True, "from_cache": True}) is None
    assert fresh_cache_slot(provider, {"is_valid": False}) is None
    assert fresh_cache_slot(provider, None) is None
    assert fresh_cache_slot(provider, {}) is None


def test_fresh_cache_slot_persists_tomorrow_pending():
    """#78: a healthy serving with is_valid=False (GasWizard mornings)
    must still be persisted, or the on-disk slot -- and "Last updated"
    after a restart -- goes stale every day until the evening publish."""
    from sfp_providers.base import fresh_cache_slot

    provider = GasBuddyStationProvider("205748", session=FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION))
    # Healthy serving: last attempt ok, fresh today's price, but the
    # forecast isn't published yet (is_valid False).
    provider._last_fetch_status = "ok"
    slot = fresh_cache_slot(provider, {"is_valid": False, "current_price": 175.9})
    assert slot is not None
    assert slot["data"]["current_price"] == 175.9

    # Same payload shape after a failed attempt: not persisted.
    provider._last_fetch_status = "error"
    assert fresh_cache_slot(provider, {"is_valid": False, "current_price": 175.9}) is None
    provider._last_fetch_status = "rate_limited"
    assert fresh_cache_slot(provider, {"is_valid": False}) is None


def test_last_successful_fetch_tracks_fetches():
    """Drives the per-device "Last updated" timestamp sensor."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    assert provider.last_successful_fetch is None

    before = datetime.now(timezone.utc)
    data = provider.get_data()
    after = datetime.now(timezone.utc)
    assert data["is_valid"] is True
    assert before <= provider.last_successful_fetch <= after

    # A within-TTL cached read must NOT move the stamp.
    stamp = provider.last_successful_fetch
    provider.get_data()
    assert provider.last_successful_fetch == stamp


def test_last_successful_fetch_restored_from_persisted_cache():
    """After a restart, "Last updated" shows the persisted fetch time."""
    provider = GasBuddyStationProvider("205748", session=FakeGasBuddySession(None))
    ts = datetime(2026, 10, 7, 7, 30, tzinfo=timezone.utc)
    provider.hydrate_cache({"is_valid": True}, ts)
    assert provider.last_successful_fetch == ts


def test_hydrate_cache_serves_without_network():
    provider = AffordableEnergyCaProvider("toronto", session=FakeSession({}))
    provider.cache_ttl = timedelta(minutes=60)
    provider.hydrate_cache({"is_valid": True, "state": 1.5}, datetime.now(timezone.utc))
    data = provider.get_data()
    assert data["from_cache"] is True
    assert data["state"] == 1.5


def test_gaswizard_matches_entries_by_date_not_position():
    # Even if the page listed entries out of order, today/tomorrow must be
    # picked by their calendar date.
    html = _gaswizard_html(
        (_TODAY, "187.9", " ---"),
        (_TODAY + timedelta(days=1), "188.9",
         '<div class="price-direction pd-up"><span class="price-text">+1&#162;</span></div>'),
    )
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": html})
    data = AffordableEnergyCaProvider("toronto", session=session).fetch_data()

    assert data["is_valid"] is True
    assert data["current_price"] == pytest.approx(187.9)
    assert data["tomorrow_price"] == pytest.approx(188.9)
    assert data["state"] == pytest.approx(1.0)


# --- city_has_prices / filter_cities_with_prices ---

def _patched_session(monkeypatch, pages):
    """Patch CityNewsCaProvider._build_session to return a FakeSession."""
    session = FakeSession(pages)
    monkeypatch.setattr(
        CityNewsCaProvider, "_build_session", classmethod(lambda cls: session)
    )
    return session


def test_city_has_prices_forecast_layout(monkeypatch):
    _patched_session(
        monkeypatch, {"https://toronto.citynews.ca/gas-prices/": CITYNEWS_TORONTO_HTML}
    )
    assert CityNewsCaProvider.city_has_prices("toronto") is True


def test_city_has_prices_gasbuddy_layout(monkeypatch):
    _patched_session(
        monkeypatch,
        {"https://calgary.citynews.ca/calgary-gas-prices/": CALGARY_PAGE_HTML},
    )
    assert CityNewsCaProvider.city_has_prices("calgary") is True


def test_city_has_prices_soft404_excluded(monkeypatch):
    # Edmonton: both candidates are soft-404s to old articles, no markers.
    article = "<html><head><title>Edmonton has some of the lowest gas prices</title></head><body>news</body></html>"
    _patched_session(
        monkeypatch,
        {
            "https://edmonton.citynews.ca/gas-prices/": article,
            "https://edmonton.citynews.ca/edmonton-gas-prices/": article,
        },
    )
    assert CityNewsCaProvider.city_has_prices("edmonton") is False


def test_city_has_prices_defaults_true():
    # Providers without a probe keep everything.
    assert GasBuddyStationProvider.city_has_prices("whatever") is True


def test_filter_cities_with_prices_drops_and_fail_opens(monkeypatch):
    from sfp_providers.base import filter_cities_with_prices

    def fake_has_prices(city):
        if city == "boom":
            raise RuntimeError("probe blew up")
        return city != "edmonton"

    monkeypatch.setattr(
        CityNewsCaProvider,
        "city_has_prices",
        classmethod(lambda cls, city, session=None: fake_has_prices(city)),
    )
    monkeypatch.setattr(
        CityNewsCaProvider, "verified_cities", classmethod(lambda cls: frozenset())
    )
    monkeypatch.setattr("sfp_providers.base._PROBE_DELAY_SECONDS", 0)
    result = filter_cities_with_prices(
        CityNewsCaProvider, ["toronto", "edmonton", "boom", "calgary"]
    )
    assert result == ["toronto", "boom", "calgary"]


def test_gaswizard_gta_end_to_end():
    # GTA is a first-class city on gaswizard.ca (its own /gta page with
    # the same single-city-prices markup); live-verified Oct 9 2026.
    html = _gaswizard_html(
        (_TODAY + timedelta(days=1), "182.9",
         '<div class="price-direction pd-down"><span class="price-text">-3&#162;</span></div>'),
        (_TODAY, "185.9",
         '<div class="price-direction pd-down"><span class="price-text">-2&#162;</span></div>'),
    )
    session = FakeSession({"https://gaswizard.ca/gas-prices/gta/": html})
    provider = AffordableEnergyCaProvider("gta", session=session)
    assert provider.source_url == "https://gaswizard.ca/gas-prices/gta/"

    data = provider.fetch_data()
    assert data["is_valid"] is True
    assert data["state"] == pytest.approx(-3.0)  # 182.9 - 185.9
    assert data["tomorrow_price"] == pytest.approx(182.9)
    assert data["current_price"] == pytest.approx(185.9)
    assert data["trend"] == "falling"


def test_gaswizard_supported_cities_includes_gta():
    cities = AffordableEnergyCaProvider.get_supported_cities()
    assert "gta" in cities
    assert {"toronto", "mississauga", "vancouver-gas-prices", "calgary", "ottawa", "montreal"} <= set(cities)


def test_cache_hit_preserves_failed_status():
    """Regression: a TTL cache hit after a FAILED fetch must not whitewash
    the status back to "ok" -- otherwise the per-device "Update status"
    sensor reads OK for hours while the source is down (seen live: Calgary
    "Last updated 7 hours ago" next to a bogus OK)."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    provider.get_data()  # real fetch -> ok
    assert provider.last_fetch_status == "ok"

    # Simulate a failed fetch: fresh attempt, invalid result.
    provider._last_attempt_at = datetime.now(timezone.utc)
    provider._last_fetch_status = "error"

    data = provider.get_data()  # TTL cache hit, no network
    assert data["from_cache"] is True
    assert session.post_count == 1
    assert provider.last_fetch_status == "error"  # still honest


def test_cache_hit_after_rate_limit_keeps_suggestion_signal():
    """Same masking bug, rate-limited variant: the sensor's "raise the
    cache threshold" hint keys off last_fetch_status == "rate_limited",
    so a cache hit must not clear it either."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    provider.get_data()

    provider._last_attempt_at = datetime.now(timezone.utc)
    provider._last_fetch_status = "rate_limited"

    provider.get_data()  # cache hit
    assert provider.last_fetch_status == "rate_limited"


def test_hydrate_cache_marks_status_ok():
    """Regression: after a restart the provider hydrates its cache but
    last_fetch_status stayed None, so the per-device "Update status"
    sensor read Unknown until the first poll -- even though valid data
    was being served (seen live in the device Activity log: Unknown right
    after a restart, self-correcting to OK on the next poll)."""
    session = FakeGasBuddySession(GASBUDDY_GRAPHQL_STATION)
    provider = GasBuddyStationProvider("205748", session=session)
    provider.get_data()
    assert provider.last_fetch_status == "ok"

    fresh = GasBuddyStationProvider("205748", session=session)
    assert fresh.last_fetch_status is None
    fresh.hydrate_cache(
        {"state": 165.9, "is_valid": True},
        datetime.now(timezone.utc) - timedelta(minutes=39),
    )
    assert fresh.last_fetch_status == "ok"
    assert fresh.last_successful_fetch is not None


def test_supports_forecast_flags():
    """Issue #61: only forecast-capable providers get a Buy-now sensor."""
    # Forecast layouts.
    assert CityNewsCaProvider("toronto").supports_forecast is True
    assert CityNewsCaProvider("ottawa").supports_forecast is True
    assert CityNewsCaProvider("kitchener").supports_forecast is True
    assert AffordableEnergyCaProvider("toronto").supports_forecast is True
    # Current-snapshot layouts: never a forecast.
    assert CityNewsCaProvider("calgary").supports_forecast is False
    assert CityNewsCaProvider("halifax").supports_forecast is False
    assert GasBuddyStationProvider("205748").supports_forecast is False


def test_gaswizard_static_city_list():
    """Issue #53: 49 verified slugs, sorted, Burnaby excluded."""
    from sfp_providers.affordableenergy_ca import CITY_MAP

    cities = AffordableEnergyCaProvider.get_supported_cities()
    assert len(cities) == 49
    assert cities == sorted(cities)
    assert "burnaby" not in cities
    assert "toronto" in cities and "gta" in cities
    # legacy config key still resolves (entries created before v2.5.0)
    assert CITY_MAP["vancouver"] == "vancouver-gas-prices"


def test_gaswizard_discover_cities(monkeypatch):
    sitemap = """<?xml version="1.0"?><urlset>
    <url><loc>https://gaswizard.ca/gas-prices/toronto/</loc></url>
    <url><loc>https://gaswizard.ca/gas-prices/burnaby/</loc></url>
    </urlset>"""

    class S:
        def get(self, url, **kw):
            assert url == "https://gaswizard.ca/gas-prices-sitemap.xml"
            return FakeResponse(sitemap)

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    assert AffordableEnergyCaProvider.discover_cities() == {
        "burnaby": "burnaby",
        "toronto": "toronto",
    }


def test_gaswizard_discover_cities_failure_returns_none(monkeypatch):
    class S:
        def get(self, url, **kw):
            raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    assert AffordableEnergyCaProvider.discover_cities() is None


def test_gaswizard_discover_cities_midstream_failure_returns_none(monkeypatch):
    """A download that dies mid-stream (ChunkedEncodingError raised by
    iter_content, after the headers succeeded) is a fetch failure like
    any other: discover_cities must fall back to None, not propagate."""

    class BrokenStreamResponse:
        encoding = "utf-8"

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=1, **kwargs):
            yield b"<urlset><url>"
            raise requests.exceptions.ChunkedEncodingError("stream died")

    class S:
        def get(self, url, **kw):
            return BrokenStreamResponse()

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    assert AffordableEnergyCaProvider.discover_cities() is None


def test_gaswizard_city_has_prices_probe(monkeypatch):
    good = (
        '<ul class="single-city-prices "><li><div>'
        '<span class="daytext">Monday</span> - '
        '<span class="datetext">Oct 12, 2026</span></div>'
        '<div class="fueltype"><div class="fueltitle">Regular</div>'
        '<div class="fuelprice"><span class="fuel-price-value">181.9</span>'
        "</div></div></li></ul>"
    )
    pages = {
        "https://gaswizard.ca/gas-prices/toronto/": good,
        "https://gaswizard.ca/gas-prices/burnaby/": '<ul class="single-city-prices "></ul>',
    }

    class S:
        def get(self, url, **kw):
            return FakeResponse(pages[url])

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    assert AffordableEnergyCaProvider.city_has_prices("toronto") is True
    assert AffordableEnergyCaProvider.city_has_prices("burnaby") is False


def test_gaswizard_city_has_prices_propagates_network_error(monkeypatch):
    """Fail-open is handled by filter_cities_with_prices, so propagate."""

    class S:
        def get(self, url, **kw):
            raise requests.exceptions.ConnectionError("down")

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    with pytest.raises(requests.exceptions.ConnectionError):
        AffordableEnergyCaProvider.city_has_prices("toronto")


def test_gaswizard_source_url_canonical():
    p = AffordableEnergyCaProvider("toronto")
    assert p.source_url == "https://gaswizard.ca/gas-prices/toronto/"
    legacy = AffordableEnergyCaProvider("vancouver")
    assert legacy.source_url == "https://gaswizard.ca/gas-prices/vancouver-gas-prices/"
    future = AffordableEnergyCaProvider("some-future-city")
    assert future.source_url == "https://gaswizard.ca/gas-prices/some-future-city/"


def test_gaswizard_forecast_not_published_yet_is_healthy_serving(caplog):
    # get_data() (the path sensors actually use) must treat "forecast not
    # published yet" as a healthy partial serving, not a failure:
    # status ok, timestamp set, today's price cached -- only the
    # forecast sensors stay unknown. (Live: "Last updated Unknown" next
    # to a fresh Today's Price every afternoon.)
    import logging

    html = _gaswizard_html(
        (_TODAY, "187.9", " ---"),
        (_TODAY - timedelta(days=1), "187.9",
         '<div class="price-direction pd-up"><span class="price-text">+2&#162;</span></div>'),
    )
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": html})
    provider = AffordableEnergyCaProvider("toronto", session=session)
    with caplog.at_level(logging.INFO):
        data = provider.get_data()

    assert data["is_valid"] is False
    assert data["current_price"] == pytest.approx(187.9)
    assert data["tomorrow_price"] is None
    assert data["from_cache"] is False
    # Internal flag must not leak into entity attributes.
    assert "tomorrow_pending" not in data
    assert provider.last_fetch_status == "ok"
    assert provider.last_successful_fetch is not None
    assert not [
        r for r in caplog.records
        if r.name == "sfp_providers.base" and r.levelno >= logging.WARNING
    ]


def test_gaswizard_genuine_parse_failure_still_errors(caplog):
    # A page with no dated entries at all is a genuine failure: it must
    # NOT take the tomorrow_pending healthy path.
    import logging

    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": "<html></html>"})
    provider = AffordableEnergyCaProvider("toronto", session=session)
    with caplog.at_level(logging.INFO):
        data = provider.get_data()

    assert data["is_valid"] is False
    assert provider.last_fetch_status == "error"
    assert provider.last_successful_fetch is None
    assert "tomorrow_pending" not in data


def test_retry_cooldown_suppresses_immediate_refetch_after_failure():
    # After a failed fetch with nothing cached, an automatic retry
    # seconds later must not hit the network again -- the failure would
    # just repeat (seen live: one Manual refresh fanning out into a
    # fetch per sensor, each hitting the same timeout). A forced
    # refresh bypasses the cooldown.
    from unittest.mock import patch

    session = FakeSession({})
    provider = AffordableEnergyCaProvider("toronto", session=session)
    calls = []

    def boom():
        calls.append(1)
        raise requests.exceptions.ConnectTimeout("down")

    with patch.object(provider, "_parse_data", boom):
        d1 = provider.get_data()
        d2 = provider.get_data()  # inside cooldown: no network
        d3 = provider.get_data(force_refresh=True)  # forced: fetches

    assert d1["is_valid"] is False
    assert d2["is_valid"] is False
    assert d2["from_cache"] is False
    assert "tomorrow_pending" not in d2
    assert provider.last_fetch_status == "error"
    assert len(calls) == 2  # first attempt + forced; middle one suppressed


def test_tomorrow_pending_requires_todays_price():
    # Entries exist but neither today nor tomorrow is among them: the
    # source is up, yet there is no fresh data to serve -- this must NOT
    # take the healthy tomorrow_pending path.
    html = _gaswizard_html(
        (_TODAY - timedelta(days=2), "187.9", " ---"),
        (_TODAY - timedelta(days=3), "187.9", " ---"),
    )
    session = FakeSession({"https://gaswizard.ca/gas-prices/toronto/": html})
    provider = AffordableEnergyCaProvider("toronto", session=session)
    data = provider.get_data()

    assert data["is_valid"] is False
    assert data["current_price"] is None
    assert "tomorrow_pending" not in data
    assert provider.last_fetch_status == "error"
    assert provider.last_successful_fetch is None


def test_filter_skips_verified_cities(monkeypatch):
    """Cities in verified_cities() are trusted: no probe request at all."""
    from sfp_providers.base import filter_cities_with_prices

    probed = []

    def fake_has_prices(cls, city, session=None):
        probed.append(city)
        return True

    monkeypatch.setattr(
        CityNewsCaProvider, "city_has_prices", classmethod(fake_has_prices)
    )
    monkeypatch.setattr(
        CityNewsCaProvider,
        "verified_cities",
        classmethod(lambda cls: frozenset({"toronto"})),
    )
    monkeypatch.setattr("sfp_providers.base._PROBE_DELAY_SECONDS", 0)
    result = filter_cities_with_prices(CityNewsCaProvider, ["toronto", "newcity"])
    assert result == ["toronto", "newcity"]
    assert probed == ["newcity"]


def test_filter_shares_one_session_across_probes(monkeypatch):
    """All probes in one filter run reuse a single session."""
    from sfp_providers.base import filter_cities_with_prices

    sessions = []

    def fake_has_prices(cls, city, session=None):
        sessions.append(session)
        return True

    monkeypatch.setattr(
        CityNewsCaProvider, "city_has_prices", classmethod(fake_has_prices)
    )
    monkeypatch.setattr(
        CityNewsCaProvider,
        "_build_session",
        classmethod(lambda cls: FakeSession({})),
    )
    monkeypatch.setattr(
        CityNewsCaProvider, "verified_cities", classmethod(lambda cls: frozenset())
    )
    monkeypatch.setattr("sfp_providers.base._PROBE_DELAY_SECONDS", 0)
    filter_cities_with_prices(CityNewsCaProvider, ["a", "b", "c"])
    assert len(sessions) == 3
    assert sessions[0] is sessions[1] is sessions[2]
    assert sessions[0] is not None


def test_gaswizard_verified_cities_covers_sitemap_slugs():
    """The verified set must be sitemap slugs (what discovery returns)."""
    from sfp_providers.affordableenergy_ca import CITY_SLUGS

    assert len(AffordableEnergyCaProvider.verified_cities()) == 49
    assert AffordableEnergyCaProvider.verified_cities() == frozenset(CITY_SLUGS)
    assert "burnaby" not in AffordableEnergyCaProvider.verified_cities()


# ---------------------------------------------------------------------------
# NRC weekly average provider (nrcan_gc_ca) -- offline via injected sessions.
# ---------------------------------------------------------------------------

def _nrcan_html(rows):
    """Build a minimal NRC bycity-style weekly table.

    rows are (date, price, taxes, marketing_margin, refining_margin) tuples.
    """
    body = "".join(
        "<tr><td>%s</td><td>%.1f</td><td>%.1f</td><td>%.1f</td><td>%.1f</td></tr>"
        % (d.isoformat(), p, t, m, r)
        for d, p, t, m, r in rows
    )
    return (
        "<html><body><h1>Weekly Average Retail Prices for Regular Gasoline</h1>"
        "<table><tr><th>Week Ending</th><th>Price</th><th>Taxes</th>"
        "<th>Marketing Margin</th><th>Refining Margin</th></tr>"
        + body + "</table></body></html>"
    )


def _nrcan_url(year, location_id=17):
    return (
        "https://www2.nrcan.gc.ca/eneene/sources/pripri/prices_bycity_e.cfm"
        f"?priceYear={year}&productID=1&locationID={location_id}&frequency=W"
    )


def _nrcan_toronto_provider(session):
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider
    return NrcanGcCaProvider("toronto", session=session)


def test_nrcan_parses_latest_completed_week():
    """Picks the newest row strictly before today; skips the partial future row."""
    from datetime import date
    today = date.today()
    html = _nrcan_html([
        (today - timedelta(days=14), 184.6, 30.2, 13.3, 59.3),
        (today - timedelta(days=7), 180.2, 29.7, 13.8, 50.3),
        (today + timedelta(days=3), 175.0, 29.0, 12.0, 48.0),  # partial week
    ])
    session = FakeSession({_nrcan_url(today.year): html})
    data = _nrcan_toronto_provider(session).fetch_data()
    assert data["is_valid"] is True
    assert data["current_price"] == 180.2
    assert data["week_ending"] == (today - timedelta(days=7)).isoformat()
    assert data["price_taxes"] == 29.7


def test_nrcan_impossible_date_row_is_dropped():
    """Regression (security audit F2): a row dated 2026-02-30 passes the
    shape-only date regex but is not a real calendar date. Kept, it
    would sort as the latest completed week (its price becoming the
    sensor's reference price) and crash the statistics import. It must
    be dropped at parse time; the real rows are unaffected."""
    from datetime import date
    html = (
        "<html><body><table>"
        "<tr><th>Week Ending</th><th>Price</th><th>Taxes</th>"
        "<th>Marketing Margin</th><th>Refining Margin</th></tr>"
        "<tr><td>2020-01-07</td><td>150.1</td><td>50.0</td>"
        "<td>10.0</td><td>20.0</td></tr>"
        "<tr><td>2020-01-14</td><td>151.2</td><td>50.0</td>"
        "<td>10.0</td><td>20.0</td></tr>"
        "<tr><td>2020-02-30</td><td>999.9</td><td>50.0</td>"
        "<td>10.0</td><td>20.0</td></tr>"
        "</table></body></html>"
    )
    session = FakeSession({_nrcan_url(date.today().year): html})
    provider = _nrcan_toronto_provider(session)
    data = provider.fetch_data()
    assert data["is_valid"] is True
    assert data["current_price"] == 151.2
    assert data["week_ending"] == "2020-01-14"
    history_dates = [d for d, _ in provider.history_series]
    assert history_dates == ["2020-01-07", "2020-01-14"]


def test_nrcan_falls_back_to_previous_year():
    """Around New Year the latest completed week may live on last year's page."""
    from datetime import date
    today = date.today()
    current_html = _nrcan_html([
        (today + timedelta(days=3), 175.0, 29.0, 12.0, 48.0),
    ])
    prev_html = _nrcan_html([
        (today - timedelta(days=370), 150.0, 28.0, 10.0, 40.0),
    ])
    session = FakeSession({
        _nrcan_url(today.year): current_html,
        _nrcan_url(today.year - 1): prev_html,
    })
    data = _nrcan_toronto_provider(session).fetch_data()
    assert data["is_valid"] is True
    assert data["current_price"] == 150.0
    assert _nrcan_url(today.year - 1) in session.requested


def test_nrcan_unparseable_page_fails_soft():
    session = FakeSession({_nrcan_url(datetime.now().year): "<html>no table here</html>"})
    data = _nrcan_toronto_provider(session).fetch_data()
    assert data["is_valid"] is False
    assert data["current_price"] is None


def test_nrcan_unknown_city_fails_soft():
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider
    data = NrcanGcCaProvider("atlantis", session=FakeSession({})).fetch_data()
    assert data["is_valid"] is False


def test_nrcan_reference_semantics():
    """A lagged anchor: weekly poll, no forecast, stale beats empty."""
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider
    provider = NrcanGcCaProvider("toronto", session=FakeSession({}))
    assert provider.scan_interval == timedelta(days=7)
    assert provider.supports_forecast is False
    assert provider.allow_stale_on_failure is True
    assert provider.sensor_name == "NRC Weekly Average"
    assert provider.name == "Natural Resources Canada"


def test_nrcan_discover_cities_parses_index():
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider, _DISCOVERED_IDS
    html = (
        '<a href="prices_byfuel_e.cfm?locationID=17&x=1">Toronto</a>'
        '<a href="prices_byfuel_e.cfm?locationName=Vancouver">Vancouver</a>'
        '<a href="prices_byfuel_e.cfm?locationID=99">CANADA</a>'
    )
    session = FakeSession(
        {"https://www2.nrcan.gc.ca/eneene/sources/pripri/"
         "prices_byfuel_e.cfm?locationName=Toronto": html}
    )
    import sfp_providers.nrcan_gc_ca as mod
    orig_build = NrcanGcCaProvider._build_session
    NrcanGcCaProvider._build_session = classmethod(lambda cls: session)
    try:
        _DISCOVERED_IDS.clear()
        found = NrcanGcCaProvider.discover_cities()
    finally:
        NrcanGcCaProvider._build_session = orig_build
    assert found == {"toronto": "Toronto", "vancouver": "Vancouver"}
    assert _DISCOVERED_IDS.get("toronto") == 17
    # locationName-only links are listed but carry no ID.
    assert "vancouver" not in _DISCOVERED_IDS
    _DISCOVERED_IDS.clear()


def test_nrcan_city_link_regex_handles_pathological_page_fast():
    """Regression (security audit F4): repeated near-miss hrefs made the
    unbounded city-link regex backtrack super-linearly (~3.2 s at
    70 KB, ~89 s at 350 KB). With length-bounded segments the same
    shape stays near-linear (measured ~0.1 s at this size)."""
    import time
    from sfp_providers.nrcan_gc_ca import _CITY_LINK_RE

    page = ('<a href="prices_bycity_e.cfm?locationID=' + "1" * 30) * 2000
    start = time.perf_counter()
    assert _CITY_LINK_RE.findall(page) == []
    assert time.perf_counter() - start < 1.5


def test_citynews_city_link_regex_handles_pathological_page_fast():
    """Regression (security audit F4): the unbounded [^>]* tail cost
    ~3.4 s on a crafted 405 KB page before the segments were bounded
    (measured ~0.02 s after)."""
    import time
    from sfp_providers.citynews_ca import _CITY_LINK_RE

    page = ('<a href="https://ab.citynews.ca/" title="' + "a" * 40) * 5000
    start = time.perf_counter()
    assert _CITY_LINK_RE.findall(page) == []
    assert time.perf_counter() - start < 1.0


def test_capped_response_text_truncates_stream():
    """Discovery downloads are capped: reading stops at max_bytes."""
    from sfp_providers.base import capped_response_text

    class StreamingResponse:
        encoding = "utf-8"

        def iter_content(self, chunk_size=1):
            yield b"a" * 100
            yield b"b" * 100
            yield b"c" * 100

    text = capped_response_text(StreamingResponse(), max_bytes=150)
    assert text == "a" * 100 + "b" * 50


_NRCAN_INDEX_URL = (
    "https://www2.nrcan.gc.ca/eneene/sources/pripri/"
    "prices_byfuel_e.cfm?locationName=Toronto"
)
_NRCAN_INDEX_LINKS = (
    '<a href="prices_byfuel_e.cfm?locationID=17&x=1">Toronto</a>'
    '<a href="prices_byfuel_e.cfm?locationName=Vancouver">Vancouver</a>'
)
_DISCOVERY_CAP_PADDING = "x" * (2 * 1024 * 1024 + 100)


def _nrcan_discover_with_page(html):
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider, _DISCOVERED_IDS
    session = FakeSession({_NRCAN_INDEX_URL: html})
    orig_build = NrcanGcCaProvider._build_session
    NrcanGcCaProvider._build_session = classmethod(lambda cls: session)
    try:
        _DISCOVERED_IDS.clear()
        return NrcanGcCaProvider.discover_cities()
    finally:
        NrcanGcCaProvider._build_session = orig_build
        _DISCOVERED_IDS.clear()


def test_nrcan_discover_cities_finds_links_before_cap():
    """Links inside the 2 MB discovery cap are still parsed when the
    page carries an oversized tail."""
    found = _nrcan_discover_with_page(
        _NRCAN_INDEX_LINKS + _DISCOVERY_CAP_PADDING
    )
    assert found == {"toronto": "Toronto", "vancouver": "Vancouver"}


def test_nrcan_discover_cities_ignores_links_beyond_cap():
    """Links past the cap are never read -- discovery falls back to
    the static list (returns None) instead of parsing unbounded input."""
    found = _nrcan_discover_with_page(
        _DISCOVERY_CAP_PADDING + _NRCAN_INDEX_LINKS
    )
    assert found is None


def test_gaswizard_discover_cities_caps_sitemap(monkeypatch):
    """The sitemap read is capped the same way: a <loc> beyond the cap
    is not discovered."""
    sitemap = (
        "<url><loc>https://gaswizard.ca/gas-prices/toronto/</loc></url>"
        + _DISCOVERY_CAP_PADDING
        + "<url><loc>https://gaswizard.ca/gas-prices/burnaby/</loc></url>"
    )

    class S:
        def get(self, url, **kw):
            return FakeResponse(sitemap)

    monkeypatch.setattr(
        AffordableEnergyCaProvider, "_build_session", classmethod(lambda cls: S())
    )
    assert AffordableEnergyCaProvider.discover_cities() == {
        "toronto": "toronto"
    }


def test_nrcan_parses_nested_markup():
    """Real-world tables may wrap cells in spans or carry td attributes."""
    from datetime import date
    today = date.today()
    html = (
        "<table><tr><th>Week Ending</th><th>Price</th></tr>"
        '<tr class="odd"><td align="left">%s</td>'
        '<td><span class="num">%.1f</span></td></tr></table>'
        % ((today - timedelta(days=7)).isoformat(), 180.2)
    )
    session = FakeSession({_nrcan_url(today.year): html})
    data = _nrcan_toronto_provider(session).fetch_data()
    assert data["is_valid"] is True
    assert data["current_price"] == 180.2


def _stub_recorder(monkeypatch, with_mean_type=True):
    """Stub homeassistant.components.recorder.* in sys.modules."""
    import sys
    import types
    from enum import IntEnum

    calls = []

    def fake_add(hass, metadata, statistics):
        calls.append((metadata, list(statistics)))

    stats_mod = types.ModuleType(
        "homeassistant.components.recorder.statistics"
    )
    stats_mod.async_add_external_statistics = fake_add
    for name in (
        "homeassistant",
        "homeassistant.components",
        "homeassistant.components.recorder",
        "homeassistant.components.recorder.statistics",
    ):
        mod = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setitem(
        sys.modules,
        "homeassistant.components.recorder.statistics",
        stats_mod,
    )
    if with_mean_type:
        # Mirrors HA's StatisticMeanType (IntEnum: NONE=0, ARITHMETIC=1).
        models_mod = types.ModuleType(
            "homeassistant.components.recorder.models"
        )
        models_mod.StatisticMeanType = IntEnum(
            "StatisticMeanType", {"NONE": 0, "ARITHMETIC": 1, "CIRCULAR": 2}
        )
        monkeypatch.setitem(
            sys.modules,
            "homeassistant.components.recorder.models",
            models_mod,
        )
    return calls


def test_nrcan_parse_data_tracks_full_history():
    """history_series holds every completed week across both year pages."""
    from datetime import date
    today = date.today()
    cur_html = _nrcan_html([
        (today - timedelta(days=14), 184.6, 30.2, 13.3, 59.3),
        (today - timedelta(days=7), 180.2, 29.7, 13.8, 50.3),
        (today + timedelta(days=3), 175.0, 29.0, 12.0, 48.0),
    ])
    prev_html = _nrcan_html([
        (today - timedelta(days=370), 150.0, 28.0, 10.0, 40.0),
    ])
    session = FakeSession({
        _nrcan_url(today.year): cur_html,
        _nrcan_url(today.year - 1): prev_html,
    })
    provider = _nrcan_toronto_provider(session)
    data = provider.fetch_data()
    assert data["is_valid"] is True
    # Latest completed week still drives the sensor value...
    assert data["current_price"] == 180.2
    # ...while the full series (oldest first, partial week excluded)
    # is available for the statistics backfill.
    history = provider.history_series
    assert len(history) == 3
    assert history[0][0] == (today - timedelta(days=370)).isoformat()
    assert history[0][1] == 150.0
    assert history[-1][0] == (today - timedelta(days=7)).isoformat()
    assert all(d < today.isoformat() for d, _ in history)


def test_nrcan_import_history_writes_external_statistics(monkeypatch):
    """Backfill calls the recorder API with one point per week."""
    import asyncio
    from datetime import date
    calls = _stub_recorder(monkeypatch)
    today = date.today()
    html = _nrcan_html([
        (today - timedelta(days=14), 184.6, 30.2, 13.3, 59.3),
        (today - timedelta(days=7), 180.2, 29.7, 13.8, 50.3),
    ])
    session = FakeSession({_nrcan_url(today.year): html})
    provider = _nrcan_toronto_provider(session)
    assert provider.fetch_data()["is_valid"] is True
    asyncio.run(provider.async_import_history(object()))
    assert len(calls) == 1
    metadata, statistics = calls[0]
    assert metadata["source"] == "smart_fuel_price"
    assert metadata["statistic_id"] == "smart_fuel_price:nrc_weekly_toronto"
    assert metadata["unit_of_measurement"] == "¢/L"
    assert metadata["has_mean"] is True
    assert metadata["has_sum"] is False
    # HA >= 2026.11 requires these keys (#83).
    assert metadata["mean_type"] == 1  # StatisticMeanType.ARITHMETIC
    assert metadata["unit_class"] is None
    # Current-year page (2 rows) + previous-year page (404 -> skipped).
    assert len(statistics) == 2
    first = statistics[0]
    assert first["mean"] == first["min"] == first["max"] == 184.6
    assert first["start"].isoformat().startswith(
        (today - timedelta(days=14)).isoformat()
    )
    assert first["start"].tzinfo is not None


def test_nrcan_import_history_noop_without_series(monkeypatch):
    """No fetch yet -> no recorder call, no crash."""
    import asyncio
    calls = _stub_recorder(monkeypatch)
    from sfp_providers.nrcan_gc_ca import NrcanGcCaProvider
    provider = NrcanGcCaProvider("toronto", session=FakeSession({}))
    asyncio.run(provider.async_import_history(object()))
    assert calls == []


def test_nrcan_import_history_survives_missing_recorder(monkeypatch):
    """ImportError from the lazy import is swallowed (fail-safe)."""
    import asyncio
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("homeassistant"):
            raise ImportError("no HA here")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    from datetime import date
    today = date.today()
    html = _nrcan_html([
        (today - timedelta(days=7), 180.2, 29.7, 13.8, 50.3),
    ])
    session = FakeSession({_nrcan_url(today.year): html})
    provider = _nrcan_toronto_provider(session)
    assert provider.fetch_data()["is_valid"] is True
    # Must not raise.
    asyncio.run(provider.async_import_history(object()))


def test_nrcan_import_history_legacy_ha_omits_mean_type(monkeypatch):
    """HA versions predating mean_type get has_mean only (#83)."""
    import asyncio
    from datetime import date
    calls = _stub_recorder(monkeypatch, with_mean_type=False)
    today = date.today()
    html = _nrcan_html([
        (today - timedelta(days=7), 180.2, 29.7, 13.8, 50.3),
    ])
    session = FakeSession({_nrcan_url(today.year): html})
    provider = _nrcan_toronto_provider(session)
    assert provider.fetch_data()["is_valid"] is True
    asyncio.run(provider.async_import_history(object()))
    assert len(calls) == 1
    metadata, _statistics = calls[0]
    assert metadata["has_mean"] is True
    assert "mean_type" not in metadata
    assert "unit_class" not in metadata
