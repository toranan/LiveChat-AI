const DEFAULT_SETTINGS = Object.freeze({ enabled: true, mode: "clean", viewer: true });
// The 15:1 model's validation-selected operating point is 0.17. The balanced
// mode keeps a higher-precision alternative for viewers who prefer fewer hides.
const MODE_THRESHOLDS = Object.freeze({ balanced: 0.9, clean: 0.17 });
const PREVIEW_MODE =
  location.protocol === "chrome-extension:" && location.pathname.endsWith("/preview.html");
const CONTAINER_SELECTOR = [
  "#chat_area",
  "#chatting_area",
  "#chatting-list",
  "#chatting_list",
  "#chatList",
  ".chat_area",
  ".chatting-list",
  ".chatting_area",
  ".chatting-area",
  ".chat-list-wrap",
  '[class*="chatting-list"]',
  '[class*="ChattingList"]',
  '[class*="chat-list"]',
  '[class*="ChatList"]',
].join(",");
const ROW_SELECTOR = [
  "li",
  "[data-chat-no]",
  "[data-message-id]",
  '[class*="chat-message"]',
  '[class*="chatting-item"]',
  '[class*="ChatMessage"]',
  '[class*="ChatItem"]',
].join(",");
const MESSAGE_SELECTOR = [
  "[data-message]",
  ".message",
  ".msg",
  ".chat-msg",
  ".chatting-message",
  '[class*="message-text"]',
  '[class*="messageText"]',
  '[class*="MessageText"]',
].join(",");
const AUTHOR_SELECTOR = [
  "[data-nickname]",
  ".nickname",
  ".nick",
  ".user-name",
  '[class*="nickname"]',
  '[class*="Nickname"]',
  '[class*="user-name"]',
  '[class*="UserName"]',
].join(",");
const NON_MESSAGE_SELECTOR = [
  "button",
  "svg",
  "img",
  "video",
  AUTHOR_SELECTOR,
  '[class*="badge"]',
  '[class*="Badge"]',
  '[class*="time"]',
  '[class*="Time"]',
].join(",");
const SOOP_UI_TEXT = new Set([
  "매니저 채팅",
  "강제퇴장 인원",
  "채팅 관리",
  "스트리머 공지",
  "채팅 참여 인원",
  "설정",
  "채팅 영역 숨기기",
  "팬클럽",
  "서포터",
  "매니저",
  "Off",
  "5초",
  "10초",
  "20초",
  "30초",
  "60초",
  "새로고침",
  "닫기",
  "방송 요약 보기",
  "이모티콘 표시 방법",
  "개인 설정",
  "방송 관리",
  "채팅 지우기",
  "채팅 팝업",
  "채팅 규칙 보기",
  "이모티콘 보기",
  "이모티콘 움직이기",
  "OGQ 이모티콘 작게보기",
  "닉네임 변경",
  "구독 닉네임 변경",
  "참여자 출입 표시",
  "귓속말 수신 허용",
  "팬채팅 색상 사용",
  "닉네임 랜덤 색상",
  "채팅 메시지 정렬",
  "중계방 관리",
  "전자비서 리모컨",
  "강제퇴장 메세지 표시",
  "강제퇴장 메시지 표시",
  "이모티콘",
  "구매 이모티콘",
  "방송에 입장하였습니다.",
  "방송에 입장하였습니다",
  "별풍선 선물하기",
  "애드벌룬 후원하기",
  "숲토어",
  "드롭스",
  "젬",
]);

let settings = { ...DEFAULT_SETTINGS };
let modelState = "idle";
let backend = "-";
let runtimeFrame;
let observer;
let activeContainer;
let viewer;
let detectTimer;
let flushTimer;
let toastTimer;
let statusTimer;
let nextItemId = 1;
let nextRequestId = 1;
let lastBatchMs = null;
const queue = [];
const recordsById = new Map();
const requestItems = new Map();
const stats = { checked: 0, blocked: 0, allowed: 0, failed: 0 };
const hiddenMessages = [];

function threshold() {
  return MODE_THRESHOLDS[settings.mode] ?? MODE_THRESHOLDS.clean;
}

function cleanText(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim();
}

function cleanMessageText(value) {
  // SOOP renders the per-message copy control inside the same row. It is UI,
  // not chat content, and appears as a trailing text node in the live DOM.
  return cleanText(value).replace(/\s*원문\s*복사\s*$/u, "").trim();
}

