from __future__ import annotations

import hashlib
import json
import math
import random
import re
import sqlite3
import time
import unicodedata
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence


LABEL_TO_ID = {"allow": 0, "caution": 1, "block": 2}
ID_TO_LABEL = {value: key for key, value in LABEL_TO_ID.items()}
DEFAULT_MODEL_NAME = "skt/A.X-Encoder-base"


@dataclass(slots=True)
class DatasetExample:
    raw_id: int
    user_id: str | None
    message: str
    text: str
    label: str
    label_id: int
    group_key: str
    created_at: str
    context_ids: list[int]


@dataclass(slots=True)
class PreparedDataset:
    output_dir: Path
    manifest_path: Path
    counts: dict[str, dict[str, int]]
    conflict_groups: int
    dropped_duplicates: int


def normalize_group_text(message: str) -> str:
    """Group visually equivalent chat so duplicates cannot leak across splits."""
    text = unicodedata.normalize("NFKC", message).casefold()
    text = "".join(ch for ch in text if ch.isalnum() or "\u3131" <= ch <= "\u318e")
    text = re.sub(r"(.)\1{2,}", r"\1\1\1", text)
    return text or "<empty>"


def _stable_digest(seed: int, value: str) -> str:
    return hashlib.sha256(f"{seed}\x1f{value}".encode("utf-8")).hexdigest()


def _format_model_text(
    message: str,
    same_user_context: Sequence[tuple[int, str]],
    global_context: Sequence[tuple[int, str]],
) -> str:
    # Keep current-only training byte-for-byte compatible with live inference.
    if not same_user_context and not global_context:
        return message
    parts: list[str] = []
    if same_user_context:
        parts.append("[같은 사용자 이전] " + " [SEP] ".join(text for _id, text in same_user_context))
    if global_context:
        parts.append("[주변 채팅] " + " [SEP] ".join(text for _id, text in global_context))
    parts.append(f"[현재 채팅] {message}")
    return "\n".join(parts)


def load_labeled_examples(
    db_path: str | Path,
    streamer_id: str,
    *,
    same_user_context_size: int = 2,
    global_context_size: int = 3,
    max_per_group_label: int = 2,
) -> tuple[list[DatasetExample], dict[str, int]]:
    """Read raw chat chronologically and attach only context that came before it."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, user_id, message, moderation_level, created_at
            FROM raw_chat_messages
            WHERE streamer_id = ?
            ORDER BY id ASC
            """,
            (streamer_id,),
        ).fetchall()
    finally:
        conn.close()

    per_user: dict[str, deque[tuple[int, str]]] = defaultdict(
        lambda: deque(maxlen=max(1, same_user_context_size))
    )
    recent_global: deque[tuple[int, str, str | None]] = deque(
        maxlen=max(10, global_context_size * 4)
    )
    candidates: list[DatasetExample] = []

    for row in rows:
        raw_id = int(row["id"])
        user_id = str(row["user_id"]) if row["user_id"] is not None else None
        message = str(row["message"]).strip()
        level = str(row["moderation_level"] or "")

        same_user = (
            list(per_user[user_id])[-same_user_context_size:]
            if user_id and same_user_context_size > 0
            else []
        )
        nearby: list[tuple[int, str]] = []
        if global_context_size > 0:
            for context_id, context_message, context_user in reversed(recent_global):
                if context_user == user_id:
                    continue
                nearby.append((context_id, context_message))
                if len(nearby) >= global_context_size:
                    break
        nearby.reverse()

        if message and level in LABEL_TO_ID:
            candidates.append(
                DatasetExample(
                    raw_id=raw_id,
                    user_id=user_id,
                    message=message,
                    text=_format_model_text(message, same_user, nearby),
                    label=level,
                    label_id=LABEL_TO_ID[level],
                    group_key=normalize_group_text(message),
                    created_at=str(row["created_at"] or ""),
                    context_ids=[item[0] for item in same_user + nearby],
                )
            )

        if message:
            if user_id:
                per_user[user_id].append((raw_id, message))
            recent_global.append((raw_id, message, user_id))

    by_group_label: dict[tuple[str, int], list[DatasetExample]] = defaultdict(list)
    labels_by_group: dict[str, set[int]] = defaultdict(set)
    for example in candidates:
        by_group_label[(example.group_key, example.label_id)].append(example)
        labels_by_group[example.group_key].add(example.label_id)

    kept: list[DatasetExample] = []
    dropped = 0
    for key in sorted(by_group_label):
        examples = sorted(
            by_group_label[key],
            key=lambda item: _stable_digest(17, f"{item.raw_id}:{item.text}"),
        )
        kept.extend(examples[:max_per_group_label])
        dropped += max(0, len(examples) - max_per_group_label)

    stats = {
        "raw_labeled_rows": len(candidates),
        "kept_examples": len(kept),
        "dropped_duplicates": dropped,
        "unique_groups": len(labels_by_group),
        "conflict_groups": sum(1 for labels in labels_by_group.values() if len(labels) > 1),
    }
    return kept, stats


def _assign_group_splits(
    examples: Sequence[DatasetExample],
    *,
    validation_ratio: float,
    test_ratio: float,
    seed: int,
) -> dict[str, str]:
    labels_by_group: dict[str, set[int]] = defaultdict(set)
    for example in examples:
        labels_by_group[example.group_key].add(example.label_id)

    # A group with conflicting labels is bucketed by its most severe label, while
    # all rows in the group still remain in exactly one split.
    buckets: dict[int, list[str]] = defaultdict(list)
    for group_key, labels in labels_by_group.items():
        buckets[max(labels)].append(group_key)

    assignments: dict[str, str] = {}
    for label_id, group_keys in sorted(buckets.items()):
        ordered = sorted(group_keys, key=lambda key: _stable_digest(seed + label_id, key))
        n = len(ordered)
        n_test = max(1, round(n * test_ratio)) if n >= 3 else 0
        n_validation = max(1, round(n * validation_ratio)) if n >= 3 else 0
        if n_test + n_validation >= n:
            n_validation = max(0, n - n_test - 1)
        for index, group_key in enumerate(ordered):
            if index < n_test:
                split = "test"
            elif index < n_test + n_validation:
                split = "validation"
            else:
                split = "train"
            assignments[group_key] = split
    return assignments


