// 쇼츠 스튜디오 front-end: job polling, pipeline buttons, subtitle editor.

const $ = (sel) => document.querySelector(sel);

function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.remove("show"), ms);
}

async function api(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `요청 실패 (${r.status})`);
  return data;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------------------------------------------------------------- modal

function openModal(title, html) {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = html;
  $("#modal").classList.add("show");
}
function closeModal() {
  $("#modal").classList.remove("show");
  $("#modalBody").innerHTML = "";  // stops the video / embed
  clearInterval(showLog._t);
}
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

function showImage(src) { openModal("화면", `<img src="${esc(src)}">`); }

async function showLog(id) {
  const load = async () => {
    const j = await (await fetch(`/api/jobs/${id}`)).json();
    const state = { queued: "대기 중", running: `진행 중 · ${j.elapsed}초`, done: "완료", failed: "실패" }[j.status];
    openModal(`${j.label} — ${state}`, `<pre id="logPre">${esc(j.log || "(아직 출력이 없어요)")}</pre>`);
    const pre = $("#logPre");
    pre.scrollTop = pre.scrollHeight;
    if (j.status !== "running" && j.status !== "queued") clearInterval(showLog._t);
  };
  clearInterval(showLog._t);
  await load();
  showLog._t = setInterval(load, 2000);
}

// ---------------------------------------------------------------- jobs

const seen = {};
async function pollJobs() {
  try {
    const jobs = await (await fetch("/api/jobs")).json();
    const active = jobs.filter((j) => j.status === "running" || j.status === "queued");
    const pill = $("#jobsPill");
    pill.classList.toggle("show", active.length > 0);
    if (active.length) {
      const r = active.find((j) => j.status === "running") || active[0];
      $("#jobsText").textContent = active.length > 1 ? `${r.label} 외 ${active.length - 1}개` : `${r.label} · ${r.elapsed}초`;
      pill.onclick = () => showLog(r.id);
    }
    let reload = false;
    for (const j of jobs) {
      const prev = seen[j.id];
      if (prev && (prev === "running" || prev === "queued") && (j.status === "done" || j.status === "failed")) {
        toast(j.status === "done" ? `✅ ${j.label} 완료` : `⚠️ ${j.label} 실패 — 로그를 확인하세요`, 5000);
        if (j.status === "done" && j.link && location.pathname === j.link.split("?")[0]) reload = true;
        if (document.querySelector(`[data-job="${j.id}"]`)) reload = true;
      }
      seen[j.id] = j.status;
    }
    if (reload && !editorDirty) setTimeout(() => location.reload(), 900);
  } catch (e) { /* server restarting */ }
}
if (STUDIO) {
  pollJobs();
  setInterval(pollJobs, 2500);
}

// ---------------------------------------------------------------- viewer: play a highlight

function openHL(card) {
  const h = JSON.parse(card.dataset.hl);
  const box = $("#modal .box");
  if (h.short) {
    box.classList.add("vertical");
    openModal(h.quote, `<video src="/media/shorts/${encodeURIComponent(h.short)}" controls autoplay playsinline class="modal-short"></video>`);
  } else {
    box.classList.remove("vertical");
    const at = Math.max(0, Math.floor(h.start));
    const page = `https://vod.sooplive.com/player/${h.t}?change_second=${at}`;
    openModal(h.quote || "하이라이트", `
      <div class="embed"><iframe src="https://vod.sooplive.com/player/${h.t}/embed?change_second=${at}&autoPlay=true&mutePlay=false"
        allow="autoplay; fullscreen" allowfullscreen referrerpolicy="origin"></iframe></div>
      <div class="embed-foot"><span class="muted small">${esc(h.vod)}</span>
        <a class="btn small" href="${page}" target="_blank" rel="noopener">SOOP에서 크게 보기 ↗</a></div>`);
  }
}

async function runPeaks(titleNo, bj, btn) {
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> 분석 중';
  try {
    await api(`/api/peaks/${titleNo}?bj=${encodeURIComponent(bj)}`);
    toast("채팅을 받아 하이라이트를 찾는 중이에요. 끝나면 알려 드릴게요.");
    seen._kick = true;
    setTimeout(() => location.href = `/v/${titleNo}?bj=${encodeURIComponent(bj)}`, 700);
  } catch (e) {
    toast(e.message, 5000);
    btn.disabled = false;
    btn.textContent = "하이라이트 찾기";
  }
}

async function runDraft(titleNo, sId, eId, btn) {
  const start = parseFloat($("#" + sId).value), end = parseFloat($("#" + eId).value);
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> 초안 만드는 중';
  try {
    await api(`/api/draft/${titleNo}`, { start, end });
    toast("받아쓰기·채팅·화면 캡처로 초안을 만드는 중이에요.");
    setTimeout(() => location.reload(), 700);
  } catch (e) {
    toast(e.message, 5000);
    btn.disabled = false;
    btn.textContent = "✂️ 초안 만들기";
  }
}

// ---------------------------------------------------------------- subtitle editor

let editorDirty = false;

function cueRow(c = { display: "", spoken: "" }) {
  const row = document.createElement("div");
  row.className = "cue";
  row.innerHTML = `<span class="no"></span>
    <input class="input display" value="${esc(c.display)}" placeholder="화면에 보일 자막">
    <input class="input spoken" value="${esc(c.spoken)}" placeholder="실제로 들린 말">
    <button class="x" title="이 줄 삭제">×</button>`;
  row.querySelector(".x").onclick = () => { row.remove(); renumber(); markDirty(); };
  row.querySelectorAll("input").forEach((i) => i.addEventListener("input", () => { markDiff(row); markDirty(); }));
  markDiff(row);
  return row;
}