function isSoopUiText(value) {
  const text = cleanMessageText(value);
  return SOOP_UI_TEXT.has(text) || text.startsWith("채팅 번역 i 채팅이 자동 번역됩니다.");
}

function displayBackend(value = backend) {
  if (value === "webgpu" || value === "GPU") return "GPU";
  if (value === "wasm" || value === "CPU") return "CPU";
  return "-";
}

function modeLabel() {
  return settings.mode === "balanced" ? "일반" : "클린";
}

function setToast(text, tone = "loading", autoHide = false) {
  if (!document.documentElement) return;
  let toast = document.getElementById("soop-clean-chat-local-status");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "soop-clean-chat-local-status";
    document.documentElement.append(toast);
  }
  toast.textContent = text;
  toast.dataset.tone = tone;
  toast.dataset.hidden = "false";
  clearTimeout(toastTimer);
  if (autoHide) {
    toastTimer = setTimeout(() => {
      toast.dataset.hidden = "true";
      setTimeout(() => toast.remove(), 220);
    }, 2200);
  }
}

function statusPayload() {
  return {
    active: Boolean(activeContainer),
    enabled: settings.enabled,
    viewer: settings.viewer,
    mode: settings.mode,
    threshold: threshold(),
    modelState,
    backend: displayBackend(),
    checked: stats.checked,
    blocked: stats.blocked,
    allowed: stats.allowed,
    failed: stats.failed,
    lastBatchMs,
    containers: activeContainer?.isConnected ? 1 : 0,
  };
}

function reportStatus(immediate = false) {
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => {
    chrome.runtime
      .sendMessage({ type: "clean-chat-frame-status", status: statusPayload() })
      .catch(() => {});
  }, immediate ? 0 : 250);
}

function updateViewer() {
  if (!viewer?.root.isConnected) return;
  viewer.root.dataset.modelState = modelState;
  viewer.statusText.textContent =
    modelState === "ready"
      ? `${displayBackend()} 로컬 AI 작동 중`
      : modelState === "error"
        ? "모델 실행 오류"
        : "로컬 AI 준비 중";
  viewer.checked.textContent = stats.checked.toLocaleString("ko-KR");
  viewer.blocked.textContent = stats.blocked.toLocaleString("ko-KR");
  viewer.hiddenTabCount.textContent = stats.blocked.toLocaleString("ko-KR");
  viewer.mode.textContent = `${modeLabel()} ${threshold().toFixed(2)}`;
  for (const button of viewer.root.querySelectorAll("[data-clean-chat-mode]")) {
    button.dataset.active = String(button.dataset.cleanChatMode === settings.mode);
  }
  for (const button of viewer.root.querySelectorAll("[data-clean-chat-view]")) {
    const active = button.dataset.cleanChatView === viewer.root.dataset.chatView;
    button.dataset.active = String(active);
    button.setAttribute("aria-selected", String(active));
  }
}