def _write_jsonl(path: Path, examples: Iterable[DatasetExample]) -> int:
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for example in examples:
            handle.write(json.dumps(asdict(example), ensure_ascii=False) + "\n")
            count += 1
    return count


def prepare_dataset(
    db_path: str | Path,
    streamer_id: str,
    output_dir: str | Path,
    *,
    validation_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 42,
    same_user_context_size: int = 2,
    global_context_size: int = 3,
    max_per_group_label: int = 2,
) -> PreparedDataset:
    if validation_ratio < 0 or test_ratio < 0 or validation_ratio + test_ratio >= 0.8:
        raise ValueError("validation_ratio와 test_ratio 합은 0 이상 0.8 미만이어야 합니다")

    examples, stats = load_labeled_examples(
        db_path,
        streamer_id,
        same_user_context_size=same_user_context_size,
        global_context_size=global_context_size,
        max_per_group_label=max_per_group_label,
    )
    if not examples:
        raise ValueError(f"{streamer_id!r}에 3단계 수동 라벨이 없습니다")

    split_by_group = _assign_group_splits(
        examples,
        validation_ratio=validation_ratio,
        test_ratio=test_ratio,
        seed=seed,
    )
    splits: dict[str, list[DatasetExample]] = {"train": [], "validation": [], "test": []}
    for example in examples:
        splits[split_by_group[example.group_key]].append(example)

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    counts: dict[str, dict[str, int]] = {}
    for split, split_examples in splits.items():
        ordered = sorted(split_examples, key=lambda item: item.raw_id)
        _write_jsonl(output_path / f"{split}.jsonl", ordered)
        counts[split] = {
            label: sum(1 for example in ordered if example.label == label)
            for label in LABEL_TO_ID
        }
        counts[split]["total"] = len(ordered)

    fingerprint_input = "\n".join(
        f"{example.raw_id}\t{example.group_key}\t{example.label_id}"
        for example in sorted(examples, key=lambda item: item.raw_id)
    )
    manifest = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "db_path": str(Path(db_path).resolve()),
        "streamer_id": streamer_id,
        "labels": LABEL_TO_ID,
        "seed": seed,
        "validation_ratio": validation_ratio,
        "test_ratio": test_ratio,
        "same_user_context_size": same_user_context_size,
        "global_context_size": global_context_size,
        "max_per_group_label": max_per_group_label,
        "counts": counts,
        "source_stats": stats,
        "fingerprint": hashlib.sha256(fingerprint_input.encode("utf-8")).hexdigest(),
        "leakage_rule": "normalized current-message groups stay in one split",
    }
    manifest_path = output_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return PreparedDataset(
        output_dir=output_path,
        manifest_path=manifest_path,
        counts=counts,
        conflict_groups=stats["conflict_groups"],
        dropped_duplicates=stats["dropped_duplicates"],
    )


