const framesByTab = new Map();

function recordFrameStatus(tabId, frameId, status) {
  let frames = framesByTab.get(tabId);
  if (!frames) {
    frames = new Map();
    framesByTab.set(tabId, frames);
  }
  frames.set(frameId, { ...status, updatedAt: Date.now() });
}

function aggregateTabStatus(tabId) {
  const frames = [...(framesByTab.get(tabId)?.values() ?? [])];
  if (!frames.length) return null;
  const active = frames.filter((frame) => frame.active || frame.containers > 0);
  const relevant = active.length ? active : frames;
  const rank = (value) => ({ ready: 3, loading: 2, error: 1, idle: 0 })[value] ?? 0;
  const preferred = [...relevant].sort(
    (a, b) => rank(b.modelState) - rank(a.modelState) || (b.checked ?? 0) - (a.checked ?? 0),
  )[0];
  return {
    ...preferred,
    active: active.length > 0,
    checked: active.reduce((sum, frame) => sum + (frame.checked ?? 0), 0),
    blocked: active.reduce((sum, frame) => sum + (frame.blocked ?? 0), 0),
    allowed: active.reduce((sum, frame) => sum + (frame.allowed ?? 0), 0),
    failed: active.reduce((sum, frame) => sum + (frame.failed ?? 0), 0),
    containers: active.reduce((sum, frame) => sum + (frame.containers ?? 0), 0),
  };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "clean-chat-frame-status" && sender.tab?.id != null) {
    recordFrameStatus(sender.tab.id, sender.frameId ?? 0, message.status ?? {});
    sendResponse({ ok: true });
    return false;
  }
  if (message?.type === "get-tab-clean-chat-status") {
    sendResponse(aggregateTabStatus(message.tabId));
    return false;
  }
  return false;
});

chrome.tabs.onRemoved.addListener((tabId) => framesByTab.delete(tabId));
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") framesByTab.delete(tabId);
});
