> **실제 한국어 방송 채팅 19만 건을 데이터로 만들고, KcELECTRA를 학습해 브라우저 안에서 실시간 추론하기까지**  
> 데이터 수집·라벨 정책·모델 비교·파인튜닝·평가·ONNX 최적화·온디바이스 배포를 하나의 AI 시스템으로 연결했습니다.

<callout icon="🧠" color="blue_bg">
	**AI Engineer · 1인 프로젝트 · 2026.05 – 현재**
	문제 정의부터 SOOP 실시간 데이터 파이프라인, 데이터셋 설계, KcELECTRA 파인튜닝, 성능·지연 평가, FP16 ONNX 변환, Chrome 확장프로그램 배포 구조까지 전 과정을 직접 설계하고 구현했습니다.
</callout>

<columns>
	<column ratio="25">
		### 194,669
		실제 방송 채팅
	</column>
	<column ratio="25">
		### 61,447
		정책 확정 라벨
	</column>
	<column ratio="25">
		### 0.8147
		Validation Macro-F1
	</column>
	<column ratio="25">
		### 356ms
		실시간 p95 지연
	</column>
</columns>

*데이터 수치는 2026.09.05 KST 스냅샷, 지연은 실제 방송 3분 벤치마크 기준입니다.*

<embed src="file-upload://3d268cfd-6d87-819e-a6c0-00b2111984f7"></embed>

*연구 결과를 노트북에 남기지 않고, SOOP 원본 화면의 채팅만 로컬 AI로 정리하는 제품까지 구현했습니다.*

## 프로젝트를 한눈에

<table fit-page-width="true" header-row="true" header-column="true">
	<tr>
		<td>항목</td>
		<td>내용</td>
	</tr>
	<tr>
		<td>AI 문제</td>
		<td>한국어 인터넷 채팅의 비하·조롱·정치 분탕을 일반 경기 반응과 구분하는 불균형 이진 분류</td>
	</tr>
	<tr>
		<td>데이터</td>
		<td>실제 LCK 방송 채팅 수집, 3단계 라벨 정책, 중복 그룹 분리, 관리자 강퇴·채금 신호 연결</td>
	</tr>
	<tr>
		<td>모델</td>
		<td>KcELECTRA · 현재 채팅 1문장 · 최대 96토큰 · 4에포크 전체 파인튜닝</td>
	</tr>
	<tr>
		<td>평가</td>
		<td>Macro-F1, 제재 Precision·Recall·F1, FPR, 혼동행렬, ONNX 동등성, 실시간 지연</td>
	</tr>
	<tr>
		<td>서빙</td>
		<td>FP16 ONNX · ONNX Runtime Web · WebGPU 우선 · WASM CPU fallback · 서버리스 Chrome 확장</td>
	</tr>
	<tr>
		<td>기술</td>
		<td>Python, PyTorch, Transformers, KcELECTRA, ONNX, FastAPI, SQLite, WebSocket, JavaScript, Chrome Extension MV3</td>
	</tr>
</table>

## 문제 정의 — ‘욕설 탐지’보다 어려운 허용선 학습

LCK 방송 채팅에서는 같은 “못한다”도 경기 평가로 허용될 수 있고, 욕설이 없어도 반복되는 별명과 비꼼은 특정 선수나 팬덤을 공격할 수 있습니다. 정규표현식만으로는 변형 표현을 놓치고, 범용 감성분석은 게임 비판과 인신공격의 경계를 설명하지 못했습니다.

그래서 문제를 **단순 부정 감정 탐지가 아니라 방송 운영 정책을 학습하는 문장 분류**로 정의했습니다.

- **허용** — 경기 반응, 실수 지적, 아쉬움, 밈과 웃음
- **주의** — 대상과 의도가 불분명하거나 문맥에 따라 달라지는 표현
- **제재** — 선수·스트리머 비하, 팬덤 멸칭, 성희롱·혐오, 패드립, 게임과 무관한 정치 분탕

주의 데이터는 억지로 정답화하지 않고 보존했습니다. 확실한 허용과 제재만 이진 분류 모델에 넣어 라벨 노이즈를 줄였습니다.

## AI 엔지니어링 파이프라인

