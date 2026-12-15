"""데이터셋 업무: 모델·클래스 등록, 예측 불러오기, 릴리스 생성·내보내기 (FEAT-01, 02, 06)."""
from __future__ import annotations

import csv
import json
import re
import shutil
from itertools import groupby
from pathlib import Path

import psycopg
from PIL import Image
from psycopg import errors

from .db import DATA, Service
from .models import Box, DuplicateError, ImportFailed, NotFoundError, ReleaseError


class DatasetManager(Service):

    # ---------- 등록 ----------
    def register_detector(self, name: str, version: str, note: str | None = None) -> int:
        """FUNC-01"""
        try:  # QRY-01
            return self.one("""
                INSERT INTO detector (name, version, note) VALUES (%s, %s, %s)
                RETURNING detector_id""", name, version, note)["detector_id"]
        except errors.UniqueViolation as e:
            raise DuplicateError(f"이미 등록된 모델입니다: {name} {version}") from e

    def register_class(self, class_id: int, name: str) -> None:
        """FUNC-02"""
        try:  # QRY-02
            self.run("INSERT INTO object_class (class_id, name) VALUES (%s, %s)", class_id, name)
        except errors.UniqueViolation as e:
            raise DuplicateError(f"이미 등록된 클래스입니다: {class_id} {name}") from e

    def find(self, table: str, name: str, version: str | None = None) -> int:
        """FUNC-15, QRY-30. 이름으로 모델·사용자·릴리스의 ID를 찾는다."""
        sql, args = {
            "detector": ("SELECT detector_id AS id FROM detector WHERE name = %s AND version = %s", (name, version)),
            "admin": ("SELECT reviewer_id AS id FROM reviewer WHERE name = %s AND role = 'admin'", (name,)),
            "release": ("SELECT release_id AS id FROM release WHERE name = %s", (name,)),
        }[table]
        row = self.one(sql, *args)
        if row is None:
            raise NotFoundError(f"{table} '{' '.join(filter(None, (name, version)))}'을(를) 찾을 수 없습니다.")
        return row["id"]

    # ---------- 예측 불러오기 ----------
    def import_predictions(self, detector_id: int, pred_dir: str | Path) -> dict:
        """FUNC-03. 폴더 하나를 한 트랜잭션으로 불러온다. 한 줄이라도 잘못되면 전부 롤백한다.

        pred_dir/labels/*.txt : 한 줄에 `class cx cy w h confidence` (YOLO save_txt, save_conf 형식)
        pred_dir/images.csv   : file_path,width,height (data/ 기준 경로). 없으면 pred_dir/images/를 읽는다.
        """
        pred_dir, count = Path(pred_dir), {"samples": 0, "boxes": 0}
        with self.conn.transaction(), self.conn.cursor() as cur:
            for file_path, width, height in self._images(pred_dir):
                txt = pred_dir / "labels" / f"{Path(file_path).stem}.txt"
                preds = self._parse(txt)
                try:
                    # QRY-03: 예측이 없으면 놓친 객체가 있을 수 있으므로 0(가장 먼저 검수)
                    sample_id = self.one("""
                        INSERT INTO sample (detector_id, file_path, width, height, review_priority)
                        VALUES (%s, %s, %s, %s, %s) RETURNING sample_id""", detector_id, file_path, width, height,
                                         min((min(max(c, 0), 1) for _, c in preds), default=0))["sample_id"]
                    # QRY-04
                    cur.executemany("""
                        INSERT INTO prediction (sample_id, box_no, class_id, x1, y1, x2, y2, confidence)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                                    [(sample_id, no, *box.values, conf) for no, (box, conf) in enumerate(preds, 1)])
                    # QRY-05
                    self.run("""
                        INSERT INTO label (sample_id, pred_id, class_id, x1, y1, x2, y2)
                        SELECT sample_id, pred_id, class_id, x1, y1, x2, y2
                        FROM prediction WHERE sample_id = %s""", sample_id)
                except (errors.IntegrityError, errors.DataError) as e:
                    raise ImportFailed(self._explain(txt, file_path, e)) from e
                count["samples"] += 1
                count["boxes"] += len(preds)
            if not count["samples"]:
                raise ImportFailed(f"{pred_dir}: 불러올 이미지가 없습니다.")
        return count

    @staticmethod
    def _images(pred_dir: Path):
        manifest = pred_dir / "images.csv"
        if manifest.exists():
            with manifest.open(encoding="utf-8", newline="") as f:
                yield from ((r["file_path"], int(r["width"]), int(r["height"])) for r in csv.DictReader(f))
        elif (pred_dir / "images").is_dir():
            for path in sorted((pred_dir / "images").iterdir()):
                if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
                    if DATA not in path.resolve().parents:
                        raise ImportFailed(f"이미지는 {DATA} 아래에 있어야 합니다: {path}")
                    with Image.open(path) as im:
                        yield path.resolve().relative_to(DATA).as_posix(), *im.size

    @staticmethod
    def _parse(txt: Path) -> list[tuple[Box, float]]:
        preds = []
        for no, line in enumerate(txt.read_text().splitlines() if txt.exists() else [], 1):
            try:
                class_id, cx, cy, w, h, conf = line.split()
                preds.append((Box.from_yolo(class_id, cx, cy, w, h), float(conf)))
            except ValueError as e:
                raise ImportFailed(f"{txt.name} {no}번째 줄: 형식이 잘못되었습니다 ({line!r}). "
                                   "배치 전체를 취소했습니다.") from e
        return preds

    @staticmethod
    def _explain(txt: Path, file_path: str, e: psycopg.Error) -> str:
        """DB가 거부한 행의 box_no가 곧 파일의 줄 번호다."""
        if isinstance(e, errors.UniqueViolation):
            return f"{file_path}: 이미 불러온 이미지입니다. 배치 전체를 취소했습니다."
        m = re.match(r"Failing row contains \(\d+, \d+, (\d+),", e.diag.message_detail or "")
        where = f"{txt.name} {m[1]}번째 줄" if m else txt.name
        return f"{where}: 값이 잘못되었습니다 ({e.diag.message_primary}). 배치 전체를 취소했습니다."

    # ---------- 릴리스 ----------
    def create_release(self, name: str, admin_id: int, before_commit=None) -> dict:
        """FUNC-08. 트랜잭션 시작 시점에 승인된 라벨만 복사해 고정한다.

        before_commit은 COMMIT 직전에 부르는 함수로, 실행 중 중단을 시연할 때 쓴다.
        """
        self.conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        try:
            with self.conn.transaction():
                # QRY-19
                release_id = self.one("""
                    INSERT INTO release (name, created_by) VALUES (%s, %s)
                    RETURNING release_id""", name, admin_id)["release_id"]
                # QRY-20
                labels = self.run("""
                    INSERT INTO release_label (release_id, label_id, class_id, x1, y1, x2, y2)
                    SELECT %s, l.label_id, l.class_id, l.x1, l.y1, l.x2, l.y2
                    FROM label l JOIN sample s ON s.sample_id = l.sample_id
                    WHERE s.status = 'approved' AND NOT l.is_deleted""", release_id)
                if not labels:
                    raise ReleaseError("승인된 라벨이 없어 릴리스를 만들지 않았습니다.")
                if before_commit:
                    before_commit(labels)
        except errors.UniqueViolation as e:
            raise ReleaseError(f"이미 있는 릴리스 이름입니다: {name}") from e
        finally:
            if not self.conn.closed:
                self.conn.isolation_level = None
        return {"release_id": release_id, "labels": labels}

    def export_release(self, release_id: int, out_dir: str | Path, find_image=DATA.joinpath) -> dict:
        """FUNC-09. 릴리스를 YOLO 학습 폴더(images/, labels/, data.yaml)로 쓴다.

        find_image는 file_path를 실제 이미지 위치로 바꾸는 함수다.
        """
        # QRY-21
        classes = self.all("SELECT class_id, name FROM object_class ORDER BY class_id")
        rows = self.all("""
            SELECT s.file_path, rl.class_id, rl.x1, rl.y1, rl.x2, rl.y2
            FROM release_label rl
            JOIN label l ON l.label_id = rl.label_id
            JOIN sample s ON s.sample_id = l.sample_id
            WHERE rl.release_id = %s ORDER BY s.sample_id, rl.label_id""", release_id)
        if not rows:
            raise NotFoundError("릴리스를 찾을 수 없습니다.")
        out, count = Path(out_dir), {"labels": 0, "images": 0}
        if out.exists() and any(out.iterdir()):
            raise ReleaseError(f"{out} 폴더가 비어 있지 않습니다. 다른 폴더를 지정하세요.")
        for sub in ("images", "labels"):
            (out / sub).mkdir(parents=True, exist_ok=True)
        for file_path, group in groupby(rows, key=lambda r: r["file_path"]):
            src = find_image(file_path)
            name = file_path.replace("/", "_")  # 폴더가 달라도 이름이 겹치지 않게 한다
            (out / "labels" / name).with_suffix(".txt").write_text(
                "".join(Box.of(r).to_yolo() + "\n" for r in group))
            count["labels"] += 1
            if src.exists():
                shutil.copy(src, out / "images" / name)
                count["images"] += 1
        names = "".join(f"  {c['class_id']}: {json.dumps(c['name'])}\n" for c in classes)
        (out / "data.yaml").write_text(
            f"path: {json.dumps(str(out.resolve()), ensure_ascii=False)}\n"
            f"train: images\nval: images\nnames:\n{names}", encoding="utf-8")
        return count