function createViewer(container) {
  if (!settings.viewer || !settings.enabled || !container?.isConnected) return;
  if (viewer?.container === container && viewer.root.isConnected) {
    updateViewer();
    return;
  }
  unmountViewer();

  const root = document.createElement("section");
  root.dataset.soopCleanChatViewer = "true";
  root.dataset.chatView = "live";
  root.setAttribute("aria-label", "AI 클린채팅");
  root.innerHTML = `
    <header class="scc-header">
      <div class="scc-brand">
        <span class="scc-brand-mark" aria-hidden="true">C</span>
        <span><strong>클린채팅</strong><small data-clean-chat-status>로컬 AI 준비 중</small></span>
      </div>
      <button class="scc-original" type="button" data-clean-chat-original title="원본 채팅으로 돌아가기">원본</button>
    </header>
    <div class="scc-toolbar">
      <div class="scc-modes" aria-label="필터 강도">
        <button type="button" data-clean-chat-mode="balanced">일반</button>
        <button type="button" data-clean-chat-mode="clean">클린</button>
      </div>
      <span class="scc-private"><i></i>내 기기에서만 판정</span>
    </div>
    <nav class="scc-view-tabs" aria-label="채팅 보기" role="tablist">
      <button type="button" role="tab" data-clean-chat-view="live">실시간 채팅</button>
      <button type="button" role="tab" data-clean-chat-view="hidden">
        숨김 내역 <strong data-clean-chat-hidden-tab-count>0</strong>
      </button>
    </nav>
    <div class="scc-view-content">
      <div class="scc-messages" data-clean-chat-messages aria-live="polite">
        <div class="scc-empty" data-clean-chat-empty>
          <span class="scc-loader" aria-hidden="true"></span>
          <strong>AI 모델을 준비하고 있어요</strong>
          <small>준비가 끝나면 허용된 채팅만 여기에 표시됩니다.</small>
        </div>
      </div>
      <section class="scc-hidden-panel" data-clean-chat-hidden-panel>
        <header><strong>AI가 숨긴 채팅</strong><small>최근 50개 · 기기 안에서만 표시</small></header>
        <div class="scc-hidden-list" data-clean-chat-hidden-list>
          <div class="scc-hidden-empty" data-clean-chat-hidden-empty>아직 숨긴 채팅이 없습니다.</div>
        </div>
      </section>
    </div>
    <footer class="scc-footer">
      <span><strong data-clean-chat-checked>0</strong>개 판정</span>
      <button class="scc-hidden-toggle" type="button" data-clean-chat-hidden>
        <strong data-clean-chat-blocked>0</strong>개 숨김
      </button>
      <span data-clean-chat-mode-label>클린 0.90</span>
    </footer>`;

  container.dataset.soopCleanChatViewerMounted = "true";
  container.append(root);
  viewer = {
    container,
    root,
    list: root.querySelector("[data-clean-chat-messages]"),
    empty: root.querySelector("[data-clean-chat-empty]"),
    statusText: root.querySelector("[data-clean-chat-status]"),
    checked: root.querySelector("[data-clean-chat-checked]"),
    blocked: root.querySelector("[data-clean-chat-blocked]"),
    hiddenTabCount: root.querySelector("[data-clean-chat-hidden-tab-count]"),
    mode: root.querySelector("[data-clean-chat-mode-label]"),
    hiddenPanel: root.querySelector("[data-clean-chat-hidden-panel]"),
    hiddenList: root.querySelector("[data-clean-chat-hidden-list]"),
    hiddenEmpty: root.querySelector("[data-clean-chat-hidden-empty]"),
  };

  if (hiddenMessages.length > 0) {
    viewer.hiddenEmpty.remove();
    viewer.hiddenEmpty = undefined;
    for (const message of hiddenMessages) {
      viewer.hiddenList.append(createHiddenMessageElement(message));
    }
  }

  root.addEventListener("click", async (event) => {
    const viewButton = event.target.closest("[data-clean-chat-view]");
    if (viewButton) {
      root.dataset.chatView = viewButton.dataset.cleanChatView;
      updateViewer();
      return;
    }
    const modeButton = event.target.closest("[data-clean-chat-mode]");
    if (modeButton) {
      if (PREVIEW_MODE) {
        applySettings({ ...settings, mode: modeButton.dataset.cleanChatMode });
        return;
      }
      await chrome.storage.sync.set({
        cleanChatSettings: { ...settings, mode: modeButton.dataset.cleanChatMode },
      });
      return;
    }
    if (event.target.closest("[data-clean-chat-original]")) {
      if (PREVIEW_MODE) {
        applySettings({ ...settings, viewer: false });
        return;
      }
      await chrome.storage.sync.set({
        cleanChatSettings: { ...settings, viewer: false },
      });
    }
    if (event.target.closest("[data-clean-chat-hidden]")) {
      root.dataset.chatView = "hidden";
      updateViewer();
    }
  });
  updateViewer();
}

function unmountViewer() {
  if (!viewer) return;
  const { container, root } = viewer;
  root.remove();
  if (container?.isConnected) delete container.dataset.soopCleanChatViewerMounted;
  viewer = undefined;
}

function viewerNearBottom() {
  if (!viewer) return true;
  const { list } = viewer;
  return list.scrollHeight - list.scrollTop - list.clientHeight < 90;
}

function appendAllowedMessage(record) {
  if (!settings.viewer || !viewer?.root.isConnected) return;
  const stickToBottom = viewerNearBottom();
  viewer.empty?.remove();
  viewer.empty = undefined;

  const row = document.createElement("article");
  row.className = "scc-message";
  const meta = document.createElement("div");
  meta.className = "scc-message-meta";
  const author = document.createElement("strong");
  author.textContent = record.author || "시청자";
  const time = document.createElement("time");
  time.textContent = record.time;
  const message = document.createElement("p");
  message.textContent = record.text;
  meta.append(author, time);
  row.append(meta, message);
  viewer.list.append(row);

  while (viewer.list.childElementCount > 250) viewer.list.firstElementChild?.remove();
  if (stickToBottom) viewer.list.scrollTop = viewer.list.scrollHeight;
}

