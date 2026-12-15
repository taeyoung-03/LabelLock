"""검수 업무: 배정, 조회, 저장, 만료 회수, 일괄 재검수 (FEAT-03, 04, 05)."""
from __future__ import annotations

from pathlib import Path

from psycopg import errors
from psycopg.types.json import Jsonb

from .db import Service
from .kitti import Kitti
from .models import Box, Claim, InvalidLabelError, LabelChange, NotFoundError, StaleClaimError

STALE = "다른 검수자가 이어받은 샘플입니다. 새로고침 후 다시 배정받으세요."


class ReviewDesk(Service):

    def claim_sample(self, reviewer_id: int, lease_min: int = 30) -> Claim | None:
        """FUNC-04. 신뢰도가 가장 낮은 대기 샘플 하나를 잠가서 배정한다."""
        with self.conn.transaction():
            # QRY-06: 다른 트랜잭션이 잠근 행은 기다리지 않고 건너뛴다.
            row = self.one("""
                SELECT sample_id FROM sample WHERE status = 'pending'
                ORDER BY review_priority, sample_id LIMIT 1
                FOR UPDATE SKIP LOCKED""")
            if row is None:
                return None
            sample_id = row["sample_id"]
            # QRY-07
            version = self.one("""
                UPDATE sample SET status = 'claimed', version = version + 1
                WHERE sample_id = %s RETURNING version""", sample_id)["version"]
            # QRY-08
            self.run("""
                INSERT INTO assignment (sample_id, reviewer_id, claimed_at, expires_at, status)
                VALUES (%s, %s, now(), now() + make_interval(mins => %s), 'active')""",
                     sample_id, reviewer_id, lease_min)
        return Claim(sample_id, version)

    def current_claim(self, reviewer_id: int) -> Claim | None:
        """FUNC-13. 새로고침해도 하던 샘플을 이어서 하도록 내 유효 점유를 찾는다."""
        # QRY-28
        row = self.one("""
            SELECT s.sample_id, s.version FROM assignment a JOIN sample s USING (sample_id)
            WHERE a.reviewer_id = %s AND a.status = 'active' AND a.expires_at > now()
            ORDER BY a.claimed_at LIMIT 1""", reviewer_id)
        return Claim(**row) if row else None

    def load_sample(self, sample_id: int) -> dict:
        """FUNC-12. 검수 화면에 필요한 샘플, version, 살아 있는 라벨을 읽는다."""
        # QRY-25
        rows = self.all("""
            SELECT s.file_path, s.width, s.height, s.version, s.status,
                   l.label_id, l.pred_id, l.class_id, c.name AS class_name,
                   l.x1, l.y1, l.x2, l.y2, p.confidence
            FROM sample s
            LEFT JOIN label l ON l.sample_id = s.sample_id AND NOT l.is_deleted
            LEFT JOIN object_class c ON c.class_id = l.class_id
            LEFT JOIN prediction p ON p.pred_id = l.pred_id
            WHERE s.sample_id = %s ORDER BY l.label_id""", sample_id)
        if not rows:
            raise NotFoundError(f"샘플 #{sample_id}이 없습니다.")
        sample = {k: rows[0][k] for k in ("file_path", "width", "height", "version", "status")}
        labels = [{"label_id": r["label_id"], "class_name": r["class_name"], **Box.of(r).to_dict(),
                   "confidence": None if r["confidence"] is None else float(r["confidence"])}
                  for r in rows if r["label_id"] is not None]
        return {"sample_id": sample_id, **sample, "labels": labels}

    def save_sample(self, sample_id: int, reviewer_id: int, version: int,
                    changes: list[LabelChange], decision: str) -> None:
        """FUNC-06. 점유 종료, 상태 변경, 라벨 변경, 이력을 전부 반영하거나 전혀 반영하지 않는다."""
        if decision not in ("approved", "on_hold"):
            raise InvalidLabelError("저장 실패 - 승인 또는 보류만 할 수 있습니다.")
        try:
            with self.conn.transaction():
                # QRY-11: 아직 유효한 내 점유인가? (잠금 순서: assignment → sample)
                if not self.run("""
                        UPDATE assignment SET status = 'submitted'
                        WHERE sample_id = %s AND reviewer_id = %s
                          AND status = 'active' AND expires_at > now()""", sample_id, reviewer_id):
                    raise StaleClaimError(STALE)
                # QRY-12: 내가 본 version 그대로인가?
                if not self.run("""
                        UPDATE sample SET status = %s, version = version + 1
                        WHERE sample_id = %s AND version = %s AND status = 'claimed'""",
                                decision, sample_id, version):
                    raise StaleClaimError(STALE)
                before = {l["label_id"]: Box.of(l) for l in self.load_sample(sample_id)["labels"]}
                for change in changes:
                    self._apply(sample_id, reviewer_id, change, before)
                self._log(sample_id, None, reviewer_id, "approve" if decision == "approved" else "hold")
        except (errors.CheckViolation, errors.NumericValueOutOfRange) as e:
            raise InvalidLabelError("저장 실패 - 박스 좌표가 이미지 범위를 벗어났습니다. "
                                    "변경 사항이 저장되지 않았습니다.") from e
        except errors.ForeignKeyViolation as e:
            raise InvalidLabelError("저장 실패 - 등록되지 않은 클래스입니다. "
                                    "변경 사항이 저장되지 않았습니다.") from e

    def _apply(self, sample_id: int, reviewer_id: int, change: LabelChange, before: dict[int, Box]) -> None:
        label_id, box = change.label_id, change.box
        if change.op == "create":
            # QRY-14: 사람이 추가한 박스는 예측 원본이 없으므로 pred_id가 NULL이다.
            label_id = self.one("""
                INSERT INTO label (sample_id, pred_id, class_id, x1, y1, x2, y2)
                VALUES (%s, NULL, %s, %s, %s, %s, %s) RETURNING label_id""",
                                sample_id, *box.values)["label_id"]
        elif label_id not in before:
            raise InvalidLabelError(f"저장 실패 - 라벨 #{label_id}은 이 샘플에 없습니다.")
        elif change.op == "update":
            # QRY-13
            self.run("""
                UPDATE label SET class_id = %s, x1 = %s, y1 = %s, x2 = %s, y2 = %s, updated_at = now()
                WHERE label_id = %s AND sample_id = %s AND NOT is_deleted""",
                     *box.values, label_id, sample_id)
        else:
            # QRY-15: 이력과 릴리스가 참조하므로 지우지 않고 표시만 한다.
            self.run("""
                UPDATE label SET is_deleted = TRUE, updated_at = now()
                WHERE label_id = %s AND sample_id = %s""", label_id, sample_id)
        self._log(sample_id, label_id, reviewer_id, change.op, before.get(label_id), box)

    def _log(self, sample_id, label_id, reviewer_id, action, before: Box | None = None, after: Box | None = None):
        # QRY-16
        self.run("""
            INSERT INTO review_log (sample_id, label_id, reviewer_id, action, before_value, after_value)
            VALUES (%s, %s, %s, %s, %s, %s)""", sample_id, label_id, reviewer_id, action,
                 before and Jsonb(before.to_dict()), after and Jsonb(after.to_dict()))

    def expire_assignments(self) -> int:
        """FUNC-05. 기한이 지난 점유를 회수한다. version을 올려 이전 점유자의 저장을 무효로 만든다."""
        with self.conn.transaction():
            # QRY-09
            ids = [r["sample_id"] for r in self.all("""
                UPDATE assignment SET status = 'expired'
                WHERE status = 'active' AND expires_at < now() RETURNING sample_id""")]
            # QRY-10
            return self.run("""
                UPDATE sample SET status = 'pending', version = version + 1
                WHERE sample_id = ANY(%s) AND status = 'claimed'""", ids) if ids else 0

    def reopen_samples(self, admin_id: int, sample_ids: list[int], retries: int = 3) -> int:
        """FUNC-07. 보류 샘플을 한꺼번에 대기로 되돌린다. 교착이 나면 최대 3회 다시 시도한다."""
        for attempt in range(retries + 1):
            try:
                with self.conn.transaction():
                    # QRY-17: 모두가 같은 순서로 잠그면 서로 물고 기다리는 일이 없다.
                    ids = [r["sample_id"] for r in self.all("""
                        SELECT sample_id FROM sample
                        WHERE sample_id = ANY(%s) AND status = 'on_hold'
                        ORDER BY sample_id FOR UPDATE""", sample_ids)]
                    # QRY-18
                    self.run("""
                        UPDATE sample SET status = 'pending', version = version + 1
                        WHERE sample_id = ANY(%s) AND status = 'on_hold'""", ids)
                    for sample_id in ids:
                        self._log(sample_id, None, admin_id, "reopen")
                return len(ids)
            except errors.DeadlockDetected:
                if attempt == retries:
                    raise
        raise AssertionError("unreachable")

    def quality(self, sample_id: int, kitti: Kitti) -> dict | None:
        """FUNC-14. KITTI 정답과 비교해 모델 예측과 검수 결과의 점수를 나란히 낸다."""
        sample = self.load_sample(sample_id)
        frame = Path(sample["file_path"]).stem
        if sample["file_path"] != kitti.path(frame) or frame not in kitti.index:
            return None
        # QRY-29
        preds = self.all("SELECT class_id, x1, y1, x2, y2 FROM prediction WHERE sample_id = %s", sample_id)
        return {"before": kitti.score(frame, [Box.of(p) for p in preds]),
                "after": kitti.score(frame, [Box.of(l) for l in sample["labels"]])}
