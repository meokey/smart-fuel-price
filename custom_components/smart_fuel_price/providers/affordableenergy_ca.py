"""Affordable Energy Canada (Gas Wizard) Provider.

gaswizard.ca is Dan McTeague / Canadians for Affordable Energy's own site --
the PRIMARY source for the same next-day forecast data that En-Pro licenses
out to CityNews (see vendor_widgets.py / citynews_ca.py). It is a plain
server-rendered WordPress site (Astra theme); no JS rendering is involved.

Each city page (https://www.gaswizard.ca/<city>, which redirects to
https://gaswizard.ca/gas-prices/<city>/) contains a rolling, newest-first
list of daily "Regular" price entries:

    <ul class="single-city-prices ">
      <li>
        <span class="daytext">Monday</span> -
        <span class="datetext">Sep 28, 2026</span>
        ... <div class="fueltitle">Regular</div>
        <div class="fuelprice"><span class="fuel-price-value">181.9</span> ...
      </li>
      <li> ... previous day ... </li>
      <li> ... "Current Average Price" (no daytext -- skipped) ... </li>
    </ul>

Design notes:
  * Each <li> is parsed on its own. The first version tied each entry to a
    following <div class="price-direction pd-...">; on a "no change" day
    that div is absent (the page shows "---"), so the regex ran on into
    the next entry and swallowed it. Direction markup isn't needed at all:
    trend comes from comparing the two prices.
  * Order verified 2026-09-27 (8:53 pm): entry[0] = Monday Sep 28
    (tomorrow's prediction); entry[1] = Sunday Sep 27, whose price equals
    the page's own "Current Average Price". So entry[1] -> current_price;
    state is their difference.
  * 2026-10-06: the site sometimes hasn't published tomorrow's prediction
    yet -- then entry[0] is *today*, not tomorrow. The entry date is now
    verified against tomorrow (America/Toronto); if it doesn't match, the
    forecast is reported invalid instead of a misleading 0.0 change.
  * 2026-10-06: entries are now matched by calendar date, not page position,
    and today's price is always reported when the site lists today -- even
    while tomorrow's forecast is still missing.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

from .base import BaseFuelPriceProvider, capped_response_text, trend_fields

_LOGGER = logging.getLogger(__name__)

# Canonical sitemap slugs, verified 2026-10-11/12 (#52): 49/50 have forecast
# data. Burnaby is the sole exception (page exists, zero forecast entries)
# and is intentionally absent -- see discover_cities()/city_has_prices():
# if it ever gains data, it is picked up automatically, no code change.
CITY_SLUGS: tuple[str, ...] = (
    "barrie", "bathurst", "brampton", "burlington", "calgary",
    "charlottetown", "coquitlam", "cornwall", "dartmouth", "edmonton",
    "edmundston", "fredericton", "gta", "halifax", "hamilton", "kamloops",
    "kelowna", "kingston", "london", "markham", "mississauga", "moncton",
    "montreal", "new-glasgow", "niagara", "oakville", "oshawa", "ottawa",
    "peterborough", "prince-george", "quebec-city", "regina", "richmond-2",
    "saint-john-nb", "salmon-arm", "saskatoon", "st-catharines", "st-johns",
    "sudbury", "surrey", "thunder-bay", "toronto", "vancouver-gas-prices",
    "vaughan", "victoria", "waterloo", "windsor", "winnipeg", "yarmouth",
)

# Config entries created before v2.5.0 stored the old key "vancouver",
# whose canonical sitemap slug is "vancouver-gas-prices".
_LEGACY_CITY_ALIASES: dict[str, str] = {
    "vancouver": "vancouver-gas-prices",
}

CITY_MAP: dict[str, str] = (
    {slug: slug for slug in CITY_SLUGS} | _LEGACY_CITY_ALIASES
)

# Canonical page scheme (the old www.gaswizard.ca/<slug> 301-redirects here).
_GAS_PRICES_URL = "https://gaswizard.ca/gas-prices/{slug}/"
_SITEMAP_URL = "https://gaswizard.ca/gas-prices-sitemap.xml"
_SITEMAP_LOC_RE = re.compile(
    r"<loc>https://(?:www\.)?gaswizard\.ca/gas-prices/([^/<]+)/</loc>"
)

_PRICE_LIST_RE = re.compile(
    r'<ul class="single-city-prices[^"]*">(?P<body>.*?)</ul>', re.DOTALL
)
_LI_RE = re.compile(r"<li\b[^>]*>(?P<body>.*?)</li>", re.DOTALL)
_ENTRY_RE = re.compile(
    r'<span class="daytext">(?P<day>[^<]+)</span>\s*-\s*'
    r'<span class="datetext">(?P<date>[^<]+)</span>.*?'
    r'<div class="fueltitle">Regular</div>\s*'
    r'<div class="fuelprice">\s*'
    r'<span class="fuel-price-value">(?P<price>[\d.]+)</span>',
    re.DOTALL,
)


def _extract_entries(page_html: str) -> list[re.Match[str]]:
    """Return one match per <li> holding a dated 'Regular' price, in page order.

    List items without a day/date/Regular price (e.g. "Current Average
    Price") simply don't match and are skipped.
    """
    price_list = _PRICE_LIST_RE.search(page_html)
    if not price_list:
        return []
    entries = []
    for li in _LI_RE.finditer(price_list.group("body")):
        entry = _ENTRY_RE.search(li.group("body"))
        if entry:
            entries.append(entry)
    return entries


# Gas Wizard publishes on a Toronto schedule; the forecast contract is
# anchored to America/Toronto regardless of the HA host's timezone.
_SITE_TZ = ZoneInfo("America/Toronto")


def _parse_entry_date(date_str: str) -> "datetime.date":
    """Parse a '<span class="datetext">' value like 'Oct 6, 2026'."""
    return datetime.strptime(date_str.strip(), "%b %d, %Y").date()


def _tomorrow_in_site_tz() -> "datetime.date":
    return (datetime.now(_SITE_TZ) + timedelta(days=1)).date()


def _today_in_site_tz() -> "datetime.date":
    return datetime.now(_SITE_TZ).date()

class AffordableEnergyCaProvider(BaseFuelPriceProvider):
    """Provider for Gas Wizard (gaswizard.ca)."""
    _ROBOTS_TXT_URL = "https://gaswizard.ca/robots.txt"
    _ROBOTS_CHECK_URL = "https://gaswizard.ca/gas-prices/toronto/"

    @property
    def name(self) -> str:
        return "Affordable Energy (Gas Wizard)"

    @classmethod
    def get_supported_cities(cls) -> list[str]:
        return sorted(CITY_SLUGS)

    @classmethod
    def discover_cities(cls) -> dict[str, str] | None:
        """Live discovery via gaswizard.ca's sitemap (one cheap GET).

        New sitemap cities flow into the config UI automatically (filtered
        by city_has_prices, cached, refreshed on upgrade) -- no code change
        and no issue-filing needed.
        """
        try:
            session = cls._build_session()
            resp = session.get(_SITEMAP_URL, timeout=10, stream=True)
            resp.raise_for_status()
            # The capped read stays inside the try: a mid-stream failure
            # (e.g. ChunkedEncodingError from iter_content) is a fetch
            # failure like any other and takes the same fallback.
            slugs = sorted(set(_SITEMAP_LOC_RE.findall(capped_response_text(resp))))
        except requests.exceptions.RequestException as err:
            _LOGGER.warning(
                "GasWizard city discovery failed, using static list: %s", err
            )
            return None
        if not slugs:
            _LOGGER.warning("GasWizard sitemap had no city URLs; using static list.")
            return None
        return {slug: slug for slug in slugs}

    @classmethod
    def verified_cities(cls) -> frozenset[str]:
        """The 49 slugs verified to have data (Oct 2026, twice)."""
        return frozenset(CITY_SLUGS)

    @classmethod
    def city_has_prices(
        cls, city: str, session: requests.Session | None = None
    ) -> bool:
        """Structural probe: the page has at least one dated Regular entry.

        Date-independent on purpose -- Gas Wizard publishes tomorrow's
        forecast on its own evening schedule, so a today-date check would
        false-negative for much of the day. Burnaby (zero entries) is
        filtered here; if it ever gains data it passes automatically.
        Network failures propagate: filter_cities_with_prices keeps the
        city (fail-open).
        """
        slug = CITY_MAP.get(city, city)
        session = session or cls._build_session()
        resp = session.get(_GAS_PRICES_URL.format(slug=slug), timeout=10)
        resp.raise_for_status()
        return bool(_extract_entries(resp.text))

    @property
    def source_url(self) -> str | None:
        slug = CITY_MAP.get(self.city, self.city)
        return _GAS_PRICES_URL.format(slug=slug)

    def _parse_data(self) -> dict[str, Any]:
        # Discovered-but-not-curated cities use their sitemap slug directly;
        # legacy config keys resolve via _LEGACY_CITY_ALIASES in CITY_MAP.
        slug = CITY_MAP.get(self.city, self.city)

        url = _GAS_PRICES_URL.format(slug=slug)
        page_html = self._get(url).text

        entries = _extract_entries(page_html)
        if not entries:
            _LOGGER.warning(
                "[%s] Found no dated 'Regular' price entries for '%s' -- "
                "page layout may have changed.",
                self.name,
                slug,
            )
            return {"city": slug, "is_valid": False}

        # Match entries by calendar date, not page position: the site lists
        # only 2 entries and the newest is not always tomorrow's forecast
        # (it isn't published yet for much of the day).
        dated: list[tuple[datetime.date, re.Match]] = []
        for entry in entries:
            try:
                dated.append((_parse_entry_date(entry.group("date")), entry))
            except ValueError:
                _LOGGER.warning(
                    "[%s] Could not parse entry date %r for '%s' -- page layout "
                    "may have changed.",
                    self.name,
                    entry.group("date"),
                    slug,
                )

        today = _today_in_site_tz()
        tomorrow = _tomorrow_in_site_tz()
        today_entry = next((e for d, e in dated if d == today), None)
        tomorrow_entry = next((e for d, e in dated if d == tomorrow), None)

        # Today's price is known whenever the site lists today -- even while
        # tomorrow's forecast is still missing.
        current_cents = float(today_entry.group("price")) if today_entry else None

        if tomorrow_entry is None:
            # Routine, expected transient state: Gas Wizard publishes
            # tomorrow's forecast on its own schedule (usually by the
            # evening). Info-level only -- a warning here would surface as
            # an error in the HA log UI and needlessly alarm the user.
            # The forecast sensors report unknown; today's price is still
            # reported since it is known.
            newest = dated[0][0].isoformat() if dated else "none"
            _LOGGER.info(
                "[%s] No entry dated %s for '%s' (newest is %s) -- tomorrow's "
                "forecast is not published yet.",
                self.name,
                tomorrow.isoformat(),
                slug,
                newest,
            )
            result = {
                "city": slug,
                "is_valid": False,
                "state": None,
                "tomorrow_price": None,
                "current_price": current_cents,
            }
            if current_cents is not None:
                # Internal flag (popped by base._get_data_locked, never
                # surfaced): the fetch succeeded and today's price is
                # fresh -- tomorrow's forecast just isn't published yet.
                # Without today's price this is a genuine (if soft)
                # failure, not a healthy serving.
                result["tomorrow_pending"] = True
            return result

        tomorrow_cents = float(tomorrow_entry.group("price"))
        change_cents = (
            round(tomorrow_cents - current_cents, 1)
            if current_cents is not None
            else None
        )

        return {
            "state": change_cents,
            "tomorrow_price": tomorrow_cents,
            "current_price": current_cents,
            "effective_date_str": f"{tomorrow_entry.group('day').strip()} {tomorrow_entry.group('date').strip()}",
            "is_valid": True,
            "city": slug,
            **trend_fields(change_cents),
        }