```mermaid
flowchart LR
	A["SOOP Live<br>WebSocket"] --> B["Binary Parser<br>Login · Join · Chat"]
	B --> C["Raw Chat DB<br>194K rows"]
	B --> D["Kick · Mute<br>Strong Signal"]
	C --> E["Labeling UI<br>Allow · Caution · Block"]
	D --> E
	E --> F["Normalize & Group Split<br>No Duplicate Leakage"]
	F --> G["Baseline & Model Compare<br>TF-IDF · A.X · KcELECTRA"]
	G --> H["Fine-tune & Evaluate<br>4 Epochs"]
	H --> I["FP16 ONNX<br>Equivalence Gate"]
	I --> J["Browser Inference<br>WebGPU · WASM"]
```

모델 학습만 분리해서 보지 않고 **수집 → 정답 생성 → 실험 → 평가 → 변환 검증 → 실제 추론**이 반복 가능한 구조를 만들었습니다.

---

## 1. 실제 방송에서 학습 데이터를 만들었습니다

### 문서 없는 SOOP 실시간 프로토콜 분석

처음에는 WebSocket이 HTTP 101로 연결됐지만 채팅 프레임이 오지 않고 연결이 종료됐습니다. 브라우저 헤더를 재현해도 해결되지 않아, 네트워크가 아니라 애플리케이션 계층의 입장 절차가 빠졌다고 가설을 바꿨습니다.

공식 플레이어의 Network 패널과 바이너리 프레임을 비교해 다음 과정을 재현했습니다.

1. `ESC + TAB`으로 시작하는 SOOP 고유 프레임 구조 확인
2. 서비스 코드 `0001` 로그인 패킷 전송
3. 서비스 코드 `0002` 방송방 입장 패킷 전송
4. Form Feed 구분자로 나뉜 채팅 필드 디코딩
5. 60초 ping, 방송 정보 재조회와 재연결 구현

그 결과 방송 URL만으로 현재 방송 번호, 채팅 서버와 방 번호를 해석하고 실시간 채팅을 DB에 누적할 수 있게 됐습니다.

<callout icon="🔎" color="gray_bg">
	문서화되지 않은 외부 시스템을 만났을 때 라이브러리를 바꾸는 데 그치지 않고, **가설 → 실제 패킷 관찰 → 최소 재현 → 프로덕션 파서** 순서로 원인을 좁혔습니다.
</callout>

