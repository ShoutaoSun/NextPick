"""Fetch CC/PD real vegetable photos from Wikimedia Commons and crop to crisp 640x640 WebP."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
PRODUCE_DIR = ROOT / "src/client/images/produce"
MAP_PATH = ROOT / "data/reports/catalog/produce_extra_photos.json"

WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "NextPick-Research-Catalog/0.1 (https://github.com/NextPick; educational demo)"
CWEBP_BIN = "/opt/homebrew/bin/cwebp"
SIPS_BIN = "/usr/bin/sips"

# Missing wet-market vegetables from .artifacts/catalog/catalog.jsonl -> (filename_slug, Wikimedia search query)
VEGETABLE_QUERIES = {
    "冬瓜": ("winter-melon", "Benincasa hispida winter melon vegetable"),
    "山药": ("chinese-yam", "Dioscorea polystachya Chinese yam"),
    "广东菜芯": ("choy-sum", "Choy sum Brassica"),
    "扁豆": ("hyacinth-bean", "Lablab purpureus pods green"),
    "有机花菜": ("cauliflower", "Cauliflower fresh head"),
    "棉茄": ("purple-eggplant", "Solanum melongena eggplant fresh"),
    "毛白菜": ("bok-choy", "Bok choy fresh vegetable"),
    "毛豆": ("edamame", "Edamame fresh green pods"),
    "油麦菜": ("romaine-lettuce", "Romaine lettuce fresh green"),
    "洋大蒜": ("garlic", "Garlic bulbs fresh"),
    "白萝卜": ("daikon", "Daikon white radish fresh"),
    "空心菜": ("water-spinach", "Ipomoea aquatica water spinach"),
    "红苋菜": ("red-amaranth", "Amaranthus tricolor red spinach leaves"),
    "细菜": ("baby-bok-choy", "Pak choi fresh"),
    "茭白": ("water-bamboo", "Zizania latifolia stem vegetable"),
    "药芹": ("chinese-celery", "Chinese celery Apium graveolens"),
    "莲藕": ("lotus-root", "Lotus root Nelumbo nucifera"),
    "莴苣": ("celtuce", "Celtuce stem lettuce"),
    "菜苔": ("rapini", "Brassica rapa flowering shoots"),
    "蒜苗": ("green-garlic", "Green garlic young shoots"),
    "蓬哈菜": ("chrysanthemum-greens", "Glebionis coronaria leaves vegetable"),
    "蚕豆": ("fava-beans", "Vicia faba broad beans pods"),
    "豆王": ("green-beans", "Green beans Phaseolus vulgaris fresh"),
    "长丝瓜": ("luffa", "Luffa acutangula vegetable"),
    "长南瓜": ("butternut-squash", "Cucurbita moschata squash"),
    "长豆": ("yardlong-bean", "Vigna unguiculata yardlong bean"),
    "青菜": ("shanghai-bok-choy", "Shanghai bok choy"),
    "韭菜": ("garlic-chives", "Allium tuberosum garlic chives"),
    "黄南瓜": ("pumpkin", "Fresh orange pumpkin"),
    "黄豆芽": ("soybean-sprouts", "Soybean sprouts fresh"),
}


def probe_dimensions(path: Path) -> tuple[int, int] | None:
    proc = subprocess.run([SIPS_BIN, "-g", "pixelWidth", "-g", "pixelHeight", str(path)], capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    w = re.search(r"pixelWidth:\s*(\d+)", proc.stdout)
    h = re.search(r"pixelHeight:\s*(\d+)", proc.stdout)
    return (int(w.group(1)), int(h.group(1))) if (w and h) else None


def save_square_webp(raw_bytes: bytes, dest_path: Path, size: int = 640) -> bool:
    """Center-crop to 1:1 square and encode to crisp WebP."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_in = Path(tmp_dir) / "raw.img"
        tmp_in.write_bytes(raw_bytes)
        tmp_png = Path(tmp_dir) / "norm.png"
        if subprocess.run([SIPS_BIN, "-s", "format", "png", str(tmp_in), "--out", str(tmp_png)], capture_output=True).returncode != 0:
            return False
        dims = probe_dimensions(tmp_png)
        if not dims:
            return False
        width, height = dims
        if min(width, height) < 260:
            return False
        side = min(width, height)
        tmp_sq = Path(tmp_dir) / "square.png"
        if subprocess.run([SIPS_BIN, "-c", str(side), str(side), str(tmp_png), "--out", str(tmp_sq)], capture_output=True).returncode != 0:
            return False
        resize_args = ["-resize", str(size), str(size)] if side > size else []
        proc = subprocess.run([CWEBP_BIN, "-quiet", "-q", "88", *resize_args, str(tmp_sq), "-o", str(dest_path)], capture_output=True)
        return proc.returncode == 0 and dest_path.exists() and dest_path.stat().st_size > 1000


def search_wikimedia_image(client: httpx.Client, query: str) -> tuple[str, str] | None:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrnamespace": "6",
        "gsrsearch": f"{query} filetype:bitmap",
        "gsrlimit": "6",
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "800",
    }
    resp = client.get(WIKIMEDIA_API, params=params)
    if resp.status_code != 200:
        return None
    pages = (resp.json().get("query") or {}).get("pages") or {}
    candidates = []
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = str(info.get("mime") or "")
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        w, h = int(info.get("width") or 0), int(info.get("height") or 0)
        if min(w, h) < 350:
            continue
        ratio = w / max(1, h)
        if ratio < 0.55 or ratio > 1.85:
            continue
        thumb_url = info.get("thumburl") or info.get("url")
        if not thumb_url:
            continue
        meta = info.get("extmetadata") or {}
        lic = (meta.get("LicenseShortName") or {}).get("value") or "Wikimedia Commons"
        candidates.append((abs(ratio - 1.0), thumb_url, lic))
    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0])
    return candidates[0][1], candidates[0][2]


def fetch_one(veg_name: str, slug: str, query: str) -> tuple[str, dict | None]:
    dest = PRODUCE_DIR / f"{slug}.webp"
    rel_path = f"/images/produce/{slug}.webp"
    if dest.exists() and dest.stat().st_size > 1000:
        return veg_name, {
            "image": rel_path,
            "source_url": "cached",
            "license": "Wikimedia Commons",
            "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
        }
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(headers=headers, timeout=10.0, follow_redirects=True) as client:
        try:
            hit = search_wikimedia_image(client, query)
            if not hit:
                return veg_name, None
            img_url, license_name = hit
            img_resp = client.get(img_url)
            if img_resp.status_code == 200 and save_square_webp(img_resp.content, dest):
                return veg_name, {
                    "image": rel_path,
                    "source_url": img_url,
                    "license": license_name,
                    "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                }
        except httpx.HTTPError:
            return veg_name, None
    return veg_name, None


def main():
    from concurrent.futures import ThreadPoolExecutor

    PRODUCE_DIR.mkdir(parents=True, exist_ok=True)
    MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(MAP_PATH.read_text(encoding="utf-8")) if MAP_PATH.exists() else {}
    fetched, failed = 0, []

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(fetch_one, veg_name, slug, query)
            for veg_name, (slug, query) in VEGETABLE_QUERIES.items()
        ]
        for fut in futures:
            veg_name, record = fut.result()
            if record:
                if veg_name not in existing:
                    fetched += 1
                existing[veg_name] = record
            else:
                failed.append(veg_name)

    MAP_PATH.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total_mapped": len(existing), "newly_fetched": fetched, "failed": failed}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