def load_split(dataset_dir: str | Path, split: str) -> list[dict]:
    path = Path(dataset_dir) / f"{split}.jsonl"
    if not path.exists():
        raise FileNotFoundError(path)
    rows: list[dict] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _classification_metrics(labels: Sequence[int], predictions: Sequence[int]) -> dict:
    from sklearn.metrics import classification_report, confusion_matrix, f1_score

    report = classification_report(
        labels,
        predictions,
        labels=[0, 1, 2],
        target_names=[ID_TO_LABEL[index] for index in range(3)],
        output_dict=True,
        zero_division=0,
    )
    return {
        "macro_f1": float(f1_score(labels, predictions, labels=[0, 1, 2], average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(labels, predictions, labels=[0, 1, 2], average="weighted", zero_division=0)),
        "confusion_matrix": confusion_matrix(labels, predictions, labels=[0, 1, 2]).tolist(),
        "per_class": {
            label: {
                key: float(report[label][key])
                for key in ("precision", "recall", "f1-score")
            }
            for label in LABEL_TO_ID
        },
        "n": len(labels),
    }


def _binary_classification_metrics(labels: Sequence[int], predictions: Sequence[int]) -> dict:
    from sklearn.metrics import classification_report, confusion_matrix, f1_score

    report = classification_report(
        labels,
        predictions,
        labels=[0, 1],
        target_names=["allow", "block"],
        output_dict=True,
        zero_division=0,
    )
    return {
        "macro_f1": float(f1_score(labels, predictions, labels=[0, 1], average="macro", zero_division=0)),
        "weighted_f1": float(f1_score(labels, predictions, labels=[0, 1], average="weighted", zero_division=0)),
        "confusion_matrix": confusion_matrix(labels, predictions, labels=[0, 1]).tolist(),
        "per_class": {
            label: {
                key: float(report[label][key])
                for key in ("precision", "recall", "f1-score")
            }
            for label in ("allow", "block")
        },
        "n": len(labels),
    }


def _binary_only_rows(rows: Sequence[dict]) -> list[dict]:
    return [
        {
            **row,
            "label": "allow" if int(row["label_id"]) == 0 else "block",
            "label_id": 0 if int(row["label_id"]) == 0 else 1,
        }
        for row in rows
        if int(row["label_id"]) != 1
    ]


def _fit_tfidf_pipeline(dataset_dir: str | Path, *, binary: bool = False):
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline

    train = load_split(dataset_dir, "train")
    if binary:
        train = _binary_only_rows(train)
    pipeline = Pipeline(
        [
            (
                "tfidf",
                TfidfVectorizer(
                    analyzer="char_wb",
                    ngram_range=(2, 5),
                    max_features=100_000,
                    sublinear_tf=True,
                ),
            ),
            (
                "classifier",
                LogisticRegression(max_iter=2_000, class_weight="balanced"),
            ),
        ]
    )
    pipeline.fit([row["text"] for row in train], [int(row["label_id"]) for row in train])
    return pipeline


def evaluate_tfidf_baseline(dataset_dir: str | Path) -> dict:
    validation = load_split(dataset_dir, "validation")
    test = load_split(dataset_dir, "test")
    pipeline = _fit_tfidf_pipeline(dataset_dir)
    results = {
        "model": "char_wb TF-IDF + balanced logistic regression",
        "validation": _classification_metrics(
            [int(row["label_id"]) for row in validation],
            pipeline.predict([row["text"] for row in validation]).tolist(),
        ),
        "test": _classification_metrics(
            [int(row["label_id"]) for row in test],
            pipeline.predict([row["text"] for row in test]).tolist(),
        ),
    }
    output_path = Path(dataset_dir) / "tfidf_baseline.json"
    output_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def _ordinal_targets(labels, torch_module):
    return torch_module.stack((labels >= 1, labels >= 2), dim=1).to(dtype=torch_module.float32)


def _ordinal_focal_loss(logits, labels, pos_weight, torch_module, gamma: float = 2.0):
    import torch.nn.functional as functional

    targets = _ordinal_targets(labels, torch_module)
    base_loss = functional.binary_cross_entropy_with_logits(
        logits,
        targets,
        pos_weight=pos_weight,
        reduction="none",
    )
    probabilities = torch_module.sigmoid(logits)
    target_probability = probabilities * targets + (1.0 - probabilities) * (1.0 - targets)
    focal_loss = ((1.0 - target_probability) ** gamma) * base_loss
    monotonic_penalty = torch_module.relu(probabilities[:, 1] - probabilities[:, 0]).mean()
    return focal_loss.mean() + 0.1 * monotonic_penalty


def _predict_ordinal(probabilities: Sequence[Sequence[float]], caution_threshold: float, block_threshold: float) -> list[int]:
    predictions: list[int] = []
    for caution_probability, block_probability in probabilities:
        if block_probability >= block_threshold:
            predictions.append(2)
        elif caution_probability >= caution_threshold:
            predictions.append(1)
        else:
            predictions.append(0)
    return predictions


def _tune_thresholds(labels: Sequence[int], probabilities: Sequence[Sequence[float]]) -> tuple[float, float, dict]:
    best: tuple[float, float, float, dict] | None = None
    candidates = [round(value / 20, 2) for value in range(2, 19)]
    for caution_threshold in candidates:
        for block_threshold in candidates:
            predictions = _predict_ordinal(probabilities, caution_threshold, block_threshold)
            metrics = _classification_metrics(labels, predictions)
            score = metrics["macro_f1"]
            tie_break = metrics["per_class"]["block"]["precision"]
            candidate = (score, tie_break, -abs(caution_threshold - 0.5) - abs(block_threshold - 0.5), metrics)
            if best is None or candidate[:3] > best[:3]:
                best = candidate
                selected = (caution_threshold, block_threshold)
    assert best is not None
    return selected[0], selected[1], best[3]


def _predict_binary(probabilities: Sequence[Sequence[float]], block_threshold: float) -> list[int]:
    return [int(float(row[1]) >= block_threshold) for row in probabilities]


def _tune_binary_threshold(
    labels: Sequence[int], probabilities: Sequence[Sequence[float]]
) -> tuple[float, dict]:
    best: tuple[float, float, float, dict] | None = None
    selected_threshold = 0.5
    for step in range(5, 96):
        threshold = step / 100
        predictions = _predict_binary(probabilities, threshold)
        metrics = _binary_classification_metrics(labels, predictions)
        block_metrics = metrics["per_class"]["block"]
        candidate = (
            block_metrics["f1-score"],
            block_metrics["precision"],
            -abs(threshold - 0.5),
            metrics,
        )
        if best is None or candidate[:3] > best[:3]:
            best = candidate
            selected_threshold = threshold
    assert best is not None
    return selected_threshold, best[3]


class _TorchTextDataset:
    def __init__(self, rows: Sequence[dict], tokenizer, max_length: int) -> None:
        self.rows = list(rows)
        self.tokenizer = tokenizer
        self.max_length = max_length

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index: int) -> dict:
        row = self.rows[index]
        encoded = self.tokenizer(
            row["text"],
            truncation=True,
            max_length=self.max_length,
            padding=False,
        )
        encoded["labels"] = int(row["label_id"])
        return encoded


def _make_collator(tokenizer, torch_module):
    def collate(features: Sequence[dict]):
        features = [dict(item) for item in features]
        labels = torch_module.tensor([item.pop("labels") for item in features], dtype=torch_module.long)
        batch = tokenizer.pad(features, padding=True, return_tensors="pt")
        batch["labels"] = labels
        return batch

    return collate


def _select_device(torch_module, requested: str) -> str:
    if requested != "auto":
        return requested
    if torch_module.cuda.is_available():
        return "cuda"
    if hasattr(torch_module.backends, "mps") and torch_module.backends.mps.is_available():
        return "mps"
    return "cpu"


def _collect_probabilities(
    model,
    loader,
    device: str,
    torch_module,
    *,
    objective: str,
) -> tuple[list[int], list[list[float]]]:
    model.eval()
    labels: list[int] = []
    probabilities: list[list[float]] = []
    with torch_module.inference_mode():
        for batch in loader:
            batch_labels = batch.pop("labels")
            model_inputs = {key: value.to(device) for key, value in batch.items()}
            logits = model(**model_inputs).logits
            if objective in {"multiclass", "binary"}:
                probabilities.extend(torch_module.softmax(logits, dim=-1).detach().cpu().tolist())
            else:
                batch_probabilities = torch_module.sigmoid(logits).detach().cpu().tolist()
                # Enforce the ordinal relation P(block) <= P(caution) at inference.
                for caution_probability, block_probability in batch_probabilities:
                    probabilities.append([caution_probability, min(caution_probability, block_probability)])
            labels.extend(batch_labels.tolist())
    return labels, probabilities


