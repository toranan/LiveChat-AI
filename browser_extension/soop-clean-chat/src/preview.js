const samples = [
  ["페이커의서재", "오늘 밴픽 되게 재밌네 ㅋㅋ"],
  ["파란포로", "와 방금 한타 집중력 미쳤다"],
  ["티모장인", "상대도 진짜 잘 버틴다"],
  ["협곡산책", "이 조합 후반 가면 누가 좋아요?"],
  ["정치도배", "윤어게인 윤어게인"],
  ["미니언막타", "오브젝트 교환 판단 좋았다"],
  ["악성시청자", "저 선수 진짜 개못하네 당장 내려와라"],
  ["주말직관", "채팅 깨끗하니까 경기 보기 편하네"],
  ["레드버프", "다음 용 한타가 제일 중요할 듯"],
  ["도배계정", "무현무현무현"],
  ["별수호자", "양 팀 다 응원합니다 좋은 경기 가자"],
  ["소환사의컵", "와 저걸 살아가네 ㅋㅋㅋㅋ"],
  ["탑신병자", "탑 텔 타이밍 좋았어요"],
  ["와드지우개", "지금 시야 장악 엄청 빡세다"],
  ["결승가자", "마지막까지 집중해서 이기자"],
  ["분탕계정", "슼갈들 또 설치네"],
];

const source = document.querySelector("[data-preview-source]");
let cursor = 0;
let nextId = 1;

function appendRawMessage([authorText, messageText]) {
  const row = document.createElement("li");
  row.dataset.messageId = `preview-${nextId++}`;
  const author = document.createElement("span");
  author.className = "nickname";
  author.textContent = authorText;
  const message = document.createElement("span");
  message.className = "message";
  message.textContent = messageText;
  row.append(author, message);
  source.append(row);
  while (source.childElementCount > 80) source.firstElementChild?.remove();
  source.scrollTop = source.scrollHeight;
}

for (const sample of samples.slice(0, 10)) appendRawMessage(sample);

const contentScript = document.createElement("script");
if (globalThis.chrome?.runtime?.getURL) {
  contentScript.src = chrome.runtime.getURL("content.js");
  document.documentElement.append(contentScript);
} else {
  const allowedSamples = samples.filter((_, index) => ![4, 6, 9, 15].includes(index));
  source.parentElement.dataset.soopCleanChatViewerMounted = "true";
  const fallback = document.createElement("section");
  fallback.dataset.soopCleanChatViewer = "true";
  fallback.dataset.modelState = "ready";
  fallback.innerHTML = `
    <header class="scc-header">
      <div class="scc-brand"><span class="scc-brand-mark">C</span><span><strong>클린채팅</strong><small>GPU 로컬 AI 작동 중</small></span></div>
      <button class="scc-original" type="button">원본</button>
    </header>
    <div class="scc-toolbar"><div class="scc-modes"><button type="button">일반</button><button type="button" data-active="true">클린</button></div><span class="scc-private"><i></i>내 기기에서만 판정</span></div>
    <div class="scc-messages" data-static-messages></div>
    <footer class="scc-footer"><span><strong>128</strong>개 판정</span><span><strong>9</strong>개 숨김</span><span>클린 0.90</span></footer>`;
  source.parentElement.append(fallback);
  const cleanList = fallback.querySelector("[data-static-messages]");
  for (const [authorText, messageText] of allowedSamples.slice(0, 10)) {
    const row = document.createElement("article");
    row.className = "scc-message";
    row.innerHTML = '<div class="scc-message-meta"><strong></strong><time>21:07</time></div><p></p>';
    row.querySelector("strong").textContent = authorText;
    row.querySelector("p").textContent = messageText;
    cleanList.append(row);
  }
}

setInterval(() => {
  appendRawMessage(samples[(cursor + 10) % samples.length]);
  cursor += 1;
  if (cursor % 7 === 0) {
    setTimeout(() => appendRawMessage(samples[(cursor + 11) % samples.length]), 90);
    setTimeout(() => appendRawMessage(samples[(cursor + 12) % samples.length]), 160);
  }
}, 1800);
