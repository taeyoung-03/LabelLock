"""웹 서버. `python app.py`"""
from __future__ import annotations

import os
import secrets
import threading
import time
from datetime import date, timedelta, timezone
from functools import wraps

import psycopg
from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from labellock.dataset import DatasetManager
from labellock.db import DATA, Database
from labellock.kitti import Kitti
from labellock.models import CLASSES, Box, InvalidLabelError, LabelChange, LabelLockError, NotFoundError, StaleClaimError
from labellock.report import Reporter
from labellock.review import ReviewDesk

db, kitti = Database(), Kitti()
LEASE_MIN = int(os.environ.get("LEASE_MIN", 30))
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(16)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=1 << 20)
app.json.ensure_ascii = False
app.jinja_env.filters["kst"] = lambda t: t.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M")


# ---------- 연결, 사용자, 오류 ----------
def conn() -> psycopg.Connection:
    """요청마다 연결 하나를 열고 끝나면 닫는다."""
    if "conn" not in g:
        g.conn = db.connect()
    return g.conn


@app.teardown_appcontext
def close_conn(_):
    if "conn" in g:
        g.pop("conn").close()


def role(*allowed):
    """선택한 사용자의 역할을 DB에서 확인한다."""
    def wrap(view):
        @wraps(view)
        def inner(*args, **kw):
            g.user = conn().execute("SELECT reviewer_id, name, role FROM reviewer WHERE reviewer_id = %s",
                                    (session.get("reviewer_id"),)).fetchone()
            if g.user is None:
                return redirect(url_for("home"))
            if g.user["role"] not in allowed:
                abort(403, "이 기능을 쓸 수 있는 역할이 아닙니다.")
            return view(*args, **kw)
        return inner
    return wrap


@app.errorhandler(LabelLockError)
def business_error(e):
    code = 409 if isinstance(e, StaleClaimError) else 404 if isinstance(e, NotFoundError) else 400
    if request.path.startswith("/api/"):
        return jsonify(error=str(e)), code
    return render_template("message.html", message=str(e)), code


@app.errorhandler(403)
def forbidden(e):
    return render_template("message.html", message=e.description), 403


# ---------- 화면 ----------
@app.get("/")
def home():
    return render_template("home.html", reviewers=Reporter(conn()).choices()["reviewers"])


@app.post("/user")
def choose_user():
    session["reviewer_id"] = request.form.get("reviewer_id", type=int)
    user = conn().execute("SELECT name, role FROM reviewer WHERE reviewer_id = %s", (session["reviewer_id"],)).fetchone()
    if user is None:
        abort(403, "등록되지 않은 사용자입니다.")
    session["name"], session["role"] = user["name"], user["role"]
    return redirect(url_for("review" if user["role"] == "reviewer" else "samples"))


@app.get("/review")
@role("reviewer")
def review():
    claim = ReviewDesk(conn()).current_claim(g.user["reviewer_id"])
    return render_template("editor.html", mode="review", classes=CLASSES, sample_id=claim and claim.sample_id)


@app.get("/label")
def label():
    """DB 없이 이미지 한 장에 박스를 치고 좌표를 받는 단독 라벨링 도구."""
    frame = request.args.get("frame", "").strip()
    return render_template("editor.html", mode="label", classes=CLASSES, sample_id=None,
                           frame=frame.zfill(6) if frame else secrets.choice(sorted(kitti.index)))


def period() -> tuple[date, date]:
    """검색·통계 기간. 화면의 끝 날짜는 그날을 포함한다."""
    try:
        start = date.fromisoformat(request.args.get("start") or str(date.today() - timedelta(days=30)))
        return start, date.fromisoformat(request.args.get("end") or str(date.today()))
    except ValueError:
        raise InvalidLabelError("날짜 형식이 잘못되었습니다.") from None


@app.get("/samples")
@role("reviewer", "admin")
def samples():
    arg, report, (start, end) = request.args, Reporter(conn()), period()
    page = min(max(arg.get("page", 1, type=int), 1), 1_000_000)
    rows = report.search_samples(arg.get("status") or None, arg.get("detector", type=int), arg.get("cls", type=int),
                                 start, end + timedelta(days=1), page)
    return render_template("samples.html", rows=rows, page=page, start=start, end=end, **report.choices())


@app.get("/samples/<int:sample_id>")
@role("reviewer", "admin")
def sample_detail(sample_id):
    return render_template("editor.html", mode="view", classes=CLASSES, sample_id=sample_id,
                           history=Reporter(conn()).history(sample_id))


