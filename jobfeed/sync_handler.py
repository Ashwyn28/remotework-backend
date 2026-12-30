"""AWS Lambda entry point for the daily syncs, run by EventBridge Scheduler.

The event names the region to build: {"region": "mu"}. Without one it builds the UK board.
"""
import logging
import os

from .board import build
from .regions import REGIONS, UK
from .storage import S3Store, Store

logging.getLogger().setLevel(logging.INFO)
log = logging.getLogger(__name__)


class PrefixedStore:
    """A store kept under one folder of another, so regions sharing a bucket never touch each
    other's files. The Mauritius distribution reads the bucket through the same folder."""

    def __init__(self, store: Store, prefix: str):
        self.store = store
        self.prefix = prefix

    def read(self, key: str) -> bytes | None:
        return self.store.read(self.prefix + key)

    def write(self, key: str, body: bytes, content_type: str, cache_control: str) -> None:
        self.store.write(self.prefix + key, body, content_type, cache_control)

    def keys(self, prefix: str) -> list[str]:
        return [key[len(self.prefix):] for key in self.store.keys(self.prefix + prefix)]


def handler(event, context):
    region = REGIONS[(event or {}).get("region", UK.code)]
    store: Store = S3Store(os.environ["DATA_BUCKET"])
    if region is not UK:
        store = PrefixedStore(store, f"{region.code}/")
    result = build(store, region=region)
    summary = {
        "region": region.code,
        "roles": result.roles,
        "skipped_outside_region": result.skipped,
        "skipped_not_engineering": result.not_engineering,
        "kept_previous": result.kept,
        "new_logos": result.new_logos,
        "missing_logos": result.missing_logos,
    }
    log.info("Sync finished: %s", summary)
    return summary