function markDiff(row) {
  const norm = (x) => x.replace(/[\s.,?!…~"'“”‘’]/g, "");
  row.classList.toggle("diff", norm(row.querySelector(".display").value) !== norm(row.querySelector(".spoken").value));
}

function renumber() {
  const rows = document.querySelectorAll("#cues .cue");
  rows.forEach((r, i) => (r.querySelector(".no").textContent = i + 1));
  $("#cueCount").textContent = `${rows.length}줄 · 주황 테두리 = 화면 문구와 발음이 다른 줄`;
}

function markDirty() { editorDirty = true; }

function addCue(text) {
  const row = cueRow(text ? { display: text, spoken: text } : undefined);
  $("#cues").appendChild(row);
  renumber();
  markDirty();
  row.querySelector(".display").focus();
}

function renderTitle() {
  const t = $("#title").value.trim();
  let l1 = t, l2 = "";
  if (t.includes("|")) {
    [l1, l2] = t.split("|").map((x) => x.trim());
  } else {
    const w = t.split(" ");
    let best = [t, ""], diff = Infinity;
    for (let k = 1; k < w.length; k++) {
      const a = w.slice(0, k).join(" "), b = w.slice(k).join(" ");
      if (Math.abs(a.length - b.length) < diff) { diff = Math.abs(a.length - b.length); best = [a, b]; }
    }
    [l1, l2] = best;
  }
  $("#titlePreview").innerHTML = t
    ? `<div class="l1">${esc(l1)}</div><div class="l2">${esc(l2)}</div>`
    : '<div class="muted" style="font-weight:500; font-size:14px">제목을 입력하면 쇼츠 위쪽에 이렇게 보여요</div>';
}

function initEditor(cues) {
  const box = $("#cues");
  cues.forEach((c) => box.appendChild(cueRow(c)));
  renumber();
  renderTitle();
  $("#title").addEventListener("input", () => { renderTitle(); markDirty(); });
  ["#start", "#end", "#credit"].forEach((s) => $(s).addEventListener("input", markDirty));
  window.addEventListener("beforeunload", (e) => { if (editorDirty) { e.preventDefault(); e.returnValue = ""; } });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); saveShort(); }
  });
}

function collect() {
  return {
    title: $("#title").value.trim(),
    start: parseFloat($("#start").value),
    end: parseFloat($("#end").value),
    credit: $("#credit").value.trim(),
    cues: [...document.querySelectorAll("#cues .cue")].map((r) => ({
      display: r.querySelector(".display").value,
      spoken: r.querySelector(".spoken").value,
    })),
  };
}

async function saveShort(quiet) {
  const body = collect();
  if (!(body.end > body.start)) { toast("끝 시각이 시작보다 커야 해요", 4000); return false; }
  try {
    const r = await api(`/api/save/${TITLE_NO}/${encodeURIComponent(NAME)}`, body);
    editorDirty = false;
    if (!quiet) toast(`💾 저장했어요 (자막 ${r.cues}줄)`);
    return true;
  } catch (e) {
    toast(e.message, 5000);
    return false;
  }
}

async function buildShort(btn) {
  if (!(await saveShort(true))) return;
  btn.disabled = true;
  try {
    await api(`/api/build/${TITLE_NO}/${encodeURIComponent(NAME)}`);
    toast("🎬 자막 타이밍을 맞추고 렌더링하는 중이에요. 끝나면 이 화면이 새로고침돼요.", 5000);
    setTimeout(() => location.reload(), 900);
  } catch (e) {
    toast(e.message, 6000);
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------- home: streamer filter under the heading

function initCats(sel) {
  const wrap = $("#hlWrap"), cats = document.querySelectorAll("#cats .cat");
  const pick = (who, push) => {
    cats.forEach((c) => c.classList.toggle("on", c.dataset.who === who));
    let shown = 0;
    wrap.querySelectorAll(".day-sec").forEach((sec) => {
      let n = 0;
      sec.querySelectorAll(".sh").forEach((card) => {
        const on = !who || card.dataset.who === who;
        card.hidden = !on;
        n += on;
      });
      sec.hidden = n === 0;
      shown += n;
    });
    const btn = [...cats].find((c) => c.dataset.who === who);
    const name = who && btn ? btn.dataset.name : "";
    $("#catHead").hidden = !who;
    if (who) {
      $("#catTitle").textContent = `${name} 쇼츠 ${shown}개`;
      $("#catPast").href = `/s/${who}`;
    }
    $("#catEmpty").hidden = shown > 0;
    $("#catEmptyText").textContent = `${name}의 쇼츠는 아직 없어요.`;
    if (push) history.replaceState(null, "", who ? `/?s=${who}` : "/");
  };
  cats.forEach((c) => c.addEventListener("click", () => pick(c.dataset.who, true)));
  pick(sel || "", false);
}

// hover preview: the short plays muted inside its card
function previewOn(card) {
  const h = JSON.parse(card.dataset.hl), media = card.querySelector(".sh-media");
  if (!h.short || media.querySelector("video") || matchMedia("(hover: none)").matches) return;
  const v = document.createElement("video");
  Object.assign(v, { src: `/media/shorts/${encodeURIComponent(h.short)}`, muted: true, autoplay: true, loop: true, playsInline: true });
  media.appendChild(v);
}
function previewOff(card) {
  card.querySelector(".sh-media video")?.remove();
}

async function analyseDay(bj, iso, btn) {
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> 찾는 중';
  try {
    await api(`/api/day/${bj}/${iso}`);
    setTimeout(() => location.reload(), 800);
  } catch (e) {
    toast(e.message, 5000);
    btn.disabled = false;
    btn.textContent = "😂 하이라이트 찾기";
  }
}
