"""Local tools.

    python -m jobfeed sync --out .local/site-data     build board.json and logos into a folder
    python -m jobfeed sync --region mu --out .local/mu-site-data     the Mauritius edition (add --estimate-pay for typical pay)
"""
import argparse
import logging

from .board import build
from .regions import REGIONS, UK
from .storage import DirStore


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m jobfeed")
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", help="build data/board.json and logos into a folder")
    sync.add_argument("--out", default=".local/site-data")
    sync.add_argument("--region", choices=REGIONS, default=UK.code)
    sync.add_argument(
        "--estimate-pay", action="store_true",
        help="Mauritius only: fill in typical pay (weakly sourced) where an engineering role posts none",
    )
    args = parser.parse_args()
    if args.estimate_pay and args.region == UK.code:
        parser.error("--estimate-pay is for --region mu; the UK board always estimates")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    region = REGIONS[args.region]
    result = build(DirStore(args.out), region=region, estimate_pay=args.estimate_pay)
    place = "the UK" if region is UK else region.country
    local = "" if region is UK else f" ({result.local_not_engineering} of them jobs in {region.country})"
    print(
        f"{result.roles} roles; {result.skipped} outside {place} and {result.not_engineering} non-engineering{local} skipped; "
        f"kept previous roles for: {', '.join(result.kept) or 'none'}; "
        f"new logos: {len(result.new_logos)}; missing logos: {', '.join(result.missing_logos) or 'none'}"
    )


if __name__ == "__main__":
    main()