function createHiddenMessageElement(message) {
  const item = document.createElement("article");
  item.className = "scc-hidden-message";
  const meta = document.createElement("div");
  const author = document.createElement("strong");
  author.textContent = message.author || "시청자";
  const detail = document.createElement("span");
  const score = document.createElement("small");
  score.textContent = `제재 ${(message.probability * 100).toFixed(0)}%`;
  const time = document.createElement("time");
  time.textContent = message.time || "";
  const text = document.createElement("p");
  text.textContent = message.text;
  detail.append(score, time);
  meta.append(author, detail);
  item.append(meta, text);
  return item;
}

function appendHiddenMessage(record, probability) {
  const message = {
    author: record.author || "시청자",
    text: record.text,
    probability,
    time: record.time,
  };
  hiddenMessages.unshift(message);
  while (hiddenMessages.length > 50) hiddenMessages.pop();
  if (!viewer?.hiddenList) return;
  viewer.hiddenEmpty?.remove();
  viewer.hiddenEmpty = undefined;
  viewer.hiddenList.prepend(createHiddenMessageElement(message));
  while (viewer.hiddenList.childElementCount > 50) viewer.hiddenList.lastElementChild?.remove();
}

function revealElement(element, state = "allowed") {
  if (element?.isConnected) element.dataset.soopCleanChatState = state;
}

function revealPendingAfterFailure(ids) {
  for (const id of ids) {
    const record = recordsById.get(id);
    revealElement(record?.element, "allowed");
    recordsById.delete(id);
  }
}

function handleWorkerMessage(event) {
  const message = event.data;
  if (message?.type === "progress") {
    const progress = Number.isFinite(message.progress) ? ` ${Math.round(message.progress)}%` : "";
    setToast(`클린채팅 AI 준비 중${progress}`, "loading");
    updateViewer();
    return;
  }
  if (message?.type === "fallback") {
    setToast("GPU 대신 CPU 호환 모드로 준비 중", "loading");
    return;
  }
  if (message?.type === "ready") {
    modelState = "ready";
    backend = message.backend;
    setToast(`클린채팅 준비 완료 · ${displayBackend()}`, "ready", true);
    updateViewer();
    scanExistingRows();
    reportStatus(true);
    return;
  }
  if (message?.type === "error") {
    modelState = "error";
    stats.failed += 1;
    setToast("AI 모델 오류 · 원본 채팅으로 돌아갑니다", "error");
    revealPendingAfterFailure([...recordsById.keys()]);
    unmountViewer();
    reportStatus(true);
    return;
  }
  if (message?.type === "request-error") {
    const ids = requestItems.get(message.requestId) ?? [];
    requestItems.delete(message.requestId);
    stats.failed += ids.length;
    revealPendingAfterFailure(ids);
    updateViewer();
    reportStatus();
    return;
  }
  if (message?.type !== "result") return;

  requestItems.delete(message.requestId);
  lastBatchMs = Number.isFinite(message.elapsedMs) ? message.elapsedMs : lastBatchMs;
  for (const result of message.results) {
    const record = recordsById.get(result.id);
    recordsById.delete(result.id);
    if (!record) continue;
    if (record.element?.dataset.soopCleanChatText !== record.text) continue;
    stats.checked += 1;
    if (result.blockProbability >= threshold()) {
      stats.blocked += 1;
      revealElement(record.element, "blocked");
      appendHiddenMessage(record, result.blockProbability);
      if (record.element?.isConnected) {
        record.element.dataset.soopCleanChatScore = result.blockProbability.toFixed(4);
      }
    } else {
      stats.allowed += 1;
      revealElement(record.element, "allowed");
      appendAllowedMessage(record);
    }
  }
  updateViewer();
  reportStatus();
}

function startWorker() {
  if (runtimeFrame || !settings.enabled || !activeContainer) return;
  modelState = "loading";
  setToast("클린채팅 AI 준비 중 · 최초 한 번만 모델을 불러옵니다", "loading");
  updateViewer();
  const frame = document.createElement("iframe");
  frame.hidden = true;
  frame.tabIndex = -1;
  frame.setAttribute("aria-hidden", "true");
  frame.src = chrome.runtime.getURL("runtime.html");
  frame.addEventListener("load", () => {
    frame.contentWindow?.postMessage({ type: "clean-chat-runtime-init" }, "*");
  });
  frame.addEventListener("error", () => {
    modelState = "error";
    setToast("AI 모델 실행 오류 · 원본 채팅으로 돌아갑니다", "error");
    revealPendingAfterFailure([...recordsById.keys()]);
    unmountViewer();
    reportStatus(true);
  });
  runtimeFrame = frame;
  document.documentElement.append(frame);
  reportStatus(true);
}

