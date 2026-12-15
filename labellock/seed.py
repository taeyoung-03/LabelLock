"""초기 데이터: KITTI 정답 박스를 일부러 틀어 '가상 모델의 예측'을 만든다. 난수 시드가 고정되어 결과가 항상 같다."""
from __future__ import annotations

import csv
import random
from pathlib import Path

from .dataset import DatasetManager
from .db import DATA
from .kitti import Kitti
from .models import CLASSES, Box, LabelChange
from .review import ReviewDesk

REVIEWERS = [("admin", "admin"), ("검수자A", "reviewer"), ("검수자B", "reviewer"), ("검수자C", "reviewer")]


class Seeder:
    def __init__(self, conn, kitti: Kitti, seed: int = 42):
        self.conn, self.kitti, self.rng = conn, kitti, random.Random(seed)
        self.dataset, self.desk = DatasetManager(conn), ReviewDesk(conn)

    def run(self, samples: int, reviewed: int) -> dict:
        for class_id, name in CLASSES.items():
            self.dataset.register_class(class_id, name)
        for name, role in REVIEWERS:
            self.desk.run("INSERT INTO reviewer (name, role) VALUES (%s, %s)", name, role)
        detector = self.dataset.register_detector("yolo-det", "v8n-1", "KITTI 정답을 변형한 가상 예측")

        frames = sorted(self.kitti.index)
        if samples + 13 > len(frames):
            raise SystemExit(f"--samples는 {len(frames) - 13} 이하여야 합니다.")
        big = self.write_batch("batch01", frames[:samples])
        self.write_batch("batch02", frames[samples:samples + 10])                # 시연에서 직접 불러올 정상 배치
        self.write_batch("bad", frames[samples + 10:samples + 13], broken=True)  # 신뢰도 1.5가 섞인 배치
        count = self.dataset.import_predictions(detector, big)
        self.simulate_reviews(reviewed)
        self.conn.execute("ANALYZE sample, prediction, label, assignment, review_log")
        return count

    # ---------- 가상 예측 ----------
    def write_batch(self, name: str, frames: list[str], broken: bool = False) -> Path:
        out = DATA / "preds" / name
        (out / "labels").mkdir(parents=True, exist_ok=True)
        with (out / "images.csv").open("w", encoding="utf-8", newline="") as f:
            rows = csv.writer(f)
            rows.writerow(["file_path", "width", "height"])
            for frame in frames:
                info = self.kitti.info(frame)
                rows.writerow([self.kitti.path(frame), info["w"], info["h"]])
                lines = [f"{box.to_yolo()} {conf:.3f}" for box, conf in self.predict(frame)]
                if broken and frame == frames[-1]:
                    lines.append("0 0.5 0.5 0.1 0.1 1.5")
                (out / "labels" / f"{frame}.txt").write_text("".join(l + "\n" for l in lines))
        return out

    def predict(self, frame: str) -> list[tuple[Box, float]]:
        """정답마다 확률적으로 실수를 넣고, 많이 틀린 박스일수록 낮은 신뢰도를 준다."""
        rng, preds = self.rng, []
        for box in self.kitti.truth(frame):
            dice = rng.random()
            if dice < 0.07:
                continue                                                        # 놓침
            if dice < 0.15:                                                     # 클래스 혼동
                wrong = rng.choice([c for c in CLASSES if c != box.class_id])
                preds.append((self.shift(Box(wrong, *box.values[1:]), 0.03), rng.uniform(0.30, 0.60)))
            elif dice < 0.35:                                                   # 위치가 크게 어긋남
                preds.append((self.shift(box, 0.18), rng.uniform(0.35, 0.70)))
            else:                                                               # 거의 맞음
                preds.append((self.shift(box, 0.02), rng.uniform(0.75, 0.98)))
        if rng.random() < 0.2:                                                  # 없는 물체를 있다고 함
            x, y = rng.uniform(0, 0.9), rng.uniform(0.4, 0.8)
            preds.append((Box(rng.choice(list(CLASSES)), x, y, x + 0.06, y + 0.15), rng.uniform(0.20, 0.45)))
        return preds

    def shift(self, box: Box, amount: float) -> Box:
        """박스 크기의 amount 비율만큼 네 변을 흔든다."""
        w, h = box.x2 - box.x1, box.y2 - box.y1
        move = lambda v, size: min(max(v + self.rng.uniform(-amount, amount) * size, 0), 1)
        new = Box(box.class_id, move(box.x1, w), move(box.y1, h), move(box.x2, w), move(box.y2, h))
        return new if new.x2 - new.x1 > 1e-4 and new.y2 - new.y1 > 1e-4 else box

    # ---------- 가상 검수 이력 ----------
    def simulate_reviews(self, n: int) -> None:
        """실제 배정·저장 함수로 n건을 검수해 통계와 릴리스에 쓸 이력을 만든다."""
        reviewers = [r["reviewer_id"] for r in self.desk.all("SELECT reviewer_id FROM reviewer WHERE role = 'reviewer'")]
        for _ in range(n):
            reviewer = self.rng.choice(reviewers)
            claim = self.desk.claim_sample(reviewer)
            if claim is None:
                break
            hold = self.rng.random() < 0.12
            changes = [] if hold else self.corrections(self.desk.load_sample(claim.sample_id))
            self.desk.save_sample(claim.sample_id, reviewer, claim.version, changes, "on_hold" if hold else "approved")
        # 하루에 몰리지 않도록 지난 열흘로 나눈다.
        self.desk.run("UPDATE review_log SET created_at = created_at - make_interval(days => 1 + sample_id %% 10)")

    def corrections(self, sample: dict) -> list[LabelChange]:
        """정답에 맞게 고치는 변경 목록을 만든다."""
        truth, changes = self.kitti.truth(Path(sample["file_path"]).stem), []
        for label in sample["labels"]:
            box = Box.of(label)
            best = max(truth, key=box.iou, default=None)
            if best is None or box.iou(best) < 0.3:
                changes.append(LabelChange("delete", label["label_id"]))
                continue
            truth.remove(best)
            if box.class_id != best.class_id or box.iou(best) < 0.9:
                changes.append(LabelChange("update", label["label_id"], best))
        return changes + [LabelChange("create", box=t) for t in truth]
