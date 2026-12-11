#!/bin/zsh

set -euo pipefail

cd "${0:A:h}"

CHATMOD_PORT=8002
CHATMOD_URL="http://127.0.0.1:${CHATMOD_PORT}/channel/aflol?tab=raw"

if [[ ! -x .venv/bin/uvicorn ]]; then
  echo "오류: 프로젝트 가상환경(.venv)을 찾을 수 없습니다."
  echo "아무 키나 누르면 종료합니다."
  read -k 1
  exit 1
fi

echo "ChatMod 서버를 ${CHATMOD_URL} 에서 시작합니다."
echo "종료하려면 이 창에서 Control-C를 누르세요."

if /usr/bin/curl -fsS --max-time 2 "${CHATMOD_URL}" >/dev/null 2>&1; then
  echo "이미 실행 중인 서버를 엽니다."
  /usr/bin/open -a "Google Chrome" "${CHATMOD_URL}" || /usr/bin/open "${CHATMOD_URL}"
  exit 0
fi

(
  sleep 2
  /usr/bin/open -a "Google Chrome" "${CHATMOD_URL}" || /usr/bin/open "${CHATMOD_URL}"
) &

exec .venv/bin/uvicorn chat_cut.mod_webapp:app --host 0.0.0.0 --port "${CHATMOD_PORT}"
