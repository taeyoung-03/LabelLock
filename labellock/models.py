"""계층 사이에서 주고받는 값 객체와 오류."""
from __future__ import annotations

from dataclasses import asdict, dataclass

CLASSES = {0: "Car", 1: "Pedestrian", 2: "Cyclist"}


class LabelLockError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 업무 오류."""


class DuplicateError(LabelLockError): ...
class ImportFailed(LabelLockError): ...
class StaleClaimError(LabelLockError): ...
class InvalidLabelError(LabelLockError): ...
class ReleaseError(LabelLockError): ...
class NotFoundError(LabelLockError): ...


@dataclass(frozen=True)
class Box:
    """0~1로 정규화한 2D 박스. 범위 검사는 DB의 CHECK 제약조건이 맡는다."""
    class_id: int
    x1: float
    y1: float
    x2: float
    y2: float

    @classmethod
    def of(cls, row: dict) -> Box:
        return cls(int(row["class_id"]), *(float(row[k]) for k in ("x1", "y1", "x2", "y2")))

    @classmethod
    def from_yolo(cls, class_id, cx, cy, w, h) -> Box:
        cx, cy, w, h = map(float, (cx, cy, w, h))

        def snap(v):  # 소수 6자리로 적으며 생긴 오차만 0, 1로 맞춘다. 더 벗어난 값은 DB가 거부한다.
            return 0.0 if -2e-6 < v < 0 else 1.0 if 1 < v < 1 + 2e-6 else round(v, 6)
        return cls(int(class_id), *map(snap, (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)))

    def to_yolo(self) -> str:
        cx, cy = (self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2
        return f"{self.class_id} {cx:.6f} {cy:.6f} {self.x2 - self.x1:.6f} {self.y2 - self.y1:.6f}"

    @property
    def values(self) -> tuple:
        return self.class_id, self.x1, self.y1, self.x2, self.y2

    @property
    def area(self) -> float:
        return max(0, self.x2 - self.x1) * max(0, self.y2 - self.y1)

    def iou(self, other: Box) -> float:
        """두 박스가 겹치는 정도. 0이면 안 겹치고 1이면 똑같다."""
        w = min(self.x2, other.x2) - max(self.x1, other.x1)
        h = min(self.y2, other.y2) - max(self.y1, other.y1)
        inter = max(0, w) * max(0, h)
        union = self.area + other.area - inter
        return inter / union if union else 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class LabelChange:
    """검수 화면이 보내는 변경 한 건. op는 create / update / delete."""
    op: str
    label_id: int | None = None
    box: Box | None = None

    @classmethod
    def of(cls, d: dict) -> LabelChange:
        try:
            if d["op"] not in ("create", "update", "delete"):
                raise ValueError(d["op"])
            return cls(d["op"], None if d["op"] == "create" else int(d["label_id"]),
                       None if d["op"] == "delete" else Box.of(d))
        except (KeyError, TypeError, ValueError) as e:
            raise InvalidLabelError(f"저장 실패 - 라벨 변경 형식이 잘못되었습니다: {e!r}") from e


@dataclass(frozen=True)
class Claim:
    sample_id: int
    version: int
