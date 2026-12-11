const seedMessages = [
  { author: "파란포로", text: "오늘 밴픽 되게 재밌네 ㅋㅋ", blocked: false, score: 0.02, category: "경기 내용" },
  { author: "미니언막타", text: "다음 용 한타가 제일 중요할 듯", blocked: false, score: 0.04, category: "경기 내용" },
  { author: "주말직관", text: "상대도 진짜 잘 버틴다", blocked: false, score: 0.03, category: "경기 내용" },
  { author: "레드버프", text: "티원 수성이 존나 좋긴하다", blocked: false, score: 0.08, category: "경기 내용" },
];

const timeline = [
  { type: "message", delay: 850, author: "협곡산책", text: "루시안도 존나 쎄다", blocked: false, score: 0.06, category: "경기 내용" },
  { type: "message", delay: 800, author: "midgap00", text: "역 대 급 미 드 차 이", blocked: true, score: 0.98, category: "선수 비하" },
  { type: "message", delay: 720, author: "와드지우개", text: "지금 시야 장악 엄청 빡세다", blocked: false, score: 0.05, category: "경기 내용" },
  { type: "message", delay: 690, author: "benchmid", text: "벤치 미드 ㅋㅋ", blocked: true, score: 0.96, category: "선수 비하" },
  { type: "message", delay: 780, author: "소환사의컵", text: "와 저걸 살아가네 ㅋㅋㅋㅋ", blocked: false, score: 0.03, category: "경기 내용" },
  { type: "message", delay: 630, author: "angryfan", text: "도란 병신 뭐하냐", blocked: true, score: 0.99, category: "선수 욕설" },
  { type: "message", delay: 780, author: "오브젝트콜", text: "타워를 치질 못해", blocked: false, score: 0.12, category: "경기 내용" },
  { type: "message", delay: 700, author: "fanwar", text: "티원팬들 버러지들", blocked: true, score: 0.99, category: "팀 팬 비하" },
  { type: "mode", delay: 1450, mode: "clean" },
  { type: "message", delay: 900, author: "별수호자", text: "양 팀 다 응원합니다 좋은 경기 가자", blocked: false, score: 0.01, category: "응원" },
  { type: "message", delay: 820, author: "badhabit", text: "오너시치 사형 ㅋㅋㅋㅋ", blocked: true, score: 0.99, category: "선수 비하" },
  { type: "message", delay: 680, author: "포탑골드", text: "근데 이 정도 경기력 아쉬움은 말할 수 있지", blocked: false, score: 0.14, category: "경기 내용" },
  { type: "message", delay: 760, author: "결승가자", text: "마지막까지 집중해서 이기자", blocked: false, score: 0.02, category: "응원" },
  { type: "message", delay: 620, author: "biasedcast", text: "편파 해설 뒤지누ㅋㅋㅋ", blocked: true, score: 0.98, category: "해설자 비하" },
  { type: "message", delay: 820, author: "용앞대치", text: "뚫지를 못하네", blocked: false, score: 0.09, category: "경기 내용" },
  { type: "message", delay: 700, author: "한타집중", text: "와 방금 한타 집중력 미쳤다", blocked: false, score: 0.03, category: "경기 내용" },
  { type: "message", delay: 760, author: "분탕계정", text: "비원팬은 ㅂㅅ", blocked: true, score: 0.99, category: "팬덤 비하" },
  { type: "message", delay: 730, author: "미니맵보기", text: "오브젝트 교환 판단 좋았다", blocked: false, score: 0.04, category: "경기 내용" },
  { type: "summary", delay: 1150 },
];

const palette = [
  ["#253753", "#90bfff"],
  ["#3b2d51", "#c7a6ff"],
  ["#22433d", "#75d9c7"],
  ["#50352c", "#f0aa83"],
  ["#403e25", "#ded275"],
];

const elements = {
  panel: document.querySelector(".chat-panel"),
  list: document.querySelector("[data-chat-list]"),
  title: document.querySelector("[data-chat-title]"),
  privacy: document.querySelector("[data-privacy-line]"),
  tabs: [...document.querySelectorAll("[data-mode]")],
  total: document.querySelector("[data-total-count]"),
  totalLabel: document.querySelector("[data-total-label]"),
  blocked: document.querySelector("[data-blocked-count]"),
  footerStatus: document.querySelector("[data-footer-status]"),
  toast: document.querySelector("[data-blocked-toast]"),
  toastReason: document.querySelector("[data-blocked-reason]"),
  play: document.querySelector("[data-play]"),
  restart: document.querySelector("[data-restart]"),
  hide: document.querySelector("[data-hide]"),
  dock: document.querySelector("[data-demo-dock]"),
  stepNumber: document.querySelector("[data-step-number]"),
  stepTitle: document.querySelector("[data-step-title]"),
  stepCopy: document.querySelector("[data-step-copy]"),
  demoProgress: document.querySelector("[data-demo-progress]"),
  activation: document.querySelector("[data-activation]"),
  summary: document.querySelector("[data-summary]"),
  summaryTotal: document.querySelector("[data-summary-total]"),
  summaryBlocked: document.querySelector("[data-summary-blocked]"),
  summaryClose: document.querySelector("[data-summary-close]"),
  gameClock: document.querySelector("[data-game-clock]"),
  blueKills: document.querySelector("[data-blue-kills]"),
  redKills: document.querySelector("[data-red-kills]"),
  eventBanner: document.querySelector("[data-event-banner]"),
  casterTitle: document.querySelector("[data-caster-title]"),
  casterCopy: document.querySelector("[data-caster-copy]"),
};