@app.post("/samples/reopen")
@role("admin")
def reopen():
    ReviewDesk(conn()).reopen_samples(g.user["reviewer_id"], request.form.getlist("id", type=int))
    return redirect(url_for("samples", status="on_hold"))


@app.get("/stats")
@role("admin")
def stats():
    start, end = period()
    return render_template("stats.html", start=start, end=end,
                           **Reporter(conn()).get_statistics(start, end + timedelta(days=1)))


@app.route("/releases", methods=["GET", "POST"])
@role("admin")
def releases():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not 1 <= len(name) <= 50:
            raise InvalidLabelError("릴리스 이름은 1~50자여야 합니다.")
        DatasetManager(conn()).create_release(name, g.user["reviewer_id"])
        return redirect(url_for("releases"))
    return render_template("releases.html", rows=Reporter(conn()).releases())


# ---------- 편집기가 부르는 API ----------
@app.post("/api/claim")
@role("reviewer")
def claim():
    claimed = ReviewDesk(conn()).claim_sample(g.user["reviewer_id"], LEASE_MIN)
    if claimed is None:
        raise NotFoundError("대기 중인 샘플이 없습니다.")
    return jsonify(sample_id=claimed.sample_id)


@app.get("/api/samples/<int:sample_id>")
@role("reviewer", "admin")
def load(sample_id):
    return jsonify(ReviewDesk(conn()).load_sample(sample_id))


@app.post("/api/samples/<int:sample_id>")
@role("reviewer")
def save(sample_id):
    body, desk = request.get_json(), ReviewDesk(conn())
    try:
        version, decision = int(body["version"]), body["decision"]
        changes = [LabelChange.of(c) for c in body["changes"]]
    except (KeyError, TypeError, ValueError):
        raise InvalidLabelError("저장 실패 - 요청 형식이 잘못되었습니다.") from None
    desk.save_sample(sample_id, g.user["reviewer_id"], version, changes, decision)
    return jsonify(ops=[c.op for c in changes], quality=desk.quality(sample_id, kitti))


@app.get("/api/frames/<frame>")
def frame_info(frame):
    info = kitti.info(frame)
    return jsonify(width=info["w"], height=info["h"])


@app.post("/api/frames/<frame>")
def frame_result(frame):
    """그린 박스를 YOLO 텍스트와 픽셀 좌표로 바꿔 돌려주고, 정답과 비교한 점수를 낸다."""
    info = kitti.info(frame)
    try:
        boxes = [Box.of(b) for b in request.get_json()["boxes"]]
        pixels = [{"class": CLASSES[b.class_id], "x1": round(b.x1 * info["w"], 1), "y1": round(b.y1 * info["h"], 1),
                   "x2": round(b.x2 * info["w"], 1), "y2": round(b.y2 * info["h"], 1)} for b in boxes]
    except (KeyError, TypeError, ValueError):
        raise InvalidLabelError("박스 형식이 잘못되었습니다.") from None
    return jsonify(yolo="\n".join(b.to_yolo() for b in boxes), pixels=pixels, score=kitti.score(frame, boxes),
                   truth=[t.to_dict() for t in kitti.truth(frame)])


@app.get("/image/<path:file_path>")
def image(file_path):
    """data/ 아래 이미지를 보낸다. 아직 없는 KITTI 이미지는 이때 받아 온다."""
    if not file_path.lower().endswith((".jpg", ".jpeg", ".png")):
        abort(404)
    try:
        kitti.find(file_path)
    except OSError as e:
        app.logger.warning("KITTI 내려받기 실패: %s", e)
        abort(502)
    return send_from_directory(DATA, file_path, max_age=3600)


# ---------- 만료 처리 작업 ----------
def expire_loop():
    """1분마다 기한이 지난 점유를 회수한다. DB가 잠깐 끊겨도 다음 주기에 다시 시도한다."""
    while True:
        try:
            with db.connect() as c:
                if n := ReviewDesk(c).expire_assignments():
                    app.logger.warning("만료된 점유 %d건을 회수했습니다.", n)
        except psycopg.Error as e:
            app.logger.warning("만료 처리 실패: %s", e)
        time.sleep(60)


if __name__ == "__main__":
    threading.Thread(target=expire_loop, daemon=True).start()
    app.run(os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", 60000)), threaded=True)
