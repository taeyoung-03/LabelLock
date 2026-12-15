// BoxEditor: 이미지 위에 2D 박스를 그리고 고치는 캔버스. 검수 화면과 단독 라벨링 도구가 함께 쓴다.
// 좌표는 항상 0~1로 다루고, 화면에 그릴 때만 픽셀로 바꾼다.
const COLORS = ["#22c55e", "#f59e0b", "#38bdf8"];
const COORDS = ["x1", "y1", "x2", "y2"];
const clamp = (v, lo = 0, hi = 1) => Math.min(Math.max(v, lo), hi);

class BoxEditor {
  constructor(canvas, { classes, readonly = false, onChange }) {
    Object.assign(this, { canvas, classes, readonly, onChange, ctx: canvas.getContext("2d"),
      image: null, boxes: [], truth: [], original: new Map(), undoStack: [],
      selected: null, drawClass: 0, zoom: 1, pan: { x: 0, y: 0 }, drag: null, cursor: null });
    canvas.onpointerdown = e => this.down(e);
    canvas.onpointermove = e => this.move(e);
    canvas.onpointerup = canvas.onpointercancel = () => this.up();
    canvas.onpointerleave = () => { this.cursor = null; this.draw(); };
    canvas.oncontextmenu = e => e.preventDefault();
    canvas.addEventListener("wheel", e => this.wheel(e), { passive: false });
    addEventListener("keydown", e => this.key(e));
    addEventListener("resize", () => this.draw());
  }