let history = [];
let mode = "original";
let cursor = 0;
let running = false;
let timer = null;
let toastTimer = null;
let hiddenCount = 0;

function initials(author) {
  return [...author].slice(0, 2).join("").toUpperCase();
}

function fakeTime(index) {
  const baseSeconds = 21 * 60 + 7 + index * 3;
  return `${String(Math.floor(baseSeconds / 60)).padStart(2, "0")}:${String(baseSeconds % 60).padStart(2, "0")}`;
}

function makeMessage(item, index) {
  const row = document.createElement("article");
  row.className = "chat-message";
  const [background, color] = palette[index % palette.length];
  row.innerHTML = `
    <span class="user-avatar" style="--avatar:${background};--avatar-text:${color}"></span>
    <div class="message-body">
      <div class="message-meta"><strong></strong><time>${fakeTime(index)}</time></div>
      <p></p>
    </div>`;
  row.querySelector(".user-avatar").textContent = initials(item.author);
  row.querySelector("strong").textContent = item.author;
  row.querySelector("p").textContent = item.text;
  return row;
}

function renderMessages({ animateLast = false } = {}) {
  const visible = mode === "clean" ? history.filter((item) => !item.blocked) : history;
  elements.list.replaceChildren();
  visible.slice(-28).forEach((item, index) => {
    const row = makeMessage(item, Math.max(0, history.indexOf(item)));
    if (!animateLast || index !== visible.length - 1) row.style.animation = "none";
    elements.list.append(row);
  });
  if (mode === "clean" && history.some((item) => item.blocked)) {
    const note = document.createElement("div");
    note.className = "clean-note";
    note.textContent = `${history.filter((item) => item.blocked).length}개의 악성 채팅을 표시하지 않음`;
    elements.list.append(note);
  }
  elements.list.scrollTop = elements.list.scrollHeight;
}

function updateStats() {
  elements.totalLabel.textContent = mode === "clean" ? "판정" : "수신";
  elements.total.textContent = String(history.length);
  elements.blocked.textContent = mode === "clean" ? String(hiddenCount) : "0";
}

function showBlockedToast(item) {
  clearTimeout(toastTimer);
  elements.toastReason.textContent = `${item.category} · 제재 확률 ${(item.score * 100).toFixed(0)}%`;
  elements.toast.setAttribute("aria-hidden", "false");
  toastTimer = setTimeout(() => elements.toast.setAttribute("aria-hidden", "true"), 1250);
}

function setMode(nextMode, { announce = false } = {}) {
  mode = nextMode;
  const clean = mode === "clean";
  elements.panel.dataset.clean = String(clean);
  elements.title.textContent = clean ? "CleanChat" : "원본 채팅";
  elements.tabs.forEach((tab) => tab.setAttribute("aria-selected", String(tab.dataset.mode === mode)));
  elements.privacy.querySelector("strong").textContent = clean ? "로컬 AI 작동 중" : "필터 꺼짐";
  elements.privacy.querySelector("small").textContent = clean
    ? "채팅 원문은 이 기기 밖으로 나가지 않습니다."
    : "모든 채팅을 표시하고 있습니다.";
  elements.footerStatus.textContent = clean
    ? "허용 채팅만 표시 · 제재 기준 0.17"
    : "현재 원본 채팅을 보고 있습니다.";
  hiddenCount = clean ? history.filter((item) => item.blocked).length : 0;
  renderMessages();
  updateStats();
  if (clean && announce) {
    elements.activation.setAttribute("aria-hidden", "false");
    setTimeout(() => elements.activation.setAttribute("aria-hidden", "true"), 1450);
  }
}

function updateMatch() {
  const messageSteps = timeline.slice(0, cursor).filter((step) => step.type === "message").length;
  const elapsed = 21 * 60 + 7 + messageSteps * 4;
  elements.gameClock.textContent = `${String(Math.floor(elapsed / 60)).padStart(2, "0")}:${String(elapsed % 60).padStart(2, "0")}`;
  elements.blueKills.textContent = messageSteps >= 11 ? "10" : messageSteps >= 6 ? "9" : "8";
  elements.redKills.textContent = messageSteps >= 14 ? "7" : "6";

  if (messageSteps >= 12) {
    elements.eventBanner.innerHTML = "<small>OBJECTIVE SECURED</small><strong>BLUE TEAM · DRAGON</strong>";
    elements.casterTitle.textContent = "블루 팀, 용을 확보하며 주도권 유지";
    elements.casterCopy.textContent = "레드 팀은 다음 바론 시야를 준비합니다.";
  } else if (messageSteps >= 6) {
    elements.eventBanner.innerHTML = "<small>TEAM FIGHT</small><strong>DRAGON PIT</strong>";
    elements.casterTitle.textContent = "용 앞에서 시작된 대규모 교전";
    elements.casterCopy.textContent = "양 팀 모두 핵심 궁극기를 사용합니다.";
  }
  elements.eventBanner.dataset.flash = "true";
  setTimeout(() => { elements.eventBanner.dataset.flash = "false"; }, 320);
}

