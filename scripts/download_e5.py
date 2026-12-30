"""Install the pinned multilingual E5-small tokenizer and quantized ONNX weights."""

import hashlib
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

TARGET = Path(__file__).resolve().parents[1] / ".cache" / "e5"
REVISION = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
BASE = f"https://huggingface.co/Xenova/multilingual-e5-small/resolve/{REVISION}"
FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "onnx/model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
}


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    TARGET.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        dest = TARGET / Path(name).name
        if dest.exists() and checksum(dest) == expected:
            continue
        with tempfile.TemporaryDirectory(dir=TARGET) as tmp:
            candidate = Path(tmp) / dest.name
            with urlopen(f"{BASE}/{name}", timeout=120) as source, candidate.open("wb") as stream:
                shutil.copyfileobj(source, stream)
            if checksum(candidate) != expected:
                raise ValueError(f"Unexpected checksum for {name}")
            candidate.replace(dest)


if __name__ == "__main__":
    main()