def _class_sample_weights(
    labels: Sequence[int],
    sampling_power: float,
    class_mix: Sequence[float] | None = None,
) -> tuple[list[float], list[float]]:
    if not labels:
        raise ValueError("학습 라벨이 없습니다")
    class_count = max(labels) + 1
    class_counts = [max(1, labels.count(label_id)) for label_id in range(class_count)]
    if class_mix is not None:
        if len(class_mix) != class_count or any(value <= 0 for value in class_mix):
            raise ValueError(f"class_mix는 등급 순서의 양수 {class_count}개여야 합니다")
        total = float(sum(class_mix))
        normalized_mix = [float(value) / total for value in class_mix]
        weights = [normalized_mix[label_id] / class_counts[label_id] for label_id in labels]
        return weights, normalized_mix

    weights = [1.0 / (class_counts[label_id] ** sampling_power) for label_id in labels]
    class_mass = [
        class_counts[label_id] ** (1.0 - sampling_power)
        for label_id in range(class_count)
    ]
    total_mass = sum(class_mass)
    return weights, [value / total_mass for value in class_mass]


def train_ax_model(
    dataset_dir: str | Path,
    output_dir: str | Path,
    *,
    model_name: str = DEFAULT_MODEL_NAME,
    cache_dir: str | Path | None = None,
    epochs: int = 4,
    batch_size: int = 8,
    learning_rate: float = 2e-5,
    head_learning_rate: float = 1e-4,
    max_length: int = 96,
    gradient_accumulation_steps: int = 1,
    device: str = "auto",
    seed: int = 42,
    objective: str = "multiclass",
    sampling_power: float = 1.0,
    class_mix: Sequence[float] | None = None,
    training_dtype: str = "float32",
) -> dict:
    try:
        import torch
        from torch.optim import AdamW
        from torch.utils.data import DataLoader, WeightedRandomSampler
        from transformers import AutoModelForSequenceClassification, AutoTokenizer, get_linear_schedule_with_warmup
    except ImportError as exc:
        raise RuntimeError(
            "A.X 학습 의존성이 없습니다. `pip install -e '.[transformer-moderation]'`를 실행하세요."
        ) from exc

    random.seed(seed)
    torch.manual_seed(seed)
    if objective not in {"multiclass", "binary", "ordinal"}:
        raise ValueError("objective는 multiclass, binary 또는 ordinal이어야 합니다")
    if not 0.0 <= sampling_power <= 1.0:
        raise ValueError("sampling_power는 0과 1 사이여야 합니다")
    if class_mix is not None and objective == "ordinal":
        raise ValueError("class_mix는 multiclass 또는 binary 학습에서만 사용할 수 있습니다")
    if training_dtype not in {"float32", "bfloat16"}:
        raise ValueError("training_dtype은 float32 또는 bfloat16이어야 합니다")
    selected_device = _select_device(torch, device)
    print(f"[ax] device={selected_device} model={model_name}", flush=True)

    train_rows = load_split(dataset_dir, "train")
    validation_rows = load_split(dataset_dir, "validation")
    test_rows = load_split(dataset_dir, "test")
    if objective == "binary":
        train_rows = _binary_only_rows(train_rows)
        validation_rows = _binary_only_rows(validation_rows)
        test_rows = _binary_only_rows(test_rows)
    resolved_cache = str(Path(cache_dir)) if cache_dir else None
    tokenizer = AutoTokenizer.from_pretrained(model_name, cache_dir=resolved_cache)
    requested_dtype = torch.float32 if training_dtype == "float32" else torch.bfloat16
    if objective == "multiclass":
        model_labels = {index: ID_TO_LABEL[index] for index in range(3)}
        model = AutoModelForSequenceClassification.from_pretrained(
            model_name,
            cache_dir=resolved_cache,
            num_labels=3,
            id2label=model_labels,
            label2id={label: index for index, label in model_labels.items()},
            dtype=requested_dtype,
        )
    elif objective == "binary":
        model = AutoModelForSequenceClassification.from_pretrained(
            model_name,
            cache_dir=resolved_cache,
            num_labels=2,
            id2label={0: "allow", 1: "block"},
            label2id={"allow": 0, "block": 1},
            dtype=requested_dtype,
        )
    else:
        model = AutoModelForSequenceClassification.from_pretrained(
            model_name,
            cache_dir=resolved_cache,
            num_labels=2,
            id2label={0: "at_least_caution", 1: "block"},
            label2id={"at_least_caution": 0, "block": 1},
            dtype=requested_dtype,
        )
    # AdamW state follows parameter dtype. Keep full fine-tuning in FP32 on
    # Apple MPS so small updates are not quantized away in BF16 parameters.
    if training_dtype == "float32":
        model.float()
    model.to(selected_device)

    collate = _make_collator(tokenizer, torch)
    train_labels = [int(row["label_id"]) for row in train_rows]
    sampler = None
    shuffle = True
    effective_class_mix: list[float] | None = None
    if objective in {"multiclass", "binary"}:
        sample_weights, effective_class_mix = _class_sample_weights(
            train_labels,
            sampling_power,
            class_mix,
        )
        print(
            "[ax] sampled class mix="
            + "/".join(f"{value:.1%}" for value in effective_class_mix)
            + (" (allow/block)" if objective == "binary" else " (allow/caution/block)"),
            flush=True,
        )
        sampler_generator = torch.Generator()
        sampler_generator.manual_seed(seed)
        sampler = WeightedRandomSampler(
            sample_weights,
            num_samples=len(sample_weights),
            replacement=True,
            generator=sampler_generator,
        )
        shuffle = False
    train_loader = DataLoader(
        _TorchTextDataset(train_rows, tokenizer, max_length),
        batch_size=batch_size,
        shuffle=shuffle,
        sampler=sampler,
        collate_fn=collate,
        num_workers=0,
    )
    validation_loader = DataLoader(
        _TorchTextDataset(validation_rows, tokenizer, max_length),
        batch_size=batch_size,
        shuffle=False,
        collate_fn=collate,
        num_workers=0,
    )
    test_loader = DataLoader(
        _TorchTextDataset(test_rows, tokenizer, max_length),
        batch_size=batch_size,
        shuffle=False,
        collate_fn=collate,
        num_workers=0,
    )

    threshold_positives = [sum(label >= threshold for label in train_labels) for threshold in (1, 2)]
    pos_weight_values = []
    for positives in threshold_positives:
        negatives = len(train_labels) - positives
        pos_weight_values.append(min(20.0, negatives / max(1, positives)))
    pos_weight = torch.tensor(pos_weight_values, dtype=torch.float32, device=selected_device)

    no_decay = ("bias", "LayerNorm.weight", "layer_norm.weight", "norm.weight")
    def is_classifier_parameter(name: str) -> bool:
        return name.startswith("classifier.") or ".classifier." in name

    backbone_decay = [
        parameter
        for name, parameter in model.named_parameters()
        if not any(key in name for key in no_decay)
        and not is_classifier_parameter(name)
    ]
    backbone_no_decay = [
        parameter
        for name, parameter in model.named_parameters()
        if any(key in name for key in no_decay)
        and not is_classifier_parameter(name)
    ]
    classifier_parameters = [
        parameter
        for name, parameter in model.named_parameters()
        if is_classifier_parameter(name)
    ]
    optimizer_groups = [
        {
            "params": backbone_decay,
            "weight_decay": 0.01,
            "lr": learning_rate,
        },
        {
            "params": backbone_no_decay,
            "weight_decay": 0.0,
            "lr": learning_rate,
        },
        {
            "params": classifier_parameters,
            "weight_decay": 0.01,
            "lr": head_learning_rate,
        },
    ]
    optimizer = AdamW(optimizer_groups, lr=learning_rate)
    updates_per_epoch = math.ceil(len(train_loader) / max(1, gradient_accumulation_steps))
    total_updates = max(1, updates_per_epoch * epochs)
    scheduler = get_linear_schedule_with_warmup(
        optimizer,
        num_warmup_steps=max(1, round(total_updates * 0.1)),
        num_training_steps=total_updates,
    )

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = Path(output_dir) / timestamp
    checkpoint_dir = run_dir / "model"
    run_dir.mkdir(parents=True, exist_ok=False)
    best_macro_f1 = -1.0
    best_thresholds = (0.5, 0.5)
    best_validation_metrics: dict = {}
    history: list[dict] = []

    for epoch in range(1, epochs + 1):
        model.train()
        optimizer.zero_grad(set_to_none=True)
        running_loss = 0.0
        epoch_started = time.perf_counter()
        for step, batch in enumerate(train_loader, start=1):
            labels = batch.pop("labels").to(selected_device)
            model_inputs = {key: value.to(selected_device) for key, value in batch.items()}
            logits = model(**model_inputs).logits
            if objective in {"multiclass", "binary"}:
                import torch.nn.functional as functional

                loss = functional.cross_entropy(logits, labels, label_smoothing=0.05)
            else:
                loss = _ordinal_focal_loss(logits, labels, pos_weight, torch)
            (loss / gradient_accumulation_steps).backward()
            running_loss += float(loss.detach().cpu())
            if step % gradient_accumulation_steps == 0 or step == len(train_loader):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
            if step % 100 == 0 or step == len(train_loader):
                elapsed = time.perf_counter() - epoch_started
                examples_per_second = (step * batch_size) / max(elapsed, 1e-9)
                print(
                    f"[ax] epoch={epoch}/{epochs} step={step}/{len(train_loader)} "
                    f"loss={running_loss / step:.4f} speed={examples_per_second:.1f} examples/s",
                    flush=True,
                )

        validation_labels, validation_probabilities = _collect_probabilities(
            model,
            validation_loader,
            selected_device,
            torch,
            objective=objective,
        )
        if objective == "multiclass":
            validation_predictions = [max(range(3), key=lambda index: row[index]) for row in validation_probabilities]
            validation_metrics = _classification_metrics(validation_labels, validation_predictions)
            caution_threshold, block_threshold = 0.5, 0.5
        elif objective == "binary":
            block_threshold, validation_metrics = _tune_binary_threshold(
                validation_labels,
                validation_probabilities,
            )
            caution_threshold = block_threshold
        else:
            caution_threshold, block_threshold, validation_metrics = _tune_thresholds(
                validation_labels, validation_probabilities
            )
        epoch_result = {
            "epoch": epoch,
            "loss": running_loss / max(1, len(train_loader)),
            "validation_macro_f1": validation_metrics["macro_f1"],
            "caution_threshold": caution_threshold,
            "block_threshold": block_threshold,
        }
        history.append(epoch_result)
        print(
            f"[ax] epoch={epoch}/{epochs} loss={epoch_result['loss']:.4f} "
            f"val_macro_f1={epoch_result['validation_macro_f1']:.4f} "
            f"thresholds=({caution_threshold:.2f},{block_threshold:.2f})",
            flush=True,
        )
        if validation_metrics["macro_f1"] > best_macro_f1:
            best_macro_f1 = validation_metrics["macro_f1"]
            best_thresholds = (caution_threshold, block_threshold)
            best_validation_metrics = validation_metrics
            model.save_pretrained(checkpoint_dir)
            tokenizer.save_pretrained(checkpoint_dir)

    best_model = AutoModelForSequenceClassification.from_pretrained(checkpoint_dir).to(selected_device)
    test_labels, test_probabilities = _collect_probabilities(
        best_model,
        test_loader,
        selected_device,
        torch,
        objective=objective,
    )
    if objective == "multiclass":
        test_predictions = [max(range(3), key=lambda index: row[index]) for row in test_probabilities]
        test_metrics = _classification_metrics(test_labels, test_predictions)
    elif objective == "binary":
        test_predictions = _predict_binary(test_probabilities, best_thresholds[1])
        test_metrics = _binary_classification_metrics(test_labels, test_predictions)
    else:
        test_predictions = _predict_ordinal(test_probabilities, *best_thresholds)
        test_metrics = _classification_metrics(test_labels, test_predictions)
    manifest = json.loads((Path(dataset_dir) / "manifest.json").read_text(encoding="utf-8"))
    result = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model_name": model_name,
        "model_path": str(checkpoint_dir.resolve()),
        "device": selected_device,
        "training_dtype": str(next(model.parameters()).dtype),
        "max_length": max_length,
        "labels": {"allow": 0, "block": 1} if objective == "binary" else LABEL_TO_ID,
        "output_type": objective,
        "caution_threshold": best_thresholds[0],
        "block_threshold": best_thresholds[1],
        "pos_weight": pos_weight_values,
        "training": {
            "epochs": epochs,
            "batch_size": batch_size,
            "learning_rate": learning_rate,
            "head_learning_rate": head_learning_rate,
            "gradient_accumulation_steps": gradient_accumulation_steps,
            "seed": seed,
            "sampling_power": sampling_power,
            "class_mix": effective_class_mix,
            "training_dtype": training_dtype,
            "history": history,
        },
        "dataset_fingerprint": manifest["fingerprint"],
        "dataset_counts": manifest["counts"],
        "validation": best_validation_metrics,
        "test": test_metrics,
    }
    config_path = run_dir / "moderation_config.json"
    config_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ax] saved={run_dir} test_macro_f1={test_metrics['macro_f1']:.4f}", flush=True)
    return result


