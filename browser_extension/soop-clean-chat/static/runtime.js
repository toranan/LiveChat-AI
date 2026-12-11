let worker;

function send(payload) {
  window.parent.postMessage({ type: "clean-chat-runtime-response", payload }, "*");
}

function start() {
  if (worker) return;
  worker = new Worker(chrome.runtime.getURL("inference-worker.js"), { type: "module" });
  worker.addEventListener("message", (event) => send(event.data));
  worker.addEventListener("error", (event) => {
    send({ type: "error", error: event.message || "runtime worker failed" });
  });
  worker.postMessage({ type: "initialize" });
}

window.addEventListener("message", (event) => {
  const message = event.data;
  if (message?.type === "clean-chat-runtime-init") {
    start();
    return;
  }
  if (message?.type === "clean-chat-runtime-request") {
    start();
    worker.postMessage(message.payload);
  }
});
