"""Offline BGE-small-zh-v1.5 embedding builder for unified Chinese catalog SKUs."""

import json
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

from nextpick.config import Settings  # noqa: E402
from nextpick.data import import_unified_catalog  # noqa: E402
from nextpick.retrieval import product_embedding_text  # noqa: E402

OUT_DIR = ROOT / ".artifacts/unified_catalog"
EMBEDDINGS_PATH = OUT_DIR / "embeddings.npy"
IDS_PATH = OUT_DIR / "embedding_ids.json"
MODEL_NAME = "BAAI/bge-small-zh-v1.5"


def main():
    from fastembed import TextEmbedding

    started = time.monotonic()
    products, _ = import_unified_catalog(Settings(app_mode="live", catalog_source="unified", max_products=10000))
    ids = [item["id"] for item in products]
    texts = [product_embedding_text(item) for item in products]
    print(f"Encoding {len(texts)} SKUs with {MODEL_NAME} ...")

    local_model_dir = ROOT / ".local-data/models/bge-small-zh-v1.5"
    kwargs = {"model_name": MODEL_NAME}
    if local_model_dir.exists():
        kwargs["specific_model_path"] = str(local_model_dir)
        kwargs["local_files_only"] = True
    model = TextEmbedding(**kwargs)
    vectors = np.asarray(list(model.embed(texts, batch_size=64)), dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    vectors = vectors / norms

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    np.save(EMBEDDINGS_PATH, vectors)
    IDS_PATH.write_text(json.dumps(ids, ensure_ascii=False), encoding="utf-8")

    elapsed = round(time.monotonic() - started, 2)
    size_mb = round(EMBEDDINGS_PATH.stat().st_size / (1024 * 1024), 2)
    print(json.dumps({
        "model": MODEL_NAME,
        "count": len(ids),
        "dim": int(vectors.shape[1]),
        "file_mb": size_mb,
        "elapsed_sec": elapsed,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
