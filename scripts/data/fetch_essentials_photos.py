"""Fetch crisp 640x640 1:1 real photos from Wikimedia Commons for grocery essentials."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

import httpx

if __package__:
    from .fetch_produce_photos import USER_AGENT, save_square_webp, search_wikimedia_image
else:
    from fetch_produce_photos import USER_AGENT, save_square_webp, search_wikimedia_image


ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "src/client/images/essentials"
MAP_PATH = ROOT / "data/reports/catalog/essentials_photos.json"

ESSENTIAL_PHOTO_QUERIES = {
    "pure-milk": "glass of milk fresh white milk",
    "skim-milk": "milk bottle glass fresh dairy",
    "fresh-milk": "fresh milk glass pitcher dairy",
    "yogurt": "plain white yogurt bowl spoon",
    "soy-milk": "soy milk glass soybeans",
    "oat-milk": "oat milk glass oats",
    "apple": "red fuji apples fresh fruit",
    "banana": "ripe yellow bananas bunch fresh",
    "orange": "fresh navel oranges citrus fruit",
    "strawberry": "fresh red strawberries fruit",
    "blueberry": "fresh blueberries bowl fruit",
    "grape": "green grapes shine muscat fresh",
    "kiwi": "kiwi fruit sliced fresh",
    "pear": "fresh Asian pear fruit",
    "dragonfruit": "red dragon fruit pitaya sliced",
    "watermelon": "fresh watermelon red slices",
    "mango": "fresh ripe yellow mango fruit",
    "oats": "rolled oats oatmeal bowl",
    "wholewheat-bread": "whole wheat bread slices loaf",
    "bread": "sliced white toast bread loaf",
    "chicken-breast": "raw chicken breast fillet fresh",
    "pork-belly": "fresh raw pork belly meat",
    "pork-ribs": "raw pork spare ribs fresh",
    "beef": "fresh raw beef brisket cubes",
    "shrimp": "fresh raw shrimp prawns seafood",
    "salmon": "fresh raw salmon fillet slices",
    "green-tea-bottle": "jasmine green tea glass cup",
    "oolong-tea": "oolong tea cup amber",
    "sparkling-water": "sparkling water glass bubbles ice",
    "bottled-water": "mineral water bottle clear",
    "coconut-water": "fresh coconut water drink",
    "mixed-nuts": "mixed nuts walnuts almonds cashews",
    "almonds": "roasted almonds nuts bowl",
    "peanuts": "roasted peanuts snack bowl",
    "crackers": "soda crackers biscuits snack",
    "dark-chocolate": "dark chocolate squares bars",
    "seaweed": "roasted seaweed nori snack",
    "beef-jerky": "beef jerky dried meat snack",
    "cooking-oil": "vegetable cooking oil bottle",
    "olive-oil": "extra virgin olive oil bottle",
    "soy-sauce": "soy sauce bottle bowl",
    "noodles": "dried soba buckwheat noodles",
    "tissue-paper": "facial tissue paper box",
    "toilet-paper": "toilet paper rolls white",
    "wet-wipes": "wet wipes pack tissue",
    "dish-soap": "dishwashing liquid soap bottle",
    "laundry-detergent": "laundry detergent bottle liquid",
}


def fetch_one(key: str, query: str) -> tuple[str, dict | None]:
    dest = OUT_DIR / f"{key}.webp"
    rel_path = f"/images/essentials/{key}.webp"
    if dest.exists() and dest.stat().st_size > 1000:
        return key, {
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
                return key, None
            img_url, license_name = hit
            resp = client.get(img_url)
            if resp.status_code == 200 and save_square_webp(resp.content, dest):
                return key, {
                    "image": rel_path,
                    "source_url": img_url,
                    "license": license_name,
                    "sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
                }
        except httpx.HTTPError:
            return key, None
    return key, None


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(MAP_PATH.read_text(encoding="utf-8")) if MAP_PATH.exists() else {}
    fetched, failed = 0, []

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(fetch_one, key, query)
            for key, query in ESSENTIAL_PHOTO_QUERIES.items()
            if key not in existing
        ]
        for fut in futures:
            key, record = fut.result()
            if record:
                if key not in existing:
                    fetched += 1
                existing[key] = record
            else:
                failed.append(key)

    MAP_PATH.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"total_mapped": len(existing), "newly_fetched": fetched, "failed": failed}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