function extractMessage(row) {
  const explicit = row.matches(MESSAGE_SELECTOR) ? row : row.querySelector(MESSAGE_SELECTOR);
  if (explicit) {
    const value = cleanMessageText(explicit.dataset.message || explicit.textContent);
    if (value) return value;
  }
  const clone = row.cloneNode(true);
  for (const element of clone.querySelectorAll(NON_MESSAGE_SELECTOR)) element.remove();
  return cleanMessageText(clone.textContent);
}

function extractAuthor(row) {
  const explicit = row.matches(AUTHOR_SELECTOR) ? row : row.querySelector(AUTHOR_SELECTOR);
  const datasetName = explicit?.dataset.nickname || row.dataset.nickname;
  const direct = cleanText(datasetName || explicit?.textContent);
  if (direct) return direct.slice(0, 40);

  // Recent SOOP layouts use hashed class names instead of the older nickname
  // selector. Only accept a short text candidate that differs from the message.
  const message = extractMessage(row);
  const candidates = row.querySelectorAll(
    "[data-user-name], [data-user-nickname], [aria-label*='닉네임'], [class*='nick' i], [class*='author' i], [class*='user-name' i], [class*='profile-name' i]",
  );
  for (const candidate of candidates) {
    const value = cleanText(candidate.getAttribute("data-user-name") || candidate.textContent);
    if (value && value !== message && value.length <= 40) return value;
  }
  return "시청자";
}

function currentTime() {
  return new Intl.DateTimeFormat("ko-KR", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date());
}

function looksLikeMessageRow(row) {
  if (!(row instanceof HTMLElement) || row === activeContainer) return false;
  if (row.closest("[data-soop-clean-chat-viewer], form, textarea, [contenteditable='true']")) return false;
  const text = extractMessage(row);
  return Boolean(
    text &&
      !isSoopUiText(text) &&
      text.length <= 500 &&
      (row.dataset.soopCleanChatProcessed !== "true" || row.dataset.soopCleanChatText !== text),
  );
}

function processRow(row) {
  if (!settings.enabled || modelState !== "ready" || !looksLikeMessageRow(row)) return;
  const text = extractMessage(row);
  row.dataset.soopCleanChatProcessed = "true";
  row.dataset.soopCleanChatText = text;
  delete row.dataset.soopCleanChatState;
  delete row.dataset.soopCleanChatScore;
  row.dataset.soopCleanChatState = "pending";
  const id = nextItemId++;
  recordsById.set(id, {
    id,
    element: row,
    text,
    author: extractAuthor(row),
    time: currentTime(),
  });
  queue.push({ id, text });
  scheduleFlush();
}

function rowsInside(root = activeContainer) {
  if (!activeContainer || !root) return [];
  const rows = [];
  if (root instanceof HTMLElement && root.matches(ROW_SELECTOR)) rows.push(root);
  if (root.querySelectorAll) rows.push(...root.querySelectorAll(ROW_SELECTOR));
  return rows.filter(
    (row) =>
      !row.closest("[data-soop-clean-chat-viewer]") &&
      row.closest(CONTAINER_SELECTOR) === activeContainer,
  );
}

function scanExistingRows(root = activeContainer) {
  for (const row of rowsInside(root)) processRow(row);
}

function containerScore(container) {
  if (!(container instanceof HTMLElement) || container.closest("[data-soop-clean-chat-viewer]")) return -1;
  const rect = container.getBoundingClientRect();
  const identity = `${container.id} ${container.className}`.toLowerCase();
  let score = 0;
  if (/chat_area|chatting_area|chatting-list|chatting_list|chatlist/.test(identity)) score += 80;
  else if (/chat/.test(identity)) score += 30;
  score += Math.min(container.querySelectorAll(ROW_SELECTOR).length, 20) * 3;
  if (rect.width >= 180 && rect.height >= 140) score += 30;
  if (rect.width >= 260 && rect.height >= 300) score += 15;
  return score;
}

function findBestContainer() {
  const candidates = [...document.querySelectorAll(CONTAINER_SELECTOR)];
  return candidates.sort((a, b) => containerScore(b) - containerScore(a))[0];
}

