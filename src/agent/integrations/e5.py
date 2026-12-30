"""Local multilingual E5-small inference. No network access at runtime."""

from functools import lru_cache
from pathlib import Path

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

MODEL_DIR = Path(__file__).resolve().parents[3] / ".cache" / "e5"


class E5Encoder:
    def __init__(self, path: Path):
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(path / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts: list[str]) -> np.ndarray:
        tokens = self.tokenizer.encode_batch(texts, add_special_tokens=True)
        ids = np.asarray([t.ids for t in tokens], dtype=np.int64)
        mask = np.asarray([t.attention_mask for t in tokens], dtype=np.int64)
        (hidden,) = self.session.run(
            ["last_hidden_state"],
            {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)},
        )
        # Masked sum followed by L2 normalization is equivalent to normalized mean pooling.
        pooled = (hidden * mask[..., None].astype(np.float32)).sum(axis=1)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)

    @lru_cache(maxsize=1)
    def passages(self, texts: tuple[str, ...]) -> np.ndarray:
        return self.encode(["passage: " + text for text in texts])

    def similarities(self, query: str, passages: tuple[str, ...]) -> list[float]:
        vector = self.encode(["query: " + query])[0]
        return (self.passages(passages) @ vector).tolist()


@lru_cache(maxsize=1)
def local_encoder() -> E5Encoder | None:
    if not all((MODEL_DIR / name).is_file() for name in ("tokenizer.json", "model_quantized.onnx")):
        return None
    return E5Encoder(MODEL_DIR)