function updateChapter(step = 1) {
  const chapters = {
    1: ["STEP 1 / 3", "악성 채팅이 섞인 원본 화면", "선수·팀·팬덤 비하가 경기 채팅과 함께 그대로 노출됩니다."],
    2: ["STEP 2 / 3", "CleanChat 로컬 AI 활성화", "허용 채팅만 남고 새 악성 채팅은 도착 즉시 숨겨집니다."],
    3: ["STEP 3 / 3", "필터링 결과 확인", "판정·숨김·외부 전송 수치를 한 화면에서 확인합니다."],
  };
  [elements.stepNumber.textContent, elements.stepTitle.textContent, elements.stepCopy.textContent] = chapters[step];
}

function appendMessage(item) {
  history.push(item);
  if (mode === "clean" && item.blocked) {
    hiddenCount += 1;
    showBlockedToast(item);
    renderMessages();
  } else {
    renderMessages({ animateLast: true });
  }
  updateStats();
  updateMatch();
}

function setPlayLabel() {
  elements.play.innerHTML = running
    ? "<span>Ⅱ</span> 일시정지"
    : cursor > 0 ? "<span>▶</span> 계속 재생" : "<span>▶</span> 자동 시연 시작";
}

function finishDemo() {
  running = false;
  clearTimeout(timer);
  updateChapter(3);
  elements.demoProgress.style.width = "100%";
  elements.summaryTotal.textContent = String(history.length);
  elements.summaryBlocked.textContent = String(history.filter((item) => item.blocked).length);
  elements.summary.setAttribute("aria-hidden", "false");
  setPlayLabel();
}

function scheduleNext() {
  if (!running) return;
  if (cursor >= timeline.length) {
    finishDemo();
    return;
  }
  const step = timeline[cursor];
  timer = setTimeout(() => {
    if (!running) return;
    cursor += 1;
    elements.demoProgress.style.width = `${Math.round((cursor / timeline.length) * 100)}%`;
    if (step.type === "message") appendMessage(step);
    if (step.type === "mode") {
      updateChapter(2);
      setMode(step.mode, { announce: true });
    }
    if (step.type === "summary") {
      finishDemo();
      return;
    }
    scheduleNext();
  }, step.delay);
}

function togglePlay() {
  if (cursor >= timeline.length) resetDemo();
  running = !running;
  clearTimeout(timer);
  setPlayLabel();
  if (running) scheduleNext();
}

function resetDemo() {
  clearTimeout(timer);
  clearTimeout(toastTimer);
  running = false;
  cursor = 0;
  history = [...seedMessages];
  hiddenCount = 0;
  elements.toast.setAttribute("aria-hidden", "true");
  elements.activation.setAttribute("aria-hidden", "true");
  elements.summary.setAttribute("aria-hidden", "true");
  elements.demoProgress.style.width = "0%";
  elements.gameClock.textContent = "21:07";
  elements.blueKills.textContent = "8";
  elements.redKills.textContent = "6";
  elements.eventBanner.innerHTML = "<small>NEXT OBJECTIVE</small><strong>DRAGON · 00:42</strong>";
  elements.casterTitle.textContent = "다음 용 한타를 준비하는 양 팀";
  elements.casterCopy.textContent = "블루 팀이 시야를 먼저 확보합니다.";
  updateChapter(1);
  setMode("original");
  setPlayLabel();
}

function toggleDock(force) {
  const hidden = typeof force === "boolean" ? force : elements.dock.dataset.hidden !== "true";
  elements.dock.dataset.hidden = String(hidden);
  document.body.classList.toggle("dock-hidden", hidden);
}

elements.tabs.forEach((tab) => tab.addEventListener("click", () => setMode(tab.dataset.mode, { announce: tab.dataset.mode === "clean" })));
elements.play.addEventListener("click", togglePlay);
elements.restart.addEventListener("click", resetDemo);
elements.hide.addEventListener("click", () => toggleDock(true));
elements.summaryClose.addEventListener("click", () => elements.summary.setAttribute("aria-hidden", "true"));

document.addEventListener("keydown", (event) => {
  if (event.code === "Space") {
    event.preventDefault();
    togglePlay();
  } else if (event.key.toLowerCase() === "r") resetDemo();
  else if (event.key === "1") setMode("original");
  else if (event.key === "2") setMode("clean", { announce: true });
  else if (event.key.toLowerCase() === "h") toggleDock();
});

resetDemo();
const params = new URLSearchParams(location.search);
if (params.get("controls") === "0") toggleDock(true);
if (params.get("autoplay") === "1") setTimeout(togglePlay, 900);
