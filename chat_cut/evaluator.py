from __future__ import annotations

from dataclasses import dataclass


@dataclass
class EvalMetrics:
    precision: float    # 우리가 flag한 것 중 진짜 강퇴 비율 (오탐 방지)
    recall: float       # 진짜 강퇴 중 우리가 잡은 비율 (놓침 방지)
    f1: float           # precision과 recall 조화평균
    pr_auc: float       # threshold 무관 종합 점수
    n_test: int
    n_pos_test: int     # 테스트 셋의 NG 개수

    @property
    def is_valid(self) -> bool:
        return self.n_test >= 10 and self.n_pos_test >= 2

    def __str__(self) -> str:
        return (
            f"P={self.precision:.2f} R={self.recall:.2f} "
            f"F1={self.f1:.2f} PR-AUC={self.pr_auc:.2f} "
            f"(n={self.n_test}, pos={self.n_pos_test})"
        )


def time_based_split(
    messages: list[str],
    labels: list[int],
    test_ratio: float = 0.2,
) -> tuple[list[str], list[int], list[str], list[int]]:
    """DB에서 ts ASC로 가져왔다는 가정 → 뒷쪽 20%가 최신 데이터."""
    n = len(messages)
    split = int(n * (1 - test_ratio))
    return (
        messages[:split], labels[:split],   # train (오래된 데이터)
        messages[split:], labels[split:],   # test  (최신 데이터)
    )


def evaluate_pipeline(pipeline, messages: list[str], labels: list[int]) -> EvalMetrics:
    """sklearn pipeline에 messages 넣어서 결과를 labels와 비교."""
    if not messages:
        return EvalMetrics(0, 0, 0, 0, 0, 0)

    from sklearn.metrics import (
        precision_score, recall_score, f1_score, average_precision_score,
    )

    classes = list(pipeline.classes_)
    if 1 not in classes:
        return EvalMetrics(0, 0, 0, 0, len(labels), sum(labels))

    pos_idx = classes.index(1)
    probas = pipeline.predict_proba(messages)
    probs = [float(p[pos_idx]) for p in probas]
    preds = [1 if p >= 0.5 else 0 for p in probs]

    n_pos = sum(labels)
    pr_auc = (
        float(average_precision_score(labels, probs))
        if n_pos > 0 else 0.0
    )

    return EvalMetrics(
        precision=float(precision_score(labels, preds, zero_division=0)),
        recall=float(recall_score(labels, preds, zero_division=0)),
        f1=float(f1_score(labels, preds, zero_division=0)),
        pr_auc=pr_auc,
        n_test=len(labels),
        n_pos_test=n_pos,
    )


def is_new_better(new: EvalMetrics, old: EvalMetrics | None) -> bool:
    """새 모델 채택할지 결정. 첫 모델이면 무조건 True."""
    if old is None or not old.is_valid:
        return True
    if not new.is_valid:
        return False
    # F1 우선, 동률이면 PR-AUC
    if new.f1 > old.f1 + 0.01:  # 1% 이상 개선
        return True
    if abs(new.f1 - old.f1) < 0.01 and new.pr_auc > old.pr_auc:
        return True
    return False