function activateContainer(container) {
  if (!container || containerScore(container) < 1) return;
  if (activeContainer !== container) {
    if (activeContainer?.isConnected) delete activeContainer.dataset.soopCleanChatViewerMounted;
    unmountViewer();
    activeContainer = container;
  }
  if (settings.viewer) createViewer(container);
  startWorker();
  if (modelState === "ready") scanExistingRows();
  reportStatus();
}

function detectContainer() {
  clearTimeout(detectTimer);
  detectTimer = setTimeout(() => {
    const best = findBestContainer();
    if (best) activateContainer(best);
  }, 80);
}

function handleAddedNode(node) {
  if (!(node instanceof HTMLElement) || node.closest("[data-soop-clean-chat-viewer]")) return;
  if (activeContainer?.isConnected && activeContainer.contains(node)) scanExistingRows(node);
  if (!activeContainer?.isConnected || node.matches(CONTAINER_SELECTOR) || node.querySelector?.(CONTAINER_SELECTOR)) {
    detectContainer();
  }
}

function scheduleFlush() {
  if (queue.length >= 32) {
    clearTimeout(flushTimer);
    flushQueue();
    return;
  }
  if (!flushTimer) flushTimer = setTimeout(flushQueue, 50);
}

function flushQueue() {
  clearTimeout(flushTimer);
  flushTimer = null;
  if (!runtimeFrame?.contentWindow || modelState !== "ready" || !queue.length) return;
  const items = queue.splice(0, 32);
  const requestId = nextRequestId++;
  requestItems.set(requestId, items.map((item) => item.id));
  runtimeFrame.contentWindow.postMessage(
    { type: "clean-chat-runtime-request", payload: { type: "classify", requestId, items } },
    "*",
  );
  if (queue.length) scheduleFlush();
}

function revealAll() {
  queue.splice(0);
  for (const element of document.querySelectorAll("[data-soop-clean-chat-state]")) {
    element.dataset.soopCleanChatState = "allowed";
  }
  recordsById.clear();
  requestItems.clear();
}

function stopWorker() {
  runtimeFrame?.remove();
  runtimeFrame = undefined;
  modelState = "idle";
  backend = "-";
}

function applySettings(nextSettings) {
  const previous = settings;
  settings = { ...DEFAULT_SETTINGS, ...nextSettings };
  if (!settings.enabled) {
    revealAll();
    unmountViewer();
    stopWorker();
    document.getElementById("soop-clean-chat-local-status")?.remove();
  } else if (activeContainer?.isConnected) {
    if (settings.viewer) createViewer(activeContainer);
    else unmountViewer();
    startWorker();
    if (modelState === "ready") scanExistingRows();
  } else {
    detectContainer();
  }
  if (previous.mode !== settings.mode || previous.viewer !== settings.viewer) updateViewer();
  reportStatus(true);
}

function startObserver() {
  if (observer || !document.documentElement) return;
  observer = new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      if (mutation.type === "characterData") {
        handleAddedNode(mutation.target.parentElement);
        continue;
      }
      handleAddedNode(mutation.target);
      for (const node of mutation.addedNodes) handleAddedNode(node);
    }
  });
  observer.observe(document.documentElement, {
    childList: true,
    characterData: true,
    subtree: true,
  });
}

window.addEventListener("message", (event) => {
  if (event.source !== runtimeFrame?.contentWindow) return;
  if (event.data?.type !== "clean-chat-runtime-response") return;
  handleWorkerMessage({ data: event.data.payload });
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message?.type === "get-clean-chat-status") {
    sendResponse(statusPayload());
    return true;
  }
  if (message?.type === "show-clean-chat-viewer") {
    chrome.storage.sync.set({ cleanChatSettings: { ...settings, enabled: true, viewer: true } });
    sendResponse({ ok: true });
    return true;
  }
  return false;
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "sync" || !changes.cleanChatSettings) return;
  applySettings(changes.cleanChatSettings.newValue ?? DEFAULT_SETTINGS);
});

async function main() {
  if (!document.documentElement) {
    await new Promise((resolve) =>
      document.addEventListener("readystatechange", resolve, { once: true }),
    );
  }
  startObserver();
  const stored = await chrome.storage.sync.get("cleanChatSettings");
  const initialSettings = stored.cleanChatSettings ?? DEFAULT_SETTINGS;
  applySettings(
    PREVIEW_MODE ? { ...initialSettings, enabled: true, viewer: true } : initialSettings,
  );
  detectContainer();
}

void main();