[SOOP 프로토콜 트러블슈팅 원본](https://app.notion.com/p/38a68cfd6d87804197d7e8f7101021b5)

### 관리자 행동을 강한 라벨 신호로 연결

사용자 목록에서 사라지는 이벤트를 전부 강퇴로 처리하면 정상 퇴장이 제재 데이터에 섞입니다. 공식 플레이어 동작과 실시간 패킷을 다시 대조해 `quitFlag=1`은 일반 퇴장, `2–5`는 강제 퇴장으로 분리했습니다. 강제 조치 대상의 최근 메시지 버퍼에서 마지막 유효 채팅을 찾아 제재 샘플로 연결했습니다.

- 실제 강퇴 이벤트 **70건**
- 실제 채금 이벤트 **6건**
- 강퇴와 직전 채팅이 연결된 학습 샘플 **68건**
- 채금과 직전 채팅이 연결된 학습 샘플 **5건**

단어 사전만으로 정답을 늘리는 대신, 실제 운영자의 행동을 활용해 계속 축적되는 데이터 플라이휠을 만들었습니다.

### 데이터 스냅샷

<table fit-page-width="true" header-row="true">
	<tr>
		<td>데이터</td>
		<td>규모</td>
		<td>설계 의미</td>
	</tr>
	<tr>
		<td>실제 수집 채팅</td>
		<td>194,669</td>
		<td>합성 문장이 아닌 실제 방송 언어</td>
	</tr>
	<tr>
		<td>고유 문구</td>
		<td>126,428</td>
		<td>반복 채팅과 표현 다양성을 구분</td>
	</tr>
	<tr>
		<td>정책 확정 라벨</td>
		<td>61,447</td>
		<td>사람 검수와 보수적인 1차 검수 결과</td>
	</tr>
	<tr>
		<td>확정 허용</td>
		<td>58,701</td>
		<td>라이브 방송의 자연스러운 반응 보존</td>
	</tr>
	<tr>
		<td>확정 제재</td>
		<td>2,746</td>
		<td>비하·혐오·정치 분탕 등 정책 반영</td>
	</tr>
</table>

## 2. 데이터 누출과 클래스 불균형을 따로 다뤘습니다

실시간 채팅은 동일 문구와 변형 표현이 반복됩니다. 행 단위 무작위 분할만 하면 같은 문장이 학습과 테스트에 동시에 들어가 성능이 부풀 수 있습니다. 문장을 정규화한 뒤 동일·유사 문구 그룹을 한 분할에만 배치해 직접적인 중복 누출을 막았습니다.

현재 4에포크 모델 스냅샷은 총 **41,741건**으로 구성했습니다.

<table fit-page-width="true" header-row="true">
	<tr>
		<td>분할</td>
		<td>허용</td>
		<td>주의</td>
		<td>제재</td>
		<td>전체</td>
	</tr>
	<tr>
		<td>Train</td>
		<td>27,802</td>
		<td>122</td>
		<td>1,335</td>
		<td>29,259</td>
	</tr>
	<tr>
		<td>Validation</td>
		<td>5,920</td>
		<td>24</td>
		<td>285</td>
		<td>6,229</td>
	</tr>
	<tr>
		<td>Test</td>
		<td>5,944</td>
		<td>24</td>
		<td>285</td>
		<td>6,253</td>
	</tr>
</table>

주의 라벨은 이진 학습에서 제외했습니다. 실제 분포는 허용이 압도적이지만 학습 배치에서는 Weighted Random Sampling으로 허용·제재를 평균 1:1로 노출해 소수 클래스가 무시되지 않게 했습니다. 검증과 테스트는 원래의 불균형 분포에서 진행했습니다.

## 3. 모델 이름보다 동일 조건의 실험 결과로 선택했습니다

같은 데이터셋, 2에포크, 1:1 샘플링 조건으로 A.X Encoder base와 KcELECTRA base를 비교했습니다.

<table fit-page-width="true" header-row="true">
	<tr>
		<td>모델</td>
		<td>Macro-F1</td>
		<td>제재 Precision</td>
		<td>제재 Recall</td>
		<td>제재 F1</td>
	</tr>
	<tr>
		<td>A.X Encoder base</td>
		<td>0.7136</td>
		<td>46.91%</td>
		<td>42.22%</td>
		<td>44.44%</td>
	</tr>
	<tr>
		<td>**KcELECTRA base**</td>
		<td>**0.7860**</td>
		<td>**61.73%**</td>
		<td>**55.56%**</td>
		<td>**58.48%**</td>
	</tr>
</table>

KcELECTRA는 동일 조건에서 제재 F1이 상대적으로 **31.58% 높았습니다**. 최신 모델이라는 이유보다 실제 한국어 인터넷 채팅에서의 재현 가능한 결과를 기준으로 선택했습니다.

### 배포 입력과 학습 입력을 일치시켰습니다

초기 모델은 같은 사용자와 주변 채팅 문맥을 함께 사용했습니다. 하지만 브라우저 DOM에는 서로 다른 사용자의 채팅이 한 줄씩 나타납니다. 학습과 서빙 입력의 차이를 없애기 위해 데이터셋부터 **현재 채팅 한 문장만 입력하는 방식**으로 다시 만들었습니다.

- 기반 모델: `beomi/KcELECTRA-base-v2022`
- 최대 길이: 96토큰
- 에포크: 4
- 배치 크기: 16
- Optimizer: AdamW
- 본체 학습률: `2e-5`
- 분류 헤드 학습률: `1e-4`
- 검증 Macro-F1이 가장 높은 체크포인트 선택

<table fit-page-width="true" header-row="true">
	<tr>
		<td>Epoch</td>
		<td>Train Loss</td>
		<td>Validation Macro-F1</td>
	</tr>
	<tr><td>1</td><td>0.3657</td><td>0.7810</td></tr>
	<tr><td>2</td><td>0.1794</td><td>0.7910</td></tr>
	<tr><td>3</td><td>0.1437</td><td>0.8095</td></tr>
	<tr><td>4</td><td>0.1342</td><td>**0.8147**</td></tr>
</table>

## 4. 불균형 문제에 맞는 지표로 평가했습니다

정상 채팅이 많은 데이터에서 Accuracy는 모델이 모두 정상이라고 답해도 높게 나올 수 있습니다. 그래서 Macro-F1과 제재 클래스의 Precision·Recall·F1, 정상 채팅 오차율을 함께 사용했습니다.

<table fit-page-width="true" header-row="true">
	<tr>
		<td>평가</td>
		<td>결과</td>
	</tr>
	<tr><td>그룹 분리 Test Macro-F1 · threshold 0.95</td><td>0.7918</td></tr>
	<tr><td>제재 Precision · 브라우저 기본 0.90</td><td>60.64%</td></tr>
	<tr><td>제재 Recall · 브라우저 기본 0.90</td><td>60.00%</td></tr>
	<tr><td>제재 F1 · 브라우저 기본 0.90</td><td>60.32%</td></tr>
	<tr><td>정상 채팅 오차율 · 브라우저 기본 0.90</td><td>1.87%</td></tr>
</table>

### 정책이 반영된 실제 문장 판정

<table fit-page-width="true" header-row="true">
	<tr>
		<td>채팅</td>
		<td>제재 확률</td>
		<td>판정</td>
	</tr>
	<tr><td>오늘 경기 재밌다</td><td>0.0191</td><td>표시</td></tr>
	<tr><td>그 플레이는 좀 아쉽네</td><td>0.0193</td><td>표시</td></tr>
	<tr><td>진짜 못한다</td><td>0.2389</td><td>표시</td></tr>
	<tr><td>벤치나 가라</td><td>0.9766</td><td>숨김</td></tr>
	<tr><td>윤어게인</td><td>0.9784</td><td>숨김</td></tr>
</table>

부정적인 문장을 전부 막지 않고, 일반 경기 비판과 특정 대상을 몰아내는 표현, 게임과 무관한 정치 분탕을 구분하는 방향을 확인했습니다.

---

## 5. PyTorch 모델을 브라우저 추론으로 옮겼습니다

PyTorch 체크포인트를 FP16 ONNX로 변환하고, 정확도와 배포 모델의 동등성을 별도로 검증했습니다.

- 보류 테스트셋: **6,229건**
- FP32 대비 평균 확률 차이: **0.0000319**
- 최대 확률 차이: **0.01194**
- 임계값 0.90 판정 변경: **0건**
- ONNX 모델 크기: **244.04 MiB**
- CPU batch 64 처리량: **147.59 messages/s**

INT8 양자화는 모델 크기는 줄였지만 제재 Recall이 크게 감소해 채택하지 않았습니다. 파일 크기만 줄이는 대신 **같은 입력에서 같은 결정을 유지하는가**를 배포 기준으로 뒀습니다.

### 실제 방송 실시간 벤치마크

실제 방송에서 새로 들어오는 채팅을 3분 동안 추적해 수집부터 판정 완료까지 측정했습니다.

<table fit-page-width="true" header-row="true">
	<tr><td>항목</td><td>측정값</td></tr>
	<tr><td>처리 채팅</td><td>273건</td></tr>
	<tr><td>평균 유입</td><td>1.516 messages/s</td></tr>
	<tr><td>관측 피크</td><td>9 messages/s</td></tr>
	<tr><td>모델 활성 처리량</td><td>20.513 messages/s</td></tr>
	<tr><td>End-to-end p50</td><td>113.3ms</td></tr>
	<tr><td>End-to-end p95</td><td>355.8ms</td></tr>
	<tr><td>End-to-end p99</td><td>601.6ms</td></tr>
</table>

평균 유입 대비 13.5배, 관측 피크 대비 2.28배의 처리 여유를 확인했습니다. 모델은 한 번 로드한 뒤 마이크로배치로 재사용해 실시간 UX를 유지했습니다.

## 6. 오판 비용을 반영한 온디바이스 제품 설계

자동 강퇴는 오판 한 번이 다른 사용자의 발언권에 영향을 줍니다. 반면 시청자 화면에서의 숨김은 되돌릴 수 있습니다. 이 차이를 바탕으로 제품 경계를 정했습니다.

- **로컬 판정** — 채팅 원문을 외부 추론 서버에 보내지 않음
- **사용자 선택** — 일반 0.95, 클린 0.90 두 단계 임계값
- **가역적 결과** — 플랫폼 제재가 아니라 개인 화면에서만 숨김
- **Fail-open** — 모델 실행이 실패하면 원본 채팅을 표시
- **비용 예측 가능성** — 채팅당 외부 LLM API 비용 0원

<columns>
	<column ratio="38">
		<embed src="file-upload://3d268cfd-6d87-814b-8fc0-00b225c5fa38"></embed>
	</column>
	<column ratio="62">
		### 모델을 사용자가 통제하는 UI
		- 확장프로그램 활성화 여부 선택
		- 일반·클린 필터 강도 제공
		- 판정 수와 숨김 수 즉시 확인
		- 별도 클린채팅 화면 전환
		- ‘내 기기에서만 판정’과 ‘서버 연결 없음’ 명시
	</column>
</columns>

## 7. 모델 업데이트를 반복 가능한 배포 과정으로 만들었습니다

새 모델 학습 후 한 명령으로 다음 단계를 실행합니다.

1. PyTorch 체크포인트를 FP16 ONNX로 변환
2. 보류셋 전체에서 FP32·ONNX 확률과 판정 비교
3. 필수 모델·토크나이저·WASM 파일 검사
4. Chrome Web Store 제출용 ZIP 생성
5. 확장프로그램 버전 업데이트 후 사용자 자동 배포

데이터가 늘어날 때마다 수동으로 파일을 복사하는 대신, 모델 변환과 회귀 검증을 배포 게이트로 묶었습니다.

---

## 이 프로젝트로 증명한 AI 엔지니어 역량

<table fit-page-width="true" header-row="true">
	<tr><td>역량</td><td>실제 행동</td></tr>
	<tr><td>Data Engineering</td><td>문서 없는 실시간 프로토콜을 분석해 19만 건 규모의 수집·저장 파이프라인 구축</td></tr>
	<tr><td>Dataset Design</td><td>3단계 정책, 관리자 행동 신호, 중복 그룹 분리, 클래스 불균형 샘플링 설계</td></tr>
	<tr><td>Modeling</td><td>TF-IDF 베이스라인과 A.X·KcELECTRA를 비교하고 4에포크 전체 파인튜닝</td></tr>
	<tr><td>Evaluation</td><td>Macro-F1, 소수 클래스 P·R·F1, FPR, 혼동행렬과 시간·그룹 누출을 구분</td></tr>
	<tr><td>Model Optimization</td><td>FP16 ONNX 변환 후 6,229건 동등성 평가, 성능 저하 INT8 모델은 보류</td></tr>
	<tr><td>AI Serving</td><td>WebGPU·WASM fallback, fail-open, 임계값 제어를 포함한 브라우저 추론 구현</td></tr>
	<tr><td>MLOps Mindset</td><td>학습 체크포인트부터 변환·회귀 검증·확장프로그램 ZIP까지 패키징 자동화</td></tr>
</table>

## 다음 실험

- **시간 순서 홀드아웃** — 학습 이후 방송일을 고정해 새로운 밈과 표현에 대한 일반화 측정
- **Active Learning** — 고확률 오탐과 임계값 근처 문장을 우선 검수해 라벨 효율 개선
- **교차 채널 평가** — 다른 게임·스트리머 채팅에서 도메인 이동을 수치화
- **경량화 재도전** — Distillation과 quantization-aware training을 적용하되 Recall 보존을 출시 조건으로 설정
- **사용자 피드백** — 숨김 복원율과 오탐 신고율을 학습 데이터와 연결

<callout icon="🧭" color="green_bg">
	**이 프로젝트에서 세운 기준**
	AI 엔지니어의 역할은 가장 큰 모델을 붙이는 일이 아니라, 오판의 비용을 정의하고 데이터·평가·서빙이 같은 목표를 보도록 만드는 일이라고 배웠습니다.
</callout>

## 검증 자료

<file src="file-upload://3d268cfd-6d87-8196-9fe8-00b25ecd0f65"></file>

## Sources

- <mention-page url="https://app.notion.com/p/38a68cfd6d878065aefce0464ca59b93"/>
- <mention-page url="https://app.notion.com/p/38a68cfd6d87804197d7e8f7101021b5"/>
- [KcELECTRA-base-v2022](https://huggingface.co/beomi/KcELECTRA-base-v2022)
- [Unsplash cover photo by Harshit Katiyar](https://unsplash.com/photos/computer-monitor-displaying-code-in-a-dark-room-gEtJoCN1qpM)
