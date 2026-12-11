# Chat-Cut MVP

채팅 밀도(velocity) 기반으로 하이라이트를 감지하고, HLS VOD에서 해당 구간만 핀포인트 추출해 숏폼을 자동 생성하는 MVP입니다.

## MVP 파이프라인

1. `detect`: 채팅 이벤트를 슬라이딩 윈도우로 분석해 하이라이트 시점(`T`) 감지
2. `extract`: HLS(`m3u8`)에서 `[T-20, T+40]` 구간 세그먼트만 다운로드
3. `render`: FFmpeg로 세로형(9:16) 렌더 + (선택) 캠 상단 분할
4. `subtitle`: Whisper로 SRT 생성 후 영상에 자막 버닝

## 요구사항

- Python 3.10+
- `ffmpeg` 설치
- YouTube 모드 사용 시 `yt-dlp` 설치
- Whisper CLI (`pip install openai-whisper`) 또는 `whisper` 명령 제공
- 웹 UI 사용 시: `pip install -e ".[web]"`

## 설치

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
pip install -e ".[dev]"
```

웹 UI까지 같이 설치:

```bash
pip install -e ".[web]"
```

YouTube 실험 모드까지 같이 설치:

```bash
pip install -e ".[web,youtube]"
```

## 채팅 데이터 포맷

`samples/chat_events.ndjson` 예시 형식:

```json
{"ts": 120.5, "user": "u10", "message": "ㅋㅋㅋㅋㅋㅋ"}
```

- `ts`: 방송 시작 기준 초(second)
- `message`: 채팅 텍스트
- `user`: 선택

## 빠른 사용

### 1) 하이라이트 감지

```bash
chat-cut init-db --db data/chatcut.db
chat-cut detect-file --chat-file samples/chat_events.ndjson --db data/chatcut.db --window 12 --threshold 0.9 --cooldown 30
chat-cut list-highlights --db data/chatcut.db
```

### 2) 특정 타임스탬프 구간만 HLS 추출

```bash
chat-cut extract-chunk \
  --m3u8-url "https://example.com/vod/master.m3u8" \
  --event-ts 330 \
  --pre-sec 20 \
  --post-sec 40 \
  --output outputs/raw/clip_330.mp4
```

### 3) 세로 변환 + 자막 버닝

```bash
chat-cut render-vertical \
  --input-video outputs/raw/clip_330.mp4 \
  --output-video outputs/vertical/clip_330.mp4 \
  --title "선넘네...\n계약 위반!!"

chat-cut subtitle \
  --input-video outputs/vertical/clip_330.mp4 \
  --output-srt outputs/srt/clip_330.srt \
  --output-video outputs/final/clip_330.mp4 \
  --whisper-model small \
  --whisper-lang ko \
  --subtitle-style "FontSize=26,PrimaryColour=&H00FFFFFF,BorderStyle=3,BackColour=&H40000000,Outline=0,Shadow=0,MarginV=90"
```

### 4) 원샷 MVP 실행

```bash
chat-cut run-mvp \
  --chat-file samples/chat_events.ndjson \
  --m3u8-url "https://example.com/vod/master.m3u8" \
  --output-dir outputs \
  --title "선넘네...\n계약 위반!!" \
  --subtitle-style "FontSize=26,PrimaryColour=&H00FFFFFF,BorderStyle=3,BackColour=&H40000000,Outline=0,Shadow=0,MarginV=90" \
  --threshold 0.9 \
  --max-clips 3
```

### 5) 실시간 라이브 모드 (트리거 후 60초 지연 기본)

```bash
chat-cut live-mvp \
  --ws-url "wss://example.com/live/chat" \
  --m3u8-url "https://example.com/live/master.m3u8" \
  --output-dir outputs_live \
  --run-seconds 300 \
  --trigger-delay-sec 60 \
  --max-clips 2 \
  --title "지금 뭐야;;"
```

- `--trigger-delay-sec 60`:
  채팅 급증 감지 직후 바로 자르지 않고 60초 기다렸다가 클립을 생성해, 이벤트 뒤쪽 맥락까지 포함합니다.
- 자막이 필요하면 `--with-subtitle` 옵션을 추가하세요.

SOOP(숲)는 방송 페이지 링크만으로도 실행할 수 있습니다:

```bash
chat-cut live-mvp \
  --broadcast-url "https://play.sooplive.co.kr/tjrdbs999" \
  --output-dir outputs_live \
  --run-seconds 300 \
  --trigger-delay-sec 60 \
  --max-clips 2
```

- 내부적으로 SOOP 공식 `player_live_api.php` / `broad_stream_assign.html` 경로를 사용해 `ws_url` + `m3u8_url`을 해석합니다.
- SOOP 채팅은 JSON websocket이 아니라 전용 바이너리 프로토콜이므로, 프로젝트 안에서 SOOP 전용 파서로 자동 처리됩니다.

## 웹 UI 사용

브라우저에서 업로드/실행/결과 확인을 한 번에 하려면:

```bash
chat-cut-web --host 127.0.0.1 --port 8000
```

그 다음 브라우저에서 `http://127.0.0.1:8000` 접속:

1. `Mode` 선택
2. File 모드: 채팅 파일(`.ndjson` or `.json`) + `m3u8` 입력
3. Live 모드:
   - 일반 플랫폼: `ws_url` + `m3u8`
   - SOOP: `broadcast_url`만 입력해도 내부에서 자동 해석
4. YouTube 모드:
   - 유튜브 링크 입력
   - `Most Replayed` 우선 분석, 실패 시 오디오 피크 fallback
5. 필요 시 상단 제목/자막 스타일 설정
6. `Run Pipeline` 클릭
7. 상태/로그/결과 영상 확인

## CLI 명령

```bash
chat-cut --help
```

- `init-db`
- `detect-file`
- `detect-websocket`
- `list-highlights`
- `extract-chunk`
- `render-vertical`
- `subtitle`
- `run-mvp`
- `live-mvp`
- `youtube-mvp`
- `chat-cut-web` (web UI server)

## YouTube 실험 모드

CLI:

```bash
chat-cut youtube-mvp \
  --youtube-url "https://www.youtube.com/watch?v=VIDEO_ID" \
  --output-dir outputs_youtube \
  --strategy auto \
  --clip-duration-sec 45 \
  --max-clips 3 \
  --with-subtitle
```

설명:

- `auto`: `Most Replayed` 추출을 먼저 시도하고, 실패하면 오디오 피크 기반으로 후보를 뽑습니다.
- `most_replayed`: `Most Replayed` 추출을 우선 시도합니다. 현재 구현상 실패 시에도 오디오 피크로 fallback 됩니다.
- `audio_peak`: `Most Replayed`를 건너뛰고 다운로드한 영상의 오디오 에너지 피크만 사용합니다.

주의:

- `Most Replayed` 추출은 실험 기능입니다.
- YouTube 페이지 구조 변경, 지역/로그인 상태, 영상 공개 상태에 따라 실패할 수 있습니다.
- 실패 시 영상 다운로드 후 오디오 피크 기반으로 후보를 생성합니다.

## 주의사항

- 실서비스 연결 시 `ts`가 VOD 타임라인과 정확히 일치해야 합니다.
- HLS 구조마다 세그먼트 경계 정밀도가 다르므로, 최종 trim에서 재인코딩 fallback이 동작할 수 있습니다.
- Whisper 속도를 높이려면 GPU 환경 또는 `faster-whisper`로 교체를 권장합니다.
