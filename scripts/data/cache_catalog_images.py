"""Download high-clarity local WebP product photos without cross-brand mismatches."""

import argparse
import asyncio
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

import httpx

if __package__:
    from .schema import SkuRecord
else:
    from schema import SkuRecord


ROOT = Path(__file__).resolve().parents[2]
UNIFIED_DIR = ROOT / ".artifacts/unified_catalog"
SKUS_PATH = UNIFIED_DIR / "skus.jsonl"
MANIFEST_PATH = UNIFIED_DIR / "images_manifest.csv"
IMAGES_DIR = ROOT / ".local-data/images"
REPORT_PATH = ROOT / "data/reports/unified_catalog/images_summary.json"

CWEBP_BIN = "/opt/homebrew/bin/cwebp"
SIPS_BIN = "/usr/bin/sips"
USER_AGENT = "NextPick-Research-Catalog/0.1 (local-image-cache)"

# Only map exact fresh-produce varieties to verified produce photos (never processed snacks/brands).
EXACT_PRODUCE_KEYWORDS = [
    (("西红柿", "番茄"), "/images/produce/tomato.jpg"),
    (("黄瓜", "青瓜"), "/images/produce/cucumber.jpg"),
    (("土豆", "马铃薯"), "/images/produce/potato.jpg"),
    (("胡萝卜",), "/images/produce/carrot.jpg"),
    (("芹菜", "西芹"), "/images/produce/celery.jpg"),
    (("洋葱",), "/images/produce/onion.jpg"),
    (("大白菜", "白菜", "娃娃菜"), "/images/produce/napa.jpg"),
    (("鸡蛋", "土鸡蛋", "鲜蛋"), "/images/produce/eggs.jpg"),
    (("青椒", "辣椒", "尖椒", "彩椒"), "/images/produce/pepper.jpg"),
    (("东北大米", "粳米", "籼米", "大米"), "/images/produce/rice.jpg"),
    (("菠菜",), "/images/produce/spinach.jpg"),
    (("茄子",), "/images/produce/eggplant.jpg"),
    (("包菜", "圆白菜", "卷心菜", "甘蓝"), "/images/produce/cabbage.jpg"),
    (("生菜",), "/images/produce/lettuce.jpg"),
    (("苦瓜",), "/images/produce/bitter-melon.jpg"),
    (("西葫芦",), "/images/produce/zucchini.jpg"),
]


def url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def match_exact_produce_photo(source: str, title: str, category_path: str) -> str | None:
    """Only match fresh produce / bulk rice / eggs from gov_price to exact produce photos."""
    if source != "gov_price":
        return None
    if not any(word in category_path for word in ("蔬菜", "蛋", "大米", "粮食", "米面")):
        return None
    for keywords, rel_path in EXACT_PRODUCE_KEYWORDS:
        if any(word in title for word in keywords):
            if (ROOT / "src/client" / rel_path.lstrip("/")).exists():
                return rel_path
    return None


