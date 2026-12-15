"""KITTI 이미지와 정답 박스.

색인(data/kitti_index.json.gz)에 이미지가 원본 zip의 어디에 있는지 적혀 있어서,
12GB짜리 zip을 통째로 받지 않고 필요한 이미지 한 장(약 0.8MB)만 받는다.
정답 박스는 DB에 넣지 않고 검수 품질을 채점할 때만 쓴다.
"""
from __future__ import annotations

import gzip
import io
import json
import threading
import urllib.request
import zlib
from functools import cached_property
from pathlib import Path

from PIL import Image

from .db import DATA
from .models import Box, NotFoundError


class Kitti:
    URL = "https://s3.eu-central-1.amazonaws.com/avg-kitti/data_object_image_2.zip"

    @cached_property
    def index(self) -> dict[str, dict]:
        with gzip.open(DATA / "kitti_index.json.gz", "rt", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def path(frame: str) -> str:
        """DB의 sample.file_path에 저장하는 상대 경로."""
        return f"kitti/{frame}.jpg"

    def find(self, file_path: str) -> Path:
        """file_path의 로컬 경로. 아직 없는 KITTI 이미지는 받아 온다."""
        frame = Path(file_path).stem
        return self.image(frame) if file_path == self.path(frame) else DATA / file_path

    def info(self, frame: str) -> dict:
        if frame not in self.index:
            raise NotFoundError(f"KITTI 프레임 {frame}은 색인에 없습니다. (000000 ~ {max(self.index)})")
        return self.index[frame]

    def truth(self, frame: str) -> list[Box]:
        return [Box(*b) for b in self.info(frame)["boxes"]]

    def image(self, frame: str) -> Path:
        """이미지 한 장의 로컬 경로. 없으면 KITTI 서버에서 받아 JPEG로 저장한다."""
        out = DATA / self.path(frame)
        if not out.exists():
            i = self.info(frame)
            span = f"bytes={i['offset']}-{i['offset'] + i['size'] - 1}"
            req = urllib.request.Request(self.URL, headers={"Range": span})
            with urllib.request.urlopen(req, timeout=30) as res:
                raw = res.read()
            if i["deflate"]:
                raw = zlib.decompress(raw, -15)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(f".{threading.get_ident()}.tmp")
            Image.open(io.BytesIO(raw)).convert("RGB").save(tmp, "JPEG", quality=92)
            tmp.replace(out)  # 받다가 끊겨도 깨진 이미지가 남지 않는다
        return out

    def score(self, frame: str, boxes: list[Box]) -> dict:
        """정답마다 같은 클래스의 박스를 하나씩 짝지어 평균 IoU를 낸다. 놓친 정답은 0점이다."""
        truth = self.truth(frame)
        pairs = sorted(((t.iou(b), i, j) for i, t in enumerate(truth) for j, b in enumerate(boxes)
                        if t.class_id == b.class_id), reverse=True)
        used_t, used_b, total = set(), set(), 0.0
        for iou, i, j in pairs:
            if iou >= 0.3 and i not in used_t and j not in used_b:
                used_t.add(i), used_b.add(j)
                total += iou
        return {"mean_iou": round(total / len(truth), 3), "truth": len(truth),
                "missed": len(truth) - len(used_t), "extra": len(boxes) - len(used_b)}
