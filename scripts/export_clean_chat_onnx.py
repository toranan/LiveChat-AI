#!/usr/bin/env python3
"""Export a fine-tuned KcELECTRA moderator as browser-ready FP16 ONNX.

A temporary FP32 ONNX graph is kept long enough to verify the exported FP16
graph on both representative examples and a held-out labelled dataset.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import tempfile
import time
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch
from onnxruntime.transformers.float16 import convert_float_to_float16
from torch import nn
from transformers import AutoModelForSequenceClassification, AutoTokenizer


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = (
    ROOT
    / "models/kcelectra_current_only_20260831/aflol/20260831T094204Z/model"
)
DEFAULT_OUTPUT = ROOT / "browser_extension/soop-clean-chat/public/model"
DEFAULT_TEST_DATA = ROOT / "data/kcelectra_current_only_20260831/aflol/test.jsonl"
MAX_LENGTH = 96


class LogitsOnly(nn.Module):
    def __init__(self, model: nn.Module) -> None:
        super().__init__()
        self.model = model

    def forward(
        self,
        input_ids: torch.Tensor,
        attention_mask: torch.Tensor,
        token_type_ids: torch.Tensor,
    ) -> torch.Tensor:
        return self.model(
            input_ids=input_ids,
            attention_mask=attention_mask,
            token_type_ids=token_type_ids,
        ).logits


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--test-data", type=Path, default=DEFAULT_TEST_DATA)
    parser.add_argument("--max-length", type=int, default=MAX_LENGTH)
    parser.add_argument(
        "--threshold",
        type=float,
        help="배포 임계값. 생략하면 모델 실행 폴더의 moderation_config.json을 사용합니다.",
    )
    return parser.parse_args()


def deployment_threshold(model_dir: Path, override: float | None) -> tuple[float, str]:
    if override is not None:
        threshold = override
        source = "cli"
    else:
        config_paths = (
            model_dir / "moderation_config.json",
            model_dir.parent / "moderation_config.json",
        )
        config_path = next((path for path in config_paths if path.exists()), None)
        if config_path is None:
            threshold = 0.9
            source = "fallback"
        else:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            threshold = float(config["block_threshold"])
            source = str(config_path)
    if not 0.0 < threshold < 1.0:
        raise ValueError(f"threshold must be between 0 and 1: {threshold}")
    return threshold, source


def softmax(logits: np.ndarray) -> np.ndarray:
    logits = logits - logits.max(axis=-1, keepdims=True)
    values = np.exp(logits)
    return values / values.sum(axis=-1, keepdims=True)


def model_size(path: Path) -> int:
    return path.stat().st_size


def run_ort(session: ort.InferenceSession, encoded: dict[str, torch.Tensor]) -> np.ndarray:
    inputs = {
        name: encoded[name].detach().cpu().numpy().astype(np.int64)
        for name in ("input_ids", "attention_mask", "token_type_ids")
    }
    return session.run(["logits"], inputs)[0]


def load_test_rows(path: Path) -> tuple[list[str], np.ndarray]:
    texts: list[str] = []
    labels: list[int] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if row["label"] not in {"allow", "block"}:
                continue
            texts.append(str(row["text"]))
            labels.append(0 if row["label"] == "allow" else 1)
    return texts, np.asarray(labels, dtype=np.int64)


def predict_probabilities(
    session: ort.InferenceSession,
    tokenizer: object,
    texts: list[str],
    *,
    max_length: int,
    batch_size: int = 64,
) -> np.ndarray:
    probabilities: list[np.ndarray] = []
    for start in range(0, len(texts), batch_size):
        encoded = tokenizer(
            texts[start : start + batch_size],
            padding=True,
            truncation=True,
            max_length=max_length,
            return_tensors="pt",
        )
        probabilities.append(softmax(run_ort(session, encoded))[:, 1])
    return np.concatenate(probabilities)


def binary_metrics(labels: np.ndarray, probabilities: np.ndarray, threshold: float) -> dict:
    predictions = probabilities >= threshold
    positive = labels == 1
    tp = int(np.sum(predictions & positive))
    fp = int(np.sum(predictions & ~positive))
    fn = int(np.sum(~predictions & positive))
    tn = int(np.sum(~predictions & ~positive))
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "confusion_matrix": [[tn, fp], [fn, tp]],
        "block_precision": round(precision, 8),
        "block_recall": round(recall, 8),
        "block_f1": round(f1, 8),
    }


def main() -> None:
    args = parse_args()
    model_dir = args.model.resolve()
    output_dir = args.output.resolve()
    test_data = args.test_data.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    model = AutoModelForSequenceClassification.from_pretrained(
        model_dir, local_files_only=True
    ).cpu().eval()
    wrapped = LogitsOnly(model).cpu().eval()

    sample_messages = [
        "잘하네",
        "오늘 경기 재밌다",
        "진짜 못한다",
        "벤치나 가라",
        "윤어게인",
        "선수한테 왜 그러냐",
        "ㅋㅋㅋㅋㅋㅋ",
        "그 플레이는 좀 아쉽네",
    ]
    encoded = tokenizer(
        sample_messages,
        padding=True,
        truncation=True,
        max_length=args.max_length,
        return_tensors="pt",
    )

    with torch.inference_mode():
        torch_logits = wrapped(
            encoded["input_ids"],
            encoded["attention_mask"],
            encoded["token_type_ids"],
        ).detach().cpu().numpy()

    onnx_dir = output_dir / "onnx"
    onnx_dir.mkdir(parents=True, exist_ok=True)
    fp16_path = onnx_dir / "model_fp16.onnx"
    with tempfile.TemporaryDirectory(prefix="clean-chat-onnx-") as temp_dir:
        fp32_path = Path(temp_dir) / "model_fp32.onnx"
        torch.onnx.export(
            wrapped,
            (
                encoded["input_ids"][:2],
                encoded["attention_mask"][:2],
                encoded["token_type_ids"][:2],
            ),
            fp32_path,
            input_names=["input_ids", "attention_mask", "token_type_ids"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "batch_size", 1: "sequence_length"},
                "attention_mask": {0: "batch_size", 1: "sequence_length"},
                "token_type_ids": {0: "batch_size", 1: "sequence_length"},
                "logits": {0: "batch_size"},
            },
            opset_version=17,
            do_constant_folding=True,
            dynamo=False,
        )

        fp32_session = ort.InferenceSession(
            str(fp32_path), providers=["CPUExecutionProvider"]
        )
        fp32_logits = run_ort(fp32_session, encoded)

        fp32_model = onnx.load(fp32_path)
        fp16_model = convert_float_to_float16(
            fp32_model,
            keep_io_types=True,
            disable_shape_infer=False,
        )
        onnx.save(fp16_model, fp16_path)

    fp16_session = ort.InferenceSession(
        str(fp16_path), providers=["CPUExecutionProvider"]
    )
    fp16_logits = run_ort(fp16_session, encoded)
    torch_probs = softmax(torch_logits)
    fp32_probs = softmax(fp32_logits)
    fp16_probs = softmax(fp16_logits)

    for file_name in ("config.json", "tokenizer.json", "tokenizer_config.json"):
        shutil.copy2(model_dir / file_name, output_dir / file_name)

    tokenizer_data = json.loads((output_dir / "tokenizer.json").read_text())
    tokenizer_data["truncation"] = {
        "direction": "Right",
        "max_length": args.max_length,
        "strategy": "LongestFirst",
        "stride": 0,
    }
    (output_dir / "tokenizer.json").write_text(
        json.dumps(tokenizer_data, ensure_ascii=False, separators=(",", ":"))
    )

    test_texts, test_labels = load_test_rows(test_data)
    fp32_test_probs = predict_probabilities(
        fp32_session,
        tokenizer,
        test_texts,
        max_length=args.max_length,
    )
    fp16_test_probs = predict_probabilities(
        fp16_session,
        tokenizer,
        test_texts,
        max_length=args.max_length,
    )

    benchmark_encoded = tokenizer(
        sample_messages * 8,
        padding=True,
        truncation=True,
        max_length=args.max_length,
        return_tensors="pt",
    )
    for _ in range(2):
        run_ort(fp16_session, benchmark_encoded)
    durations: list[float] = []
    for _ in range(10):
        started = time.perf_counter()
        run_ort(fp16_session, benchmark_encoded)
        durations.append(time.perf_counter() - started)

    fp32_prediction = fp32_probs.argmax(axis=-1)
    fp16_prediction = fp16_probs.argmax(axis=-1)
    threshold, threshold_source = deployment_threshold(model_dir, args.threshold)
    changed_at_threshold = int(
        np.sum((fp32_test_probs >= threshold) != (fp16_test_probs >= threshold))
    )
    source_model = (
        str(model_dir.relative_to(ROOT))
        if model_dir.is_relative_to(ROOT)
        else str(model_dir)
    )
    source_test_data = (
        str(test_data.relative_to(ROOT))
        if test_data.is_relative_to(ROOT)
        else str(test_data)
    )
    report = {
        "source_model": source_model,
        "source_test_data": source_test_data,
        "format": "onnx-fp16",
        "opset": 17,
        "max_length": args.max_length,
        "labels": {"0": "allow", "1": "block"},
        "threshold_default": threshold,
        "threshold_source": threshold_source,
        "size_bytes": model_size(fp16_path),
        "size_mib": round(model_size(fp16_path) / 1024 / 1024, 2),
        "validation": {
            "fp32_max_probability_difference": float(
                np.abs(torch_probs - fp32_probs).max()
            ),
            "fp16_sample_max_probability_difference": float(
                np.abs(torch_probs - fp16_probs).max()
            ),
            "fp16_sample_same_argmax": bool(
                np.array_equal(fp32_prediction, fp16_prediction)
            ),
            "held_out_rows": len(test_texts),
            "held_out_max_probability_difference": float(
                np.abs(fp32_test_probs - fp16_test_probs).max()
            ),
            "held_out_mean_probability_difference": float(
                np.abs(fp32_test_probs - fp16_test_probs).mean()
            ),
            "held_out_threshold_decision_changes": changed_at_threshold,
            "fp32_at_threshold": binary_metrics(
                test_labels, fp32_test_probs, threshold
            ),
            "fp16_at_threshold": binary_metrics(
                test_labels, fp16_test_probs, threshold
            ),
            "samples": [
                {
                    "text": text,
                    "pytorch_block_probability": round(float(torch_probs[i, 1]), 8),
                    "fp16_block_probability": round(float(fp16_probs[i, 1]), 8),
                }
                for i, text in enumerate(sample_messages)
            ],
        },
        "python_cpu_fp16_benchmark": {
            "batch_size": len(sample_messages) * 8,
            "runs": len(durations),
            "median_ms_per_batch": round(
                sorted(durations)[len(durations) // 2] * 1000, 3
            ),
            "messages_per_second": round(
                (len(sample_messages) * 8) / (sum(durations) / len(durations)), 2
            ),
        },
    }
    if not math.isfinite(
        report["validation"]["held_out_max_probability_difference"]
    ):
        raise RuntimeError("FP16 model produced non-finite probabilities")

    (output_dir / "model_metadata.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
