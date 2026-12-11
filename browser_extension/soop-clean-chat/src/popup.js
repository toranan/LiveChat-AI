const DEFAULT_SETTINGS = Object.freeze({ enabled: true, mode: "clean", viewer: true });

const enabledInput = document.getElementById("enabled");
const viewerInput = document.getElementById("viewer");
const statusDot = document.getElementById("status-dot");
const statusTitle = document.getElementById("status-title");
const statusDetail = document.getElementById("status-detail");
const checkedCount = document.getElementById("checked-count");
const blockedCount = document.getElementById("blocked-count");
const backendName = document.getElementById("backend-name");
const previewButton = document.getElementById("preview");

function setStatus(tone, title, detail) {
  statusDot.className = `status-dot ${tone}`;
  statusTitle.textContent = title;
  statusDetail.textContent = detail;
}

async function saveSettings() {
  const mode = document.querySelector('input[name="mode"]:checked')?.value ?? "clean";
  await chrome.storage.sync.set({
    cleanChatSettings: {
      enabled: enabledInput.checked,
      viewer: viewerInput.checked,
      mode,
    },
  });
  await refreshStatus();
}

async function activeTabStatus() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !/^https:\/\/play\.sooplive\.(co\.kr|com)\//.test(tab.url ?? "")) {
    return null;
  }
  try {
    const aggregated = await chrome.runtime.sendMessage({
      type: "get-tab-clean-chat-status",
      tabId: tab.id,
    });
    if (aggregated) return aggregated;
    return await chrome.tabs.sendMessage(tab.id, { type: "get-clean-chat-status" });
  } catch {
    return null;
  }
}

async function refreshStatus() {
  const status = await activeTabStatus();
  if (!status) {
    setStatus("", "SOOP 방송을 열어주세요", "방송 페이지에서 확장 상태를 확인할 수 있습니다.");
    return;
  }

  if (!status.active) {
    setStatus("loading", "채팅 화면을 찾는 중", "방송 채팅이 열리면 로컬 AI를 준비합니다.");
    return;
  }

  checkedCount.textContent = String(status.checked ?? 0);
  blockedCount.textContent = String(status.blocked ?? 0);
  backendName.textContent = status.backend ?? "-";
  if (!status.enabled) {
    setStatus("", "필터가 꺼져 있습니다", "스위치를 켜면 로컬 AI 모델을 준비합니다.");
  } else if (status.modelState === "ready") {
    const timing = Number.isFinite(status.lastBatchMs)
      ? ` · 최근 묶음 ${Math.round(status.lastBatchMs)}ms`
      : "";
    const view = status.viewer ? "전용 클린뷰" : "원본 채팅 필터";
    setStatus("ready", "클린채팅 작동 중", `${view} · ${status.backend} 로컬 판정${timing}`);
  } else if (status.modelState === "error") {
    setStatus("error", "모델 실행 오류", "안전을 위해 원본 채팅을 그대로 표시합니다.");
  } else {
    setStatus("loading", "AI 모델 준비 중", "최초 로딩은 기기에 따라 시간이 걸릴 수 있습니다.");
  }
}

async function main() {
  const stored = await chrome.storage.sync.get("cleanChatSettings");
  const settings = { ...DEFAULT_SETTINGS, ...(stored.cleanChatSettings ?? {}) };
  enabledInput.checked = settings.enabled;
  viewerInput.checked = settings.viewer;
  const modeInput = document.querySelector(`input[name="mode"][value="${settings.mode}"]`);
  if (modeInput) modeInput.checked = true;

  enabledInput.addEventListener("change", saveSettings);
  viewerInput.addEventListener("change", saveSettings);
  for (const input of document.querySelectorAll('input[name="mode"]')) {
    input.addEventListener("change", saveSettings);
  }
  previewButton.addEventListener("click", () => {
    chrome.tabs.create({ url: chrome.runtime.getURL("preview.html") });
  });
  await refreshStatus();
  setInterval(refreshStatus, 800);
}

void main();
