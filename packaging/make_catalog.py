"""src/bilge_kagan/catalog.json dosyasını yazar: sunulan modeller ve test edilmiş llama.cpp sürümü.

Boyutlar ve SHA-256 özetleri Hugging Face ile GitHub'dan okunur, revizyonlar sabitlenir. Yeni bir llama.cpp sürümüne
geçmeden önce modelle denenmelidir:

    python packaging/make_catalog.py b13435
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "bilge_kagan" / "catalog.json"
OWNER = "salihyesil59"
MODELS = [
    ("chat", "Kagan-Bilge-9B", {"layers": 36, "kv_heads": 8, "head_dim": 128, "max_ctx": 40960}, {
        "Q8_0": "En yüksek kalite. 16 GB ekran kartı belleği için.",
        "Q4_K_M": "Dengeli. 12 GB ekran kartı belleği için.",
        "IQ4_XS": "8 GB ekran kartı belleği için.",
        "IQ3_XXS": "En küçüğü. 6 GB ekran kartı belleği ya da az RAM için.",
    }),
    ("embed", "Kagan-Bilge-embedding-1B", {"max_ctx": 8192}, {
        "Q8_0": "Önerilen.",
        "Q4_0": "Daha küçük; arama kalitesi biraz düşer.",
        "BF16": "Tam hassasiyet.",
    }),
]  # fmt: skip
WANTED = re.compile(r"(llama-b\d+|cudart-llama)-bin-win-(cpu|vulkan|cuda-[\d.]+|rocm-[\d.]+)-x64\.zip")


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def main(tag: str) -> None:
    models = []
    for kind, name, shape, notes in MODELS:
        repo = f"{OWNER}/{name}-GGUF"
        info = get(f"https://huggingface.co/api/models/{repo}?blobs=true")
        files = {s["rfilename"]: s for s in info["siblings"]}
        for quant, note in notes.items():
            file = f"{name}-{quant}.gguf"
            models.append({
                "id": f"{name}-{quant}", "kind": kind, "name": name, "quant": quant, "note": note, "file": file,
                "size": files[file]["size"], "sha256": files[file]["lfs"]["sha256"],
                "url": f"https://huggingface.co/{repo}/resolve/{info['sha']}/{file}",
                "page": f"https://huggingface.co/{repo}", **shape,
            })  # fmt: skip
    release = get(f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{tag}")
    assets = [
        {"name": a["name"], "url": a["browser_download_url"], "size": a["size"],
         "sha256": a["digest"].removeprefix("sha256:")}
        for a in release["assets"] if WANTED.fullmatch(a["name"])
    ]  # fmt: skip
    text = json.dumps({"models": models, "runtime": {"tag": tag, "assets": assets}}, ensure_ascii=False, indent=1)
    OUT.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"{len(models)} model, {len(assets)} llama.cpp paketi -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