class AXModerationClassifier:
    def __init__(self, run_dir: str | Path, device: str = "auto") -> None:
        try:
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as exc:
            raise RuntimeError("A.X 추론 의존성이 설치되지 않았습니다") from exc

        self._torch = torch
        self.run_dir = Path(run_dir)
        self.config = json.loads((self.run_dir / "moderation_config.json").read_text(encoding="utf-8"))
        self.device = _select_device(torch, device)
        model_path = self.run_dir / "model"
        self.tokenizer = AutoTokenizer.from_pretrained(model_path)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_path).to(self.device)
        self.model.eval()

    def predict_batch(self, texts: Sequence[str]) -> list[dict]:
        if not texts:
            return []
        torch = self._torch
        encoded = self.tokenizer(
            list(texts),
            return_tensors="pt",
            truncation=True,
            padding=True,
            max_length=int(self.config["max_length"]),
        )
        encoded = {key: value.to(self.device) for key, value in encoded.items()}
        with torch.inference_mode():
            logits = self.model(**encoded).logits
            if self.config["output_type"] in {"multiclass", "binary"}:
                probability_rows = torch.softmax(logits, dim=-1).detach().cpu().tolist()
            else:
                probability_rows = torch.sigmoid(logits).detach().cpu().tolist()
        results: list[dict] = []
        for probabilities in probability_rows:
            if self.config["output_type"] == "multiclass":
                _allow_probability, caution_only_probability, block_probability = map(float, probabilities)
                caution_probability = caution_only_probability + block_probability
                label_id = max(range(3), key=lambda index: probabilities[index])
                risk_score = caution_only_probability * 0.5 + block_probability
                label = ID_TO_LABEL[label_id]
            elif self.config["output_type"] == "binary":
                _allow_probability, block_probability = map(float, probabilities)
                caution_probability = block_probability
                risk_score = block_probability
                label = (
                    "block"
                    if block_probability >= float(self.config["block_threshold"])
                    else "allow"
                )
            else:
                caution_probability = float(probabilities[0])
                block_probability = min(caution_probability, float(probabilities[1]))
                label_id = _predict_ordinal(
                    [[caution_probability, block_probability]],
                    float(self.config["caution_threshold"]),
                    float(self.config["block_threshold"]),
                )[0]
                risk_score = (caution_probability + block_probability) / 2.0
                label = ID_TO_LABEL[label_id]
            results.append(
                {
                    "label": label,
                    "risk_score": risk_score,
                    "caution_probability": caution_probability,
                    "block_probability": block_probability,
                }
            )
        return results

    def predict(self, text: str) -> dict:
        return self.predict_batch([text])[0]


