from __future__ import annotations

import os
import pickle
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ClassificationResult:
    tier: str      # 'banned_word' | 'local_model' | 'claude_api'
    score: float   # 0.0 ~ 1.0
    decision: str  # 'flag' | 'pass'
    reason: str = ""


class TieredClassifier:
    """
    Tier 0: 금지 단어 (즉시)
    Tier 1: 로컬 ML 모델 (데이터 쌓인 후)
    Tier 2: Claude API (애매하거나 cold start)
    """

    _UNCERTAIN_LOW = 0.3
    _UNCERTAIN_HIGH = 0.7

    def __init__(
        self,
        streamer_id: str,
        rules_text: str,
        banned_words: list[str],
        model_dir: Path,
        banned_examples: list[str] | None = None,
        api_key: str = "",
    ) -> None:
        self.streamer_id = streamer_id
        self.rules_text = rules_text
        self.banned_words = [w.strip().lower() for w in banned_words if w.strip()]
        self.banned_examples = banned_examples or []
        self._api_key = api_key or os.getenv("GEMINI_API_KEY", "")
        self._model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        self._local = _LocalModel.load(streamer_id, model_dir, fallback_streamer_id="global")
        self._model_dir = model_dir

    @property
    def is_local_ready(self) -> bool:
        return self._local.is_ready

    def classify(self, message: str) -> ClassificationResult:
        # Tier 0: 금지 단어
        lowered = message.lower()
        for word in self.banned_words:
            if word in lowered:
                return ClassificationResult(
                    tier="banned_word",
                    score=1.0,
                    decision="flag",
                    reason=f"금지 단어: {word}",
                )

        # Tier 1: 로컬 모델
        if self._local.is_ready:
            score = self._local.predict(message)
            if score >= self._UNCERTAIN_HIGH:
                return ClassificationResult(tier="local_model", score=score, decision="flag")
            if score <= self._UNCERTAIN_LOW:
                return ClassificationResult(tier="local_model", score=score, decision="pass")
            # 애매하면 API로

        # Tier 2: Claude API
        if not self._api_key:
            # API 키가 없으면 애매한 로컬 점수는 보수적으로 통과시킨다.
            # 확실한 flag/pass는 위의 local_model 분기에서 이미 반환된다.
            if self._local.is_ready:
                score = self._local.predict(message)
                return ClassificationResult(
                    tier="local_model",
                    score=score,
                    decision="pass",
                    reason="no_api_key_uncertain",
                )
            return ClassificationResult(tier="claude_api", score=0.0, decision="pass", reason="no_api_key")

        return self._gemini_classify(message)

    def _build_system_prompt(self) -> str:
        examples_block = ""
        if self.banned_examples:
            examples_block = "\n\n[강퇴 예시]\n" + "\n".join(
                f"- {ex}" for ex in self.banned_examples[-15:]
            )
        return (
            f"인터넷 방송 채팅 모더레이터입니다.\n\n"
            f"[규칙]\n{self.rules_text or '(없음)'}"
            f"{examples_block}\n\n"
            "채팅이 규칙 위반이면 1, 정상이면 0만 출력하세요."
        )

    def _parse_response(self, response) -> bool:
        answer = ""
        for part in response.candidates[0].content.parts:
            if hasattr(part, "text") and part.text:
                answer += part.text
        return answer.strip().startswith("1")

    def _gemini_classify(self, message: str) -> ClassificationResult:
        """동기 버전 (단건 테스트용)"""
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self._api_key)
            response = client.models.generate_content(
                model=self._model,
                contents=message,
                config=types.GenerateContentConfig(
                    system_instruction=self._build_system_prompt(),
                    max_output_tokens=5,
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
            is_flag = self._parse_response(response)
            return ClassificationResult(
                tier="gemini_api",
                score=1.0 if is_flag else 0.0,
                decision="flag" if is_flag else "pass",
            )
        except Exception as exc:
            return ClassificationResult(
                tier="gemini_api", score=0.0, decision="pass", reason=f"api_error: {exc}"
            )

    async def gemini_classify_async(self, message: str) -> ClassificationResult:
        """비동기 버전 (파이프라인용) — 여러 메시지 동시 처리 가능"""
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self._api_key)
            response = await client.aio.models.generate_content(
                model=self._model,
                contents=message,
                config=types.GenerateContentConfig(
                    system_instruction=self._build_system_prompt(),
                    max_output_tokens=5,
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
            is_flag = self._parse_response(response)
            return ClassificationResult(
                tier="gemini_api",
                score=1.0 if is_flag else 0.0,
                decision="flag" if is_flag else "pass",
            )
        except Exception as exc:
            return ClassificationResult(
                tier="gemini_api", score=0.0, decision="pass", reason=f"api_error: {exc}"
            )

    def train(self, messages: list[str], labels: list[int]) -> bool:
        ok = self._local.train(messages, labels)
        if ok:
            self._local.save(self._model_dir)
        return ok


class _LocalModel:
    _MIN_PER_CLASS = 10

    def __init__(self, streamer_id: str) -> None:
        self.streamer_id = streamer_id
        self._pipeline = None

    @property
    def is_ready(self) -> bool:
        return self._pipeline is not None

    def predict(self, message: str) -> float:
        if not self._pipeline:
            return 0.0
        proba = self._pipeline.predict_proba([message])[0]
        classes = list(self._pipeline.classes_)
        return float(proba[classes.index(1)]) if 1 in classes else 0.0

    def train(self, messages: list[str], labels: list[int]) -> bool:
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.linear_model import LogisticRegression
            from sklearn.pipeline import Pipeline
        except ImportError:
            return False

        pos = sum(1 for l in labels if l == 1)
        neg = sum(1 for l in labels if l == 0)
        if pos < self._MIN_PER_CLASS or neg < self._MIN_PER_CLASS:
            return False

        self._pipeline = Pipeline([
            ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), max_features=30_000, sublinear_tf=True)),
            ("clf", LogisticRegression(max_iter=1000, class_weight="balanced")),
        ])
        self._pipeline.fit(messages, labels)
        return True

    def save(self, model_dir: Path) -> None:
        model_dir.mkdir(parents=True, exist_ok=True)
        with open(model_dir / f"{self.streamer_id}.pkl", "wb") as f:
            pickle.dump(self._pipeline, f)

    @classmethod
    def load(
        cls,
        streamer_id: str,
        model_dir: Path,
        fallback_streamer_id: str | None = None,
    ) -> _LocalModel:
        inst = cls(streamer_id)
        path = model_dir / f"{streamer_id}.pkl"
        if not path.exists() and fallback_streamer_id and fallback_streamer_id != streamer_id:
            path = model_dir / f"{fallback_streamer_id}.pkl"
        if not path.exists():
            return inst
        with open(path, "rb") as f:
            inst._pipeline = pickle.load(f)
        return inst
