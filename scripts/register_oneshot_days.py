"""Register one-shot re-read days for a shop (GAP-g2-nov-unconfirmed-cancels-w2; D615/D617).

    python scripts/register_oneshot_days.py --shop <SHOP_ID> --days <YYYY-MM-DD>[,<YYYY-MM-DD>...]
    python scripts/register_oneshot_days.py --shop <SHOP_ID> --show

Stores the days, each with its registration time, in the shop's Redis hash
(``services/ingest/oneshot_days.py``, 45-day TTL). A Connector >= 0.3.53 reads them once as
``order_lines_oneshot``; a committed ``order_lines`` post of its own clears each on the next
read-days call. Refuses a day in the future, inside the normal 30-day window or older than 90
days (nothing is stored then). Uses ``REDIS_URL``. Prints the stored days only.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import date

from juli_backend.services.ingest import oneshot_days
from juli_backend.services.ingest.read_days import vietnam_today

PLATFORM = "shopee"


def run(args: argparse.Namespace) -> int:
    try:
        if args.show:
            if oneshot_days._client() is None:
                raise RuntimeError("no Redis (REDIS_URL unset)")
            stored = list(oneshot_days.registered(args.shop, PLATFORM))
        else:
            days = [date.fromisoformat(d.strip()) for d in args.days.split(",") if d.strip()]
            stored = oneshot_days.register(args.shop, PLATFORM, days, today=vietnam_today())
    except (ValueError, RuntimeError) as exc:
        print(f"{args.shop}: refused ({exc})")
        return 1
    print(f"{args.shop}: oneshot_days={[d.isoformat() for d in stored]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--shop", type=uuid.UUID, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--days", help="comma-separated ISO days")
    group.add_argument("--show", action="store_true")
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