def calibrate_binary_run(
    run_dir: str | Path,
    dataset_dir: str | Path,
    *,
    device: str = "auto",
    batch_size: int = 32,
) -> dict:
    classifier = AXModerationClassifier(run_dir, device=device)
    if classifier.config["output_type"] != "binary":
        raise ValueError("binary A.X 실행만 보정할 수 있습니다")

    split_results: dict[str, tuple[list[int], list[list[float]]]] = {}
    for split in ("validation", "test"):
        rows = _binary_only_rows(load_split(dataset_dir, split))
        labels = [int(row["label_id"]) for row in rows]
        probabilities: list[list[float]] = []
        for start in range(0, len(rows), batch_size):
            batch = rows[start : start + batch_size]
            predictions = classifier.predict_batch([str(row["text"]) for row in batch])
            probabilities.extend(
                [[1.0 - float(row["block_probability"]), float(row["block_probability"])] for row in predictions]
            )
        split_results[split] = (labels, probabilities)

    validation_labels, validation_probabilities = split_results["validation"]
    threshold, validation_metrics = _tune_binary_threshold(
        validation_labels,
        validation_probabilities,
    )
    test_labels, test_probabilities = split_results["test"]
    test_metrics = _binary_classification_metrics(
        test_labels,
        _predict_binary(test_probabilities, threshold),
    )

    config_path = Path(run_dir) / "moderation_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["caution_threshold"] = threshold
    config["block_threshold"] = threshold
    config["calibration"] = {
        "source": "validation split only",
        "criterion": "block_f1",
        "threshold": threshold,
        "validation": validation_metrics,
        "test": test_metrics,
    }
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config["calibration"]


def _binary_flag_metrics(actual: Sequence[int], predicted: Sequence[int], minimum_level: int) -> dict:
    from sklearn.metrics import f1_score, precision_score, recall_score

    actual_flags = [int(value >= minimum_level) for value in actual]
    predicted_flags = [int(value >= minimum_level) for value in predicted]
    false_positives = sum(1 for truth, prediction in zip(actual_flags, predicted_flags) if not truth and prediction)
    true_negatives = sum(1 for truth, prediction in zip(actual_flags, predicted_flags) if not truth and not prediction)
    return {
        "precision": float(precision_score(actual_flags, predicted_flags, zero_division=0)),
        "recall": float(recall_score(actual_flags, predicted_flags, zero_division=0)),
        "f1": float(f1_score(actual_flags, predicted_flags, zero_division=0)),
        "false_positive_rate": false_positives / max(1, false_positives + true_negatives),
    }


def _percentile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * fraction) - 1))
    return float(ordered[index])


