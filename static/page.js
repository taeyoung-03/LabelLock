// 편집기 화면. mode에 따라 검수(review), 조회(view), 단독 라벨링(label)으로 동작한다.
const $ = id => document.getElementById(id);
const { mode, classes, sampleId, frame } = JSON.parse($("config").textContent);

async function api(url, body) {
  const res = await fetch(url, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({ error: `서버 오류 (${res.status})` }));
  if (!res.ok) throw new Error(data.error);
  return data;
}
const say = (text, kind = "") => { $("message").textContent = text; $("message").className = kind; };
const attempt = work => async () => {
  document.querySelectorAll("button").forEach(b => b.disabled = true);
  try { await work(); } catch (e) { say(e.message, "bad"); }
  finally { document.querySelectorAll("button").forEach(b => b.disabled = false); refresh(); }
};

let sample = null;
const editor = new BoxEditor($("canvas"), { classes, readonly: mode === "view", onChange: refresh });

function refresh() {
  $("boxes").replaceChildren(...editor.boxes.map(b => {
    const row = document.createElement("div"), dot = document.createElement("i"), name = document.createElement("span"), info = document.createElement("span");
    row.className = "box" + (b === editor.selected ? " on" : "");
    dot.style.background = COLORS[b.class_id];
    name.textContent = classes[b.class_id];
    info.textContent = b.confidence != null ? `신뢰도 ${b.confidence.toFixed(2)}` : "직접 추가";
    info.className = "dim";
    row.append(dot, name, info);
    row.onclick = () => editor.select(b);
    return row;
  }));
  $("count").textContent = editor.boxes.length;
  document.querySelectorAll("[data-class]").forEach(b => b.classList.toggle("main", +b.dataset.class === editor.drawClass));
  if (mode === "review") ["approve", "hold"].forEach(id => $(id).disabled = !sample);
  if (mode === "review") $("next").disabled = !!sample;
}

// ---------- 검수·조회 ----------
async function open(id) {
  const data = await api(`/api/samples/${id}`);
  $("title").textContent = `샘플 #${id}`;
  $("detail").textContent = `${data.file_path} · ${data.width}×${data.height} · 상태 ${data.status} · version ${data.version}`;
  await editor.load(`/image/${data.file_path}`, data.labels);
  sample = data;
}
const next = attempt(async () => {
  say("배정받는 중...");
  const { sample_id } = await api("/api/claim", {});
  await open(sample_id);
  say("");
});
const save = decision => attempt(async () => {
  const { ops, quality } = await api(`/api/samples/${sample.sample_id}`, { version: sample.version, changes: editor.changes(), decision });
  const n = op => ops.filter(o => o === op).length;
  say(`샘플 #${sample.sample_id} ${decision === "approved" ? "승인" : "보류"} 완료 (라벨 수정 ${n("update")}, 추가 ${n("create")}, 삭제 ${n("delete")})`
    + (quality ? ` · 정답과 겹치는 정도: 모델 ${quality.before.mean_iou} → 검수 후 ${quality.after.mean_iou}` : ""), "ok");
  sample = null;
});

// ---------- 단독 라벨링 ----------
async function openFrame() {
  const info = await api(`/api/frames/${frame}`);
  $("title").textContent = `KITTI ${frame}`;
  $("detail").textContent = `${info.width}×${info.height}`;
  say("KITTI에서 이미지를 받는 중...");
  await editor.load(`/image/kitti/${frame}.jpg`);
  say("빈 곳을 드래그해 박스를 치세요.");
}
const result = attempt(async () => {
  const r = await api(`/api/frames/${frame}`, { boxes: editor.boxes.map(b => editor.plain(b)) });
  $("yolo").textContent = r.yolo || "(박스 없음)";
  $("pixels").textContent = r.pixels.map(p => `${p.class}: (${p.x1}, ${p.y1}) ~ (${p.x2}, ${p.y2})`).join("\n") || "(박스 없음)";
  $("result").hidden = false;
  if ($("truth").checked) {
    editor.truth = r.truth; editor.draw();
    say(`정답 ${r.score.truth}개 중 놓침 ${r.score.missed}개, 정답에 없는 박스 ${r.score.extra}개, 평균 IoU ${r.score.mean_iou}`, "ok");
  } else { editor.truth = []; editor.draw(); say(`박스 ${r.pixels.length}개의 좌표를 만들었습니다.`, "ok"); }
});

document.querySelectorAll("[data-class]").forEach(b => b.onclick = () => editor.setClass(+b.dataset.class));
if (mode !== "view") { $("undo").onclick = () => editor.undo(); $("remove").onclick = () => editor.remove(); }
if (mode === "review") { $("next").onclick = next; $("approve").onclick = save("approved"); $("hold").onclick = save("on_hold"); }
if (mode === "label") { $("export").onclick = result; $("copy").onclick = () => navigator.clipboard.writeText($("yolo").textContent); }
if (mode === "label") attempt(openFrame)();
else if (sampleId) attempt(() => open(sampleId))();
else { refresh(); say("[다음 샘플]을 누르면 모델이 가장 자신 없어 한 이미지부터 배정됩니다."); }
