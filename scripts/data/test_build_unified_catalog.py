"""Referential integrity and scale tests for the unified catalog."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_unified_catalog import OUTPUT_DIR, build  # noqa: E402


def test_unified_catalog_integrity_and_scale():
    if not (OUTPUT_DIR / "skus.jsonl").exists():
        build()
    spu_ids = {
        json.loads(line)["spu_id"]
        for line in (OUTPUT_DIR / "spus.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    sku_ids = set()
    for line in (OUTPUT_DIR / "skus.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        sku = json.loads(line)
        assert sku["spu_id"] in spu_ids
        assert sku["sku_id"] not in sku_ids
        sku_ids.add(sku["sku_id"])

    offer_count = 0
    for line in (OUTPUT_DIR / "offers.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        offer = json.loads(line)
        assert offer["sku_id"] in sku_ids
        assert offer["price_cny"] > 0
        offer_count += 1

    assert len(sku_ids) >= 5000
    assert offer_count >= 28000