def _load_raw_replay_rows(
    db_path: str | Path,
    streamer_id: str,
    *,
    same_user_context_size: int,
    global_context_size: int,
) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT id, user_id, message, ts
            FROM raw_chat_messages
            WHERE streamer_id = ?
            ORDER BY id ASC
            """,
            (streamer_id,),
        ).fetchall()
    finally:
        conn.close()

    per_user: dict[str, deque[tuple[int, str]]] = defaultdict(
        lambda: deque(maxlen=max(1, same_user_context_size))
    )
    recent_global: deque[tuple[int, str, str | None]] = deque(
        maxlen=max(10, global_context_size * 4)
    )
    replay_rows: list[dict] = []
    for row in rows:
        raw_id = int(row["id"])
        user_id = str(row["user_id"]) if row["user_id"] is not None else None
        message = str(row["message"]).strip()
        same_user = (
            list(per_user[user_id])[-same_user_context_size:]
            if user_id and same_user_context_size > 0
            else []
        )
        nearby: list[tuple[int, str]] = []
        if global_context_size > 0:
            for context_id, context_message, context_user in reversed(recent_global):
                if context_user == user_id:
                    continue
                nearby.append((context_id, context_message))
                if len(nearby) >= global_context_size:
                    break
            nearby.reverse()
        if message:
            replay_rows.append(
                {
                    "raw_id": raw_id,
                    "ts": float(row["ts"]),
                    "text": _format_model_text(message, same_user, nearby),
                }
            )
            if user_id:
                per_user[user_id].append((raw_id, message))
            recent_global.append((raw_id, message, user_id))
    return replay_rows


def replay_ax_model(
    run_dir: str | Path,
    db_path: str | Path,
    streamer_id: str,
    dataset_dir: str | Path,
    *,
    device: str = "auto",
    accuracy_batch_size: int = 32,
    microbatch_ms: int = 100,
    replay_window_seconds: int = 60,
) -> dict:
    classifier = AXModerationClassifier(run_dir, device=device)
    test_rows = load_split(dataset_dir, "test")
    binary_output = classifier.config["output_type"] == "binary"
    if binary_output:
        test_rows = _binary_only_rows(test_rows)

    accuracy_started = time.perf_counter()
    predicted_rows: list[dict] = []
    batch_latencies_ms: list[float] = []
    for start in range(0, len(test_rows), accuracy_batch_size):
        batch = test_rows[start : start + accuracy_batch_size]
        started = time.perf_counter()
        predicted_rows.extend(classifier.predict_batch([str(row["text"]) for row in batch]))
        batch_latencies_ms.append((time.perf_counter() - started) * 1_000.0)
    accuracy_elapsed = time.perf_counter() - accuracy_started
    actual_labels = [int(row["label_id"]) for row in test_rows]
    if binary_output:
        predicted_labels = [int(row["label"] == "block") for row in predicted_rows]
        accuracy_metrics = _binary_classification_metrics(actual_labels, predicted_labels)
        operating_metrics = {
            "general_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=1),
        }
    else:
        predicted_labels = [LABEL_TO_ID[row["label"]] for row in predicted_rows]
        accuracy_metrics = _classification_metrics(actual_labels, predicted_labels)
        operating_metrics = {
            "general_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=2),
            "clean_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=1),
        }

    manifest = json.loads((Path(dataset_dir) / "manifest.json").read_text(encoding="utf-8"))
    replay_rows = _load_raw_replay_rows(
        db_path,
        streamer_id,
        same_user_context_size=int(manifest["same_user_context_size"]),
        global_context_size=int(manifest["global_context_size"]),
    )
    per_second: dict[int, int] = defaultdict(int)
    for row in replay_rows:
        per_second[math.floor(row["ts"])] += 1
    peak_second = max(per_second, key=per_second.get)
    window_start = peak_second - replay_window_seconds / 2
    window_end = window_start + replay_window_seconds
    window_rows = [row for row in replay_rows if window_start <= row["ts"] < window_end]

    buckets: dict[int, list[dict]] = defaultdict(list)
    for row in window_rows:
        bucket = math.floor((row["ts"] - window_start) * 1_000 / microbatch_ms)
        buckets[bucket].append(row)

    replay_latencies_ms: list[float] = []
    queue_delays_ms: list[float] = []
    finish_at_ms = 0.0
    replay_started = time.perf_counter()
    for bucket, batch in sorted(buckets.items()):
        arrival_at_ms = bucket * microbatch_ms
        processing_started_at_ms = max(arrival_at_ms, finish_at_ms)
        queue_delays_ms.append(processing_started_at_ms - arrival_at_ms)
        started = time.perf_counter()
        classifier.predict_batch([str(row["text"]) for row in batch])
        latency_ms = (time.perf_counter() - started) * 1_000.0
        replay_latencies_ms.append(latency_ms)
        finish_at_ms = processing_started_at_ms + latency_ms
    replay_elapsed = time.perf_counter() - replay_started

    result = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_dir": str(Path(run_dir).resolve()),
        "accuracy": {
            **accuracy_metrics,
            **operating_metrics,
            "messages_per_second": len(test_rows) / max(accuracy_elapsed, 1e-9),
            "batch_latency_ms": {
                "p50": _percentile(batch_latencies_ms, 0.50),
                "p95": _percentile(batch_latencies_ms, 0.95),
                "p99": _percentile(batch_latencies_ms, 0.99),
            },
        },
        "live_replay": {
            "total_collected_messages": len(replay_rows),
            "peak_messages_in_one_second": per_second[peak_second],
            "window_seconds": replay_window_seconds,
            "window_messages": len(window_rows),
            "microbatch_ms": microbatch_ms,
            "microbatches": len(buckets),
            "max_microbatch_size": max((len(batch) for batch in buckets.values()), default=0),
            "processing_messages_per_second": len(window_rows) / max(replay_elapsed, 1e-9),
            "latency_ms": {
                "p50": _percentile(replay_latencies_ms, 0.50),
                "p95": _percentile(replay_latencies_ms, 0.95),
                "p99": _percentile(replay_latencies_ms, 0.99),
            },
            "simulated_queue_delay_ms": {
                "p50": _percentile(queue_delays_ms, 0.50),
                "p95": _percentile(queue_delays_ms, 0.95),
                "p99": _percentile(queue_delays_ms, 0.99),
                "max": max(queue_delays_ms, default=0.0),
            },
        },
    }
    output_path = Path(run_dir) / "replay_evaluation.json"
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def replay_tfidf_model(
    db_path: str | Path,
    streamer_id: str,
    dataset_dir: str | Path,
    *,
    accuracy_batch_size: int = 32,
    microbatch_ms: int = 100,
    replay_window_seconds: int = 60,
    binary: bool = False,
) -> dict:
    """Evaluate TF-IDF under the same held-out and chronological replay as A.X."""
    training_started = time.perf_counter()
    pipeline = _fit_tfidf_pipeline(dataset_dir, binary=binary)
    training_elapsed = time.perf_counter() - training_started
    test_rows = load_split(dataset_dir, "test")
    block_threshold = 0.5
    validation_metrics = None
    if binary:
        validation_rows = _binary_only_rows(load_split(dataset_dir, "validation"))
        validation_probabilities = pipeline.predict_proba(
            [str(row["text"]) for row in validation_rows]
        ).tolist()
        block_threshold, validation_metrics = _tune_binary_threshold(
            [int(row["label_id"]) for row in validation_rows],
            validation_probabilities,
        )
        test_rows = _binary_only_rows(test_rows)

    accuracy_started = time.perf_counter()
    predicted_labels: list[int] = []
    batch_latencies_ms: list[float] = []
    for start in range(0, len(test_rows), accuracy_batch_size):
        batch = test_rows[start : start + accuracy_batch_size]
        started = time.perf_counter()
        texts = [str(row["text"]) for row in batch]
        if binary:
            predicted_labels.extend(
                _predict_binary(pipeline.predict_proba(texts).tolist(), block_threshold)
            )
        else:
            predicted_labels.extend(pipeline.predict(texts).tolist())
        batch_latencies_ms.append((time.perf_counter() - started) * 1_000.0)
    accuracy_elapsed = time.perf_counter() - accuracy_started
    actual_labels = [int(row["label_id"]) for row in test_rows]
    if binary:
        accuracy_metrics = _binary_classification_metrics(actual_labels, predicted_labels)
        operating_metrics = {
            "general_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=1),
        }
    else:
        accuracy_metrics = _classification_metrics(actual_labels, predicted_labels)
        operating_metrics = {
            "general_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=2),
            "clean_mode": _binary_flag_metrics(actual_labels, predicted_labels, minimum_level=1),
        }

    manifest = json.loads((Path(dataset_dir) / "manifest.json").read_text(encoding="utf-8"))
    replay_rows = _load_raw_replay_rows(
        db_path,
        streamer_id,
        same_user_context_size=int(manifest["same_user_context_size"]),
        global_context_size=int(manifest["global_context_size"]),
    )
    per_second: dict[int, int] = defaultdict(int)
    for row in replay_rows:
        per_second[math.floor(row["ts"])] += 1
    peak_second = max(per_second, key=per_second.get)
    window_start = peak_second - replay_window_seconds / 2
    window_end = window_start + replay_window_seconds
    window_rows = [row for row in replay_rows if window_start <= row["ts"] < window_end]

    buckets: dict[int, list[dict]] = defaultdict(list)
    for row in window_rows:
        bucket = math.floor((row["ts"] - window_start) * 1_000 / microbatch_ms)
        buckets[bucket].append(row)

    replay_latencies_ms: list[float] = []
    queue_delays_ms: list[float] = []
    finish_at_ms = 0.0
    replay_started = time.perf_counter()
    for bucket, batch in sorted(buckets.items()):
        arrival_at_ms = bucket * microbatch_ms
        processing_started_at_ms = max(arrival_at_ms, finish_at_ms)
        queue_delays_ms.append(processing_started_at_ms - arrival_at_ms)
        started = time.perf_counter()
        texts = [str(row["text"]) for row in batch]
        if binary:
            pipeline.predict_proba(texts)
        else:
            pipeline.predict(texts)
        latency_ms = (time.perf_counter() - started) * 1_000.0
        replay_latencies_ms.append(latency_ms)
        finish_at_ms = processing_started_at_ms + latency_ms
    replay_elapsed = time.perf_counter() - replay_started

    result = {
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model": "char_wb TF-IDF + balanced logistic regression",
        "output_type": "binary" if binary else "multiclass",
        "training_seconds": training_elapsed,
        "block_threshold": block_threshold,
        "validation": validation_metrics,
        "accuracy": {
            **accuracy_metrics,
            **operating_metrics,
            "messages_per_second": len(test_rows) / max(accuracy_elapsed, 1e-9),
            "batch_latency_ms": {
                "p50": _percentile(batch_latencies_ms, 0.50),
                "p95": _percentile(batch_latencies_ms, 0.95),
                "p99": _percentile(batch_latencies_ms, 0.99),
            },
        },
        "live_replay": {
            "total_collected_messages": len(replay_rows),
            "peak_messages_in_one_second": per_second[peak_second],
            "window_seconds": replay_window_seconds,
            "window_messages": len(window_rows),
            "microbatch_ms": microbatch_ms,
            "microbatches": len(buckets),
            "max_microbatch_size": max((len(batch) for batch in buckets.values()), default=0),
            "processing_messages_per_second": len(window_rows) / max(replay_elapsed, 1e-9),
            "latency_ms": {
                "p50": _percentile(replay_latencies_ms, 0.50),
                "p95": _percentile(replay_latencies_ms, 0.95),
                "p99": _percentile(replay_latencies_ms, 0.99),
            },
            "simulated_queue_delay_ms": {
                "p50": _percentile(queue_delays_ms, 0.50),
                "p95": _percentile(queue_delays_ms, 0.95),
                "p99": _percentile(queue_delays_ms, 0.99),
                "max": max(queue_delays_ms, default=0.0),
            },
        },
    }
    output_name = "tfidf_binary_replay_evaluation.json" if binary else "tfidf_replay_evaluation.json"
    output_path = Path(dataset_dir) / output_name
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
