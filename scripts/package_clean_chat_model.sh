#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "사용법: $0 <학습 모델 디렉터리> <보류 테스트 JSONL>" >&2
  exit 2
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
MODEL_DIR="$1"
TEST_DATA="$2"
EXTENSION_DIR="$PROJECT_DIR/browser_extension/soop-clean-chat"

"$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/scripts/export_clean_chat_onnx.py" \
  --model "$MODEL_DIR" \
  --test-data "$TEST_DATA"

npm --prefix "$EXTENSION_DIR" run package
