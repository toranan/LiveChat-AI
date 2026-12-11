# SOOP 클린채팅 AI — 로컬 전용 Chrome 확장

채팅 원문을 외부 서버로 보내지 않고, 사용자의 Chrome에서 KcELECTRA를 실행해
SOOP 채팅을 필터링합니다.

## 현재 모델

- 원본: `KcELECTRA-base-v2022` 파인튜닝 4에포크
- 입력: 현재 채팅 한 줄, 최대 96토큰
- 브라우저 형식: ONNX FP16
- 기본 임계값: 클린 0.90 / 일반 0.95
- 실행: WebGPU 우선, WASM CPU 대체

모델 변환 결과는 `public/model/model_metadata.json`에 기록됩니다. 단순 INT8
양자화는 보류셋 제재 재현율을 크게 떨어뜨려 사용하지 않습니다.

## 빌드

```bash
.venv/bin/python scripts/export_clean_chat_onnx.py
cd browser_extension/soop-clean-chat
npm install
npm run build
npm run check
npm run package
```

- 개발자 설치 폴더: `dist/`
- Web Store 제출 ZIP: `release/soop-clean-chat-v<버전>.zip`

번들된 추론 워커와 모델을 실제 Chrome WASM 환경에서 점검하려면 다음을 실행합니다.

```bash
.venv/bin/python browser_extension/soop-clean-chat/scripts/browser-smoke-test.py
```

## Chrome에서 직접 설치

1. Chrome에서 `chrome://extensions`를 엽니다.
2. 오른쪽 위 `개발자 모드`를 켭니다.
3. `압축해제된 확장 프로그램을 로드합니다`를 누릅니다.
4. 이 폴더의 `dist` 디렉터리를 선택합니다.
5. SOOP 방송 페이지를 새로고침합니다.

모델이 준비되기 전이나 실행에 실패한 경우에는 원본 채팅을 그대로 보여주는
fail-open 정책을 사용합니다.

## 포트폴리오 영상용 시뮬레이션

모델 결과를 설명하는 16:9 녹화 화면은 확장 프로그램과 분리된 시뮬레이션 페이지로
제공합니다. 이 화면은 정해진 예시와 판정값을 재생하는 데모이며 실제 추론 화면으로
오해되지 않도록 `SIMULATION` 배지를 항상 표시합니다.

```bash
cd browser_extension/soop-clean-chat
npm run build
cd dist
python3 -m http.server 8765 --bind 127.0.0.1
```

- 조작 화면: `http://127.0.0.1:8765/demo.html`
- 바로 자동 재생: `http://127.0.0.1:8765/demo.html?autoplay=1`
- 권장 녹화 크기: 1920×1080, 브라우저 배율 100%
- 단축키: `Space` 재생/일시정지, `R` 처음부터, `1` 원본, `2` CleanChat,
  `H` 하단 녹화 도우미 숨기기

Playwright와 FFmpeg가 설치된 환경에서는 조작 없이 1080p MP4를 만들 수 있습니다.

```bash
/Users/anseung-won/.pyenv/versions/3.10.11/bin/python \
  browser_extension/soop-clean-chat/scripts/render-demo-video.py
```

결과물은 `reports/portfolio_assets/clean_chat_demo_20260913.mp4`에 저장됩니다.

## 실제 테스트셋 평가 화면

아래 페이지는 저장된 결과를 흉내 내는 화면이 아닙니다. Python 평가 서버가 고정된
그룹 분리 Test 11,904건을 KcELECTRA 체크포인트로 직접 추론하고, 64개 단위 결과를
브라우저에 NDJSON으로 스트리밍합니다. 공개 화면에서는 사용자 ID를 제거하고 채팅
원문, 정답, 제재 확률, 모델 판정, TP·FP·FN과 누적 지표만 표시합니다.

```bash
cd browser_extension/soop-clean-chat
npm run build
cd ../..
.venv/bin/python scripts/serve_clean_chat_test_eval.py --port 8776
```

- 실제 평가 화면: `http://127.0.0.1:8776/eval.html`
- 자동 실행: `http://127.0.0.1:8776/eval.html?autostart=1`

Playwright로 실제 전체 실행을 1080p MP4로 녹화하려면 다음을 실행합니다.

```bash
/Users/anseung-won/.pyenv/versions/3.10.11/bin/python \
  browser_extension/soop-clean-chat/scripts/render-test-eval-video.py
```

결과물은 `reports/portfolio_assets/clean_chat_actual_test_run_20260913.mp4`에 저장됩니다.

## 모델 업데이트

새 모델을 학습한 뒤 아래 한 명령으로 변환 검증과 ZIP 패키징까지 다시 실행합니다.

```bash
./scripts/package_clean_chat_model.sh \
  models/<새-학습결과>/model \
  data/<같은-실험의-보류-테스트셋>/test.jsonl
```

이 명령은 PyTorch 체크포인트를 FP16 ONNX로 내보내고, 보류셋 전체에서 FP32 대비
판정 변화와 정밀도·재현율·F1을 `public/model/model_metadata.json`에 기록한 다음
Web Store용 ZIP을 만듭니다. `0=allow`, `1=block`, 최대 96토큰이라는 학습 출력
규약은 그대로 유지해야 합니다.

배포할 때는 `static/manifest.json`의 버전을 올리고 생성된 ZIP을 Chrome Web
Store에 제출합니다. 사용자는 Chrome 자동 업데이트로 새 모델을 받으므로 별도
추론 서버나 API 비용은 없습니다.