  load(url, boxes = []) {
    this.boxes = boxes.map(b => ({ ...b }));
    this.original = new Map(boxes.map(b => [b.label_id, { ...b }]));
    Object.assign(this, { image: null, truth: [], undoStack: [], selected: null, drag: null, zoom: 1, pan: { x: 0, y: 0 } });
    return new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => { this.image = image; this.changed(); resolve(); };
      image.onerror = () => reject(new Error("이미지를 불러오지 못했습니다."));
      image.src = url;
    });
  }

  // ---------- 결과 ----------
  /** 처음 불러온 라벨과 비교해 바뀐 것만 돌려준다. */
  changes() {
    const left = new Set(this.boxes.map(b => b.label_id));
    const out = [...this.original.keys()].filter(id => !left.has(id)).map(id => ({ op: "delete", label_id: id }));
    for (const b of this.boxes) {
      const old = this.original.get(b.label_id);
      if (!old) out.push({ op: "create", ...this.plain(b) });
      else if (["class_id", ...COORDS].some(k => b[k] !== old[k])) out.push({ op: "update", label_id: b.label_id, ...this.plain(b) });
    }
    return out;
  }
  plain(b) { return Object.fromEntries(["class_id", ...COORDS].map(k => [k, b[k]])); }

  // ---------- 편집 ----------
  remember() { this.undoStack.push(this.boxes.map(b => ({ ...b }))); if (this.undoStack.length > 100) this.undoStack.shift(); }
  undo() { if (this.undoStack.length) { this.boxes = this.undoStack.pop(); this.selected = null; this.changed(); } }
  remove() {
    if (this.readonly || !this.selected) return;
    this.remember();
    this.boxes = this.boxes.filter(b => b !== this.selected);
    this.selected = null;
    this.changed();
  }
  setClass(id) {
    this.drawClass = id;
    if (!this.readonly && this.selected && this.selected.class_id !== id) { this.remember(); this.selected.class_id = id; }
    this.changed();
  }
  select(b) { this.selected = b; this.changed(); }
  changed() { this.draw(); this.onChange?.(this); }

  // ---------- 좌표 변환 ----------
  get scale() { return { x: this.canvas.width * this.zoom, y: this.canvas.height * this.zoom }; }
  toScreen(x, y) { return [x * this.scale.x + this.pan.x, y * this.scale.y + this.pan.y]; }
  mouse(e) {
    const r = this.canvas.getBoundingClientRect();
    return [(e.clientX - r.left) * this.canvas.width / r.width, (e.clientY - r.top) * this.canvas.height / r.height];
  }
  toImage([sx, sy]) { return [clamp((sx - this.pan.x) / this.scale.x), clamp((sy - this.pan.y) / this.scale.y)]; }

  /** 모서리·변의 조절점. 이름은 움직일 좌표다. */
  handles(b) {
    const mx = (b.x1 + b.x2) / 2, my = (b.y1 + b.y2) / 2;
    return [["x1 y1", b.x1, b.y1], ["y1", mx, b.y1], ["x2 y1", b.x2, b.y1], ["x2", b.x2, my],
            ["x2 y2", b.x2, b.y2], ["y2", mx, b.y2], ["x1 y2", b.x1, b.y2], ["x1", b.x1, my]]
      .map(([keys, x, y]) => ({ keys: keys.split(" "), at: this.toScreen(x, y) }));
  }

  // ---------- 마우스 ----------
  down(e) {
    if (!this.image) return;
    this.canvas.setPointerCapture(e.pointerId);
    const at = this.mouse(e), [x, y] = this.toImage(at);
    if (e.button !== 0) { this.drag = { type: "pan", at, pan: { ...this.pan } }; return; }
    const grip = !this.readonly && this.selected && !e.shiftKey &&
      this.handles(this.selected).find(h => Math.hypot(h.at[0] - at[0], h.at[1] - at[1]) < 9);
    if (grip) { this.remember(); this.drag = { type: "resize", keys: grip.keys }; return; }
    // 겹쳐 있으면 작은 박스부터 고른다. Shift를 누르면 박스 위에서도 새로 그린다.
    const hit = e.shiftKey ? null : this.boxes.filter(b => b.x1 <= x && x <= b.x2 && b.y1 <= y && y <= b.y2)
      .sort((a, b) => (a.x2 - a.x1) * (a.y2 - a.y1) - (b.x2 - b.x1) * (b.y2 - b.y1))[0];
    if (hit || this.readonly) {
      this.select(hit ?? null);
      if (hit && !this.readonly) this.drag = { type: "move", from: [x, y], start: { ...hit }, moved: false };
      return;
    }
    this.select(null);
    this.drag = { type: "draw", from: [x, y], to: [x, y] };
  }

  move(e) {
    if (!this.image) return;
    const at = this.mouse(e), [x, y] = this.toImage(at), d = this.drag, b = this.selected;
    this.cursor = at;
    if (d?.type === "pan") this.pan = { x: d.pan.x + at[0] - d.at[0], y: d.pan.y + at[1] - d.at[1] };
    if (d?.type === "draw") d.to = [x, y];
    if (d?.type === "resize") {
      const min = 0.002;
      for (const k of d.keys) {
        const v = k[0] === "x" ? x : y;
        b[k] = k[1] === "1" ? Math.min(v, b[k[0] + "2"] - min) : Math.max(v, b[k[0] + "1"] + min);
      }
      this.onChange?.(this);
    }
    if (d?.type === "move") {
      if (!d.moved && Math.hypot((x - d.from[0]) * this.scale.x, (y - d.from[1]) * this.scale.y) > 3) { this.remember(); d.moved = true; }
      if (d.moved) {
        const s = d.start, dx = clamp(x - d.from[0], -s.x1, 1 - s.x2), dy = clamp(y - d.from[1], -s.y1, 1 - s.y2);
        Object.assign(b, { x1: s.x1 + dx, x2: s.x2 + dx, y1: s.y1 + dy, y2: s.y2 + dy });
        this.onChange?.(this);
      }
    }
    this.draw();
  }

  up() {
    const d = this.drag;
    this.drag = null;
    if (d?.type === "draw") {
      const [x1, x2] = [d.from[0], d.to[0]].sort((a, b) => a - b), [y1, y2] = [d.from[1], d.to[1]].sort((a, b) => a - b);
      if ((x2 - x1) * this.scale.x > 4 && (y2 - y1) * this.scale.y > 4) {
        this.remember();
        const box = { class_id: this.drawClass, x1, y1, x2, y2 };
        this.boxes.push(box);
        this.selected = box;
      }
    }
    if (["draw", "resize"].includes(d?.type) || d?.moved)
      for (const k of COORDS) if (this.selected) this.selected[k] = clamp(+this.selected[k].toFixed(6));
    if (d) this.changed();
  }

  wheel(e) {
    e.preventDefault();
    if (!this.image) return;
    const at = this.mouse(e), old = this.zoom;
    this.zoom = clamp(old * (e.deltaY < 0 ? 1.2 : 1 / 1.2), 1, 12);
    const k = this.zoom / old;
    this.pan = this.zoom === 1 ? { x: 0, y: 0 } : { x: at[0] - (at[0] - this.pan.x) * k, y: at[1] - (at[1] - this.pan.y) * k };
    this.draw();
  }

  key(e) {
    if (["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName) || !this.image || this.readonly) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); this.undo(); }
    else if (e.ctrlKey || e.metaKey || e.altKey) return;
    else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); this.remove(); }
    else if (e.key === "Escape") { this.drag = null; this.select(null); }
    else if (this.classes[+e.key - 1] !== undefined && e.key !== "0") this.setClass(+e.key - 1);
  }

  // ---------- 그리기 ----------
  draw() {
    const { canvas, ctx, image } = this;
    if (!image) return;
    const w = Math.round(canvas.clientWidth * devicePixelRatio), h = Math.round(w * image.height / image.width);
    if (canvas.width !== w || canvas.height !== h) {
      const k = w / (canvas.width || w);
      this.pan = { x: this.pan.x * k, y: this.pan.y * k };
      canvas.width = w; canvas.height = h;
    }
    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(image, this.pan.x, this.pan.y, this.scale.x, this.scale.y);
    for (const b of this.truth) this.rect(b, "#ff4fd8", 2, [7, 5]);
    for (const b of this.boxes) {
      const color = COLORS[b.class_id], on = b === this.selected;
      this.rect(b, color, on ? 3 : 2);
      const [x, y] = this.toScreen(b.x1, b.y1);
      const text = this.classes[b.class_id] + (b.confidence != null ? ` ${b.confidence.toFixed(2)}` : "");
      ctx.font = `${12 * devicePixelRatio}px sans-serif`;
      const tw = ctx.measureText(text).width + 8, th = 16 * devicePixelRatio, ty = Math.max(y - th, 0);
      ctx.fillStyle = color; ctx.fillRect(x, ty, tw, th);
      ctx.fillStyle = "#101418"; ctx.fillText(text, x + 4, ty + th * 0.75);
      if (on && !this.readonly) for (const { at } of this.handles(b)) {
        ctx.fillStyle = "#fff"; ctx.strokeStyle = color; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.rect(at[0] - 4, at[1] - 4, 8, 8); ctx.fill(); ctx.stroke();
      }
    }
    if (this.drag?.type === "draw") {
      const [a, b] = [this.drag.from, this.drag.to];
      this.rect({ x1: a[0], y1: a[1], x2: b[0], y2: b[1] }, COLORS[this.drawClass], 2);
    } else if (this.cursor && !this.readonly && !this.drag) {
      ctx.strokeStyle = "rgba(255,255,255,.45)"; ctx.lineWidth = 1; ctx.beginPath();
      ctx.moveTo(this.cursor[0], 0); ctx.lineTo(this.cursor[0], h);
      ctx.moveTo(0, this.cursor[1]); ctx.lineTo(w, this.cursor[1]); ctx.stroke();
    }
  }
  rect(b, color, width, dash = []) {
    const [x1, y1] = this.toScreen(b.x1, b.y1), [x2, y2] = this.toScreen(b.x2, b.y2);
    this.ctx.strokeStyle = color; this.ctx.lineWidth = width * devicePixelRatio; this.ctx.setLineDash(dash);
    this.ctx.strokeRect(x1, y1, x2 - x1, y2 - y1); this.ctx.setLineDash([]);
  }
}
