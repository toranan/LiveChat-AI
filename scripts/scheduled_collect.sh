#!/bin/zsh
# 지정 시각에 SOOP 채팅 수집(collect-only)을 시작하고, 방송이 꺼질 때까지(또는 종료 시각까지) 끊기면 재시작한다.
# 사용: scripts/scheduled_collect.sh <broadcast_url> <start HH:MM> <end HH:MM|live> [offline_minutes]
#   end=live: 방송이 offline_minutes(기본 15)분 연속 오프라인이면 종료. 안전장치로 시작 후 16시간이면 종료.
set -u
URL="$1"; START="$2"; END="$3"; OFFLINE_MIN="${4:-15}"
cd "$(dirname "$0")/.."
LOG="data/scheduled_collect_$(date +%Y%m%d).log"

to_epoch() { date -j -f "%Y-%m-%d %H:%M" "$(date +%Y-%m-%d) $1" +%s; }
is_live() {
  .venv/bin/python -c "import sys; from chat_cut.soop import resolve_soop_live_endpoints as r; r(sys.argv[1])" "$URL" >/dev/null 2>&1
}
start_ts=$(to_epoch "$START")
if [[ "$END" == live ]]; then
  end_ts=$(( start_ts + 16 * 3600 ))
else
  end_ts=$(to_epoch "$END")
  (( end_ts <= start_ts )) && end_ts=$(( end_ts + 86400 ))
fi

echo "[$(date)] 대기: $START 시작, 종료=$END, $URL" >> "$LOG"
while (( $(date +%s) < start_ts )); do sleep 30; done

pid=""
offline=0
while (( $(date +%s) < end_ts )); do
  if is_live; then
    offline=0
    if [[ -z "$pid" ]] || ! kill -0 $pid 2>/dev/null; then
      echo "[$(date)] 수집 시작" >> "$LOG"
      .venv/bin/chat-cut moderate --broadcast-url "$URL" --collect-only >> "$LOG" 2>&1 &
      pid=$!
    fi
  else
    offline=$(( offline + 1 ))
    echo "[$(date)] 방송 오프라인 감지 ($offline/$OFFLINE_MIN분)" >> "$LOG"
    if [[ "$END" == live ]] && (( offline >= OFFLINE_MIN )); then
      echo "[$(date)] 방송 종료로 판단" >> "$LOG"
      break
    fi
  fi
  sleep 60
done

if [[ -n "$pid" ]] && kill -0 $pid 2>/dev/null; then
  kill -INT $pid; sleep 5; kill $pid 2>/dev/null
fi
echo "[$(date)] 예약 수집 종료" >> "$LOG"
