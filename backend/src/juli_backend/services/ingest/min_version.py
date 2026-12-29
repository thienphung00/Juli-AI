"""The minimum Juli Connector version the ingest routes accept (R7 / P3).

One place: ``check`` is called once from the ingest auth dependency. A request that names
its version (``X-Connector-Version`` header, or the body's ``source_version`` when the header
is absent) and is older than the minimum is refused with ``connector_upgrade_required``
before anything is written.

A request that names no (parseable) version is refused too when its token was made by a Juli
Connector (``from_connector``: an install id, or the Connector's own "Juli Connector <v>" label):
every Connector since 0.3.24 sends the header on every call, so a silent one is older. Tokens made
for the export loader scripts (``scripts/load_shopee_exports.py``) send no Connector version and
stay allowed (batch-1123-a C5a).
"""

from __future__ import annotations

import os
import re

DEFAULT_MIN_VERSION = "0.3.31"
#: The label a Juli Connector gives its token at pairing (``Juli Connector <version>``).
CONNECTOR_LABEL_PREFIX = "Juli Connector"
ENV_MIN_VERSION = "CONNECTOR_MIN_VERSION"
UPGRADE_CODE = "connector_upgrade_required"
#: batch-1201-c: the first Connector with the second round of fixes. Older ones are still
#: accepted (the minimum above is separate) but get no ``order_income_unsettled`` day list
#: (``read_days``) and no market search (``market``).
VERSION_0_3_38 = (0, 3, 38)
#: batch 7: the first Connector that (7-B, D366/D367) reads every Shopee ads type (DVHT Shop+,
#: DVHT Livestream, the automatic shop-level campaign) and sends the DVHT Shop+ keywords (the
#: backend accepts ``ads_keyword_period`` only from this version; release order: backend first),
#: and (7-A, D379) reads only the readers the server assigns it (``skip_readers`` of the read-days
#: answer: one computer per page and pass), retries a page that did not open, and posts
#: ``waiting_data`` / ``refused`` days instead of errors.
VERSION_0_3_39 = (0, 3, 39)
#: batch 8: the first Connector that heals its own run loop (A5) and sends the per-programme
#: promotion rows and the Flash Sale slots (A7: the backend accepts ``promotion_programme_daily`` /
#: ``flash_sale_slot_daily`` only from this version; release order: backend first).
VERSION_0_3_40 = (0, 3, 40)
#: batch 9 (G2): the first Connector that re-reads the voucher list (``voucher_daily``) for the
#: days the read-days answer lists (the A4 closed-day rule, ``read_days.REREAD_ONLY_DATASETS``).
VERSION_0_3_41 = (0, 3, 41)
#: batch 9 round 2 (R2-4, D417): the first Connector that takes the shop's daily read lease on the
#: read-days call and obeys ``skip_reads`` (another computer reads today: no reader request; fills
#: still run). It also keeps catch-up / history out of the main pass (second and evening passes).
VERSION_0_3_42 = (0, 3, 42)
#: R0 (D468, D473 Q1): the first Connector that reads the SKU-day, daily keyword and keyword
#: settings datasets. The backend accepts them only from this version (release order: backend
#: first); an older Connector's other posts are accepted unchanged and nothing is refused for a
#: partial payload. No forced minimum: the minimum above does not move.
VERSION_0_3_43 = (0, 3, 43)
#: Q172 (B10-empty-completed-at-x): the first Connector that reads the order list back to the
#: ``order_lines_completion`` days (delivered orders stored with no completion time).
VERSION_0_3_45 = (0, 3, 45)
#: ETL-G2 (Q198): the first Connector that posts the ads hours (``ads_hourly``) from the DVHT
#: time graph it already reads. No forced minimum.
VERSION_0_3_46 = (0, 3, 46)
#: GAP-g2-ads-hourly-day-bucket: the first Connector that asks the time graph for one-hour buckets
#: (0.3.46 replayed the page's own interval and could post a whole day as ``ads_hour_00``). The
#: ``ads_hourly`` floor; no forced minimum.
VERSION_0_3_47 = (0, 3, 47)
#: ETL-I4 (D601, ADR-126): the first Connector with the ShopeeAnalytics market reader. The
#: ``shopeeanalytics_market`` floor, kept with its dataset like market_search's 0.3.38
#: (``shopeeanalytics_market.reads_sa``); no forced minimum.
VERSION_0_3_48 = (0, 3, 48)
#: ETL-I4 keyword half (Q249; D626 ask 8): the first Connector with the ShopeeAnalytics keyword-page
#: reader. The ``shopeeanalytics_keyword`` floor, kept with its dataset like 0.3.48
#: (``shopeeanalytics_keyword.reads_keyword_page``); no forced minimum.
VERSION_0_3_51 = (0, 3, 51)
#: ETL-B9 (D651): the first Connector whose GMV Max per-product ``ads_campaign_period`` post says
#: ``complete: false`` itself; an older one posted it complete (``read_days.gms_only_posts``).
VERSION_0_3_52 = (0, 3, 52)
#: D654, D661 (amend D640's version number; 0.3.52 is w4-reads' ETL-B9 release): the Connector
#: release that carries both
#: - SCA-C1 (spec G-1221-sc-advisor): the first Connector with the Seller Centre advisor reader
#:   (Top Từ Khóa, Sản Phẩm Cạnh Tranh). The advisor floor: both advisor datasets and the advisor
#:   due list (``sc_due``);
#: - GAP-g2-nov-unconfirmed-cancels-w2 (D617, D640 c): the first Connector that reads the one-shot
#:   re-read days (``read_days`` dataset ``order_lines_oneshot``, ``oneshot_days``) and whose
#:   ``order_lines`` post clears them.
#: 0.3.51 and 0.3.52 carry neither, so they never see these fields or datasets. No forced minimum.
VERSION_0_3_53 = (0, 3, 53)
#: batch-1226 (CONN-0354, D706 / D684): the first Connector whose ONE-DAY shop totals read posts
#: the day's headline value (a one-day key-metrics answer's points are hourly; 0.3.11-0.3.53 posted
#: the last hour). The shop_overview days an older Connector wrote from a one-day post are handed
#: out again only to this version or newer (``read_days.one_day_totals_days``). No forced minimum,
#: no dataset floor.
VERSION_0_3_54 = (0, 3, 54)
#: batch-1227-c0356: the first Connector whose market ``isAd`` marks a card an ad only when Shopee's
#: own ad tag says so (``display_ad_tag``). Market captures from an older one flag organic cards
#: as ads, so the server counts them as not collected and re-collects them (t4).
VERSION_0_3_56 = (0, 3, 56)
#: R0: dataset -> the first Connector version that may post it (the gateway reads this).
DATASET_FLOORS: dict[str, tuple[int, int, int]] = {
    "sku_performance": VERSION_0_3_43,
    "ads_keyword_daily": VERSION_0_3_43,
    "ads_keyword_settings": VERSION_0_3_43,
    "ads_hourly": VERSION_0_3_47,
    "sc_top_keywords": VERSION_0_3_53,
    "sc_competing_products": VERSION_0_3_53,
}
#: D378: the oldest Connector Juli still supports in full. A shop posting from an older one is
#: "Connector outdated" in the Ops freshness alert (``freshness.alert_shop``). Raised by hand, on
#: purpose NOT tied to the release in the Connector's `package.json`: a release bump must not
#: start warning every shop on the previous release. Not the accepted minimum above either.
MIN_SUPPORTED = VERSION_0_3_38

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def parse(version: object) -> tuple[int, int, int] | None:
    """``0.3.25`` -> (0, 3, 25); anything that is not a dotted version string (a number, a list,
    a JSON object from a stored ``extra``) -> None."""
    if not isinstance(version, str):
        return None
    match = _VERSION.match(version.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def at_least(version: object, floor: tuple[int, int, int]) -> bool:
    """True only for a present, parseable version at or above ``floor``."""
    got = parse(version)
    return got is not None and got >= floor


def minimum() -> str:
    """The minimum (env ``CONNECTOR_MIN_VERSION``); the default when unset or malformed."""
    raw = os.environ.get(ENV_MIN_VERSION, "").strip()
    return raw if parse(raw) is not None else DEFAULT_MIN_VERSION


def is_too_old(version: str | None) -> bool:
    """True only for a present, parseable version below the minimum."""
    got = parse(version)
    if got is None:
        return False
    floor = parse(minimum())
    return floor is not None and got < floor


def made_by_connector(install_id: str | None, client_label: str | None) -> bool:
    """A token a Juli Connector paired: it sent an install id, or kept its default label."""
    return bool(install_id) or (client_label or "").startswith(CONNECTOR_LABEL_PREFIX)


def refuses(version: str | None, *, from_connector: bool) -> bool:
    """True when the ingest routes must answer 426: a version below the minimum, or a Connector
    token whose request names no parseable version."""
    if parse(version) is None:
        return from_connector
    return is_too_old(version)


def dataset_floor(dataset: str) -> tuple[int, int, int] | None:
    """The first Connector version that may post ``dataset`` (R0 datasets), else None."""
    return DATASET_FLOORS.get(dataset)


def dataset_allowed(dataset: str, version: str | None) -> bool:
    """False only for an R0 dataset from a Connector below its floor or naming no version."""
    floor = dataset_floor(dataset)
    return floor is None or at_least(version, floor)