def probe_dimensions(path: Path) -> tuple[int, int] | None:
    proc = subprocess.run([SIPS_BIN, "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    w_match = re.search(r"pixelWidth:\s*(\d+)", proc.stdout)
    h_match = re.search(r"pixelHeight:\s*(\d+)", proc.stdout)
    if not w_match or not h_match:
        return None
    return int(w_match.group(1)), int(h_match.group(1))


def convert_bytes_to_webp(raw_bytes: bytes, dest_path: Path, max_width: int = 640) -> bool:
    """Convert raw image bytes to crisp WebP after passing resolution & aspect-ratio quality gate."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_in = Path(tmp_dir) / "input.img"
        tmp_in.write_bytes(raw_bytes)
        dims = probe_dimensions(tmp_in)
        if dims:
            width, height = dims
            ratio = width / max(1, height)
            # Quality gate: reject tiny thumbnails and extreme vertical/horizontal phone strips.
            if width < 280 or height < 280 or ratio < 0.72 or ratio > 1.38:
                return False
        else:
            width = None
        resize_args = ["-resize", str(max_width), "0"] if (width and width > max_width) else []
        cmd = [CWEBP_BIN, "-quiet", "-q", "88", *resize_args, str(tmp_in), "-o", str(dest_path)]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and dest_path.exists() and dest_path.stat().st_size > 100:
            return True
        tmp_png = Path(tmp_dir) / "normalized.png"
        sips_proc = subprocess.run([SIPS_BIN, "-s", "format", "png", str(tmp_in), "--out", str(tmp_png)], capture_output=True)
        if sips_proc.returncode == 0 and tmp_png.exists():
            proc2 = subprocess.run(
                [CWEBP_BIN, "-quiet", "-q", "88", *resize_args, str(tmp_png), "-o", str(dest_path)],
                capture_output=True,
            )
            if proc2.returncode == 0 and dest_path.exists() and dest_path.stat().st_size > 100:
                return True
    if dest_path.exists():
        dest_path.unlink(missing_ok=True)
    return False


async def download_one(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    url: str,
    dest_path: Path,
    force_refresh: bool = False,
) -> tuple[str, bool]:
    if not force_refresh and dest_path.exists() and dest_path.stat().st_size > 100:
        return url, True
    async with semaphore:
        for attempt in range(2):
            try:
                response = await client.get(url)
                if response.status_code == 200 and len(response.content) > 200:
                    ok = await asyncio.to_thread(convert_bytes_to_webp, response.content, dest_path)
                    if ok:
                        return url, True
            except (httpx.HTTPError, OSError):
                if attempt == 0:
                    await asyncio.sleep(0.4)
    return url, False


async def cache_all_urls(urls: list[str], concurrency: int = 24, force_refresh: bool = False) -> dict[str, Path]:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(concurrency)
    headers = {"User-Agent": USER_AGENT, "Accept": "image/webp,image/apng,image/*,*/*;q=0.8"}
    limits = httpx.Limits(max_connections=concurrency + 4, max_keepalive_connections=concurrency)
    cached: dict[str, Path] = {}
    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True, limits=limits) as client:
        tasks = [
            download_one(client, semaphore, url, IMAGES_DIR / f"{url_hash(url)}.webp", force_refresh=force_refresh)
            for url in urls
        ]
        for coro in asyncio.as_completed(tasks):
            url, ok = await coro
            if ok:
                cached[url] = IMAGES_DIR / f"{url_hash(url)}.webp"
    return cached


def infer_license(source: str, image_kind: str | None) -> str:
    if image_kind == "category_representative":
        return "Unsplash/Pexels (exact produce variety)"
    if source == "openfoodfacts":
        return "CC BY-SA 3.0 (Open Food Facts)"
    if source == "shopsimulator":
        return "ShopSimulator local research cache (non-redistributable)"
    return "None"


def run(concurrency: int = 24, offline: bool = False, force_refresh: bool = False) -> dict:
    skus = [
        SkuRecord.model_validate(json.loads(line))
        for line in SKUS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    unique_urls = sorted({sku.image_url for sku in skus if sku.image_url})

    if offline:
        cached_urls = {
            url: IMAGES_DIR / f"{url_hash(url)}.webp"
            for url in unique_urls
            if (IMAGES_DIR / f"{url_hash(url)}.webp").exists()
        }
    else:
        cached_urls = asyncio.run(cache_all_urls(unique_urls, concurrency=concurrency, force_refresh=force_refresh))

    sha_cache: dict[Path, tuple[str, int]] = {}

    def file_meta(rel_path: str) -> tuple[str, int]:
        if rel_path.startswith("/catalog-images/"):
            disk_path = IMAGES_DIR / rel_path.removeprefix("/catalog-images/")
        else:
            disk_path = ROOT / "src/client" / rel_path.lstrip("/")
        if disk_path not in sha_cache:
            sha_cache[disk_path] = (sha256_file(disk_path), disk_path.stat().st_size)
        return sha_cache[disk_path]

    manifest_rows: list[dict] = []
    for sku in skus:
        final_path: str | None = None
        final_kind: str | None = None
        src_url = sku.image_url or ""

        if sku.image_url and sku.image_url in cached_urls:
            final_path = f"/catalog-images/{cached_urls[sku.image_url].name}"
            final_kind = sku.image_kind or "product_exact"
        elif (
            sku.image_path
            and (sku.image_path.startswith("/images/produce/") or sku.image_path.startswith("/images/essentials/"))
            and (ROOT / "src/client" / sku.image_path.lstrip("/")).exists()
        ):
            final_path = sku.image_path
            final_kind = "category_representative"
        else:
            produce_hit = match_exact_produce_photo(sku.source, sku.title, sku.taxonomy.full_path)
            if produce_hit:
                final_path = produce_hit
                final_kind = "category_representative"

        sku.image_path = final_path
        sku.image_kind = final_kind
        if final_path:
            digest, size_bytes = file_meta(final_path)
            status = "ok"
        else:
            digest, size_bytes = "", 0
            status = "missing"

        manifest_rows.append({
            "sku_id": sku.sku_id,
            "source": sku.source,
            "image_kind": final_kind or "none",
            "local_path": final_path or "",
            "source_url": src_url,
            "license": infer_license(sku.source, final_kind),
            "sha256": digest,
            "bytes": size_bytes,
            "status": status,
        })

    with SKUS_PATH.open("w", encoding="utf-8") as handle:
        for sku in skus:
            handle.write(sku.model_dump_json() + "\n")

    with MANIFEST_PATH.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(manifest_rows[0].keys()))
        writer.writeheader()
        writer.writerows(manifest_rows)

    covered = sum(1 for row in manifest_rows if row["status"] == "ok")
    unique_local_files = {row["local_path"] for row in manifest_rows if row["local_path"]}
    total_webp_bytes = sum(p.stat().st_size for p in cached_urls.values() if p.exists())
    summary = {
        "total_skus": len(skus),
        "covered_skus": covered,
        "coverage_pct": round(covered / len(skus) * 100, 2) if skus else 0.0,
        "missing_honest_fallback_skus": len(skus) - covered,
        "unique_external_urls": len(unique_urls),
        "cached_external_urls": len(cached_urls),
        "external_cache_rate_pct": round(len(cached_urls) / len(unique_urls) * 100, 1) if unique_urls else 0.0,
        "unique_local_image_files": len(unique_local_files),
        "total_cached_webp_mb": round(total_webp_bytes / (1024 * 1024), 2),
        "by_image_kind": dict(Counter(row["image_kind"] for row in manifest_rows).most_common()),
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description="Cache crisp catalog images locally without cross-brand mismatches.")
    parser.add_argument("--concurrency", type=int, default=24)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--force-refresh", action="store_true")
    args = parser.parse_args()
    summary = run(concurrency=args.concurrency, offline=args.offline, force_refresh=args.force_refresh)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
