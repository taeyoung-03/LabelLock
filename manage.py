"""관리 명령. `python manage.py --help`"""
from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from labellock.dataset import DatasetManager
from labellock.db import Database
from labellock.kitti import Kitti
from labellock.models import LabelLockError
from labellock.review import ReviewDesk
from labellock.seed import Seeder


class Manager:
    """명령 하나가 메서드 하나다."""

    def __init__(self, args):
        self.a, self.db = args, Database()

    def init(self):
        self.db.init(self.a.reset)
        print("labellock 스키마를 만들었습니다. (테이블 10개, 트리거, 인덱스)")

    def seed(self):
        with self.db.connect() as conn:
            kitti = Kitti()
            n = Seeder(conn, kitti).run(self.a.samples, self.a.reviewed)
            print(f"샘플 {n['samples']:,}건, 예측 박스 {n['boxes']:,}건, 가상 검수 이력 {self.a.reviewed:,}건을 넣었습니다.")
            queue = conn.execute("""
                SELECT file_path FROM sample WHERE status = 'pending'
                ORDER BY review_priority, sample_id LIMIT %s""", (self.a.images,)).fetchall()
            print(f"먼저 검수할 이미지 {len(queue)}장을 내려받는 중...", flush=True)
            with ThreadPoolExecutor(8) as ex:
                list(ex.map(kitti.find, [row["file_path"] for row in queue]))

    def add_detector(self):
        with self.db.connect() as conn:
            print("detector_id =", DatasetManager(conn).register_detector(self.a.name, self.a.version, self.a.note))

    def add_class(self):
        with self.db.connect() as conn:
            DatasetManager(conn).register_class(self.a.id, self.a.name)
            print(f"클래스 {self.a.id} {self.a.name}을(를) 등록했습니다.")

    def import_(self):
        with self.db.connect() as conn:
            ds, (name, _, version) = DatasetManager(conn), self.a.detector.partition(" ")
            n = ds.import_predictions(ds.find("detector", name, version), self.a.dir)
            print(f"샘플 {n['samples']:,}건, 예측 박스 {n['boxes']:,}건, 검수 라벨 {n['boxes']:,}건을 등록했습니다.")

    def expire(self):
        with self.db.connect() as conn:
            print(f"만료된 점유 {ReviewDesk(conn).expire_assignments()}건을 회수했습니다.")

    def release(self):
        def pause(labels):
            print(f"release_label {labels:,}행 복사 완료. COMMIT 전 대기 중... (Ctrl+C)", flush=True)
            while True:
                time.sleep(1)

        with self.db.connect() as conn:
            ds = DatasetManager(conn)
            r = ds.create_release(self.a.name, ds.find("admin", self.a.by), pause if self.a.pause_before_commit else None)
            print(f"릴리스 {self.a.name}을(를) 만들었습니다. 라벨 {r['labels']:,}건")

    def export(self):
        with self.db.connect() as conn:
            ds = DatasetManager(conn)
            n = ds.export_release(ds.find("release", self.a.release), self.a.out,
                                  *[Kitti().find] if self.a.fetch else [])
            print(f"{self.a.out}에 data.yaml, labels/ {n['labels']}개, images/ {n['images']}개를 만들었습니다.")
            if n["images"] < n["labels"]:
                print(f"이미지 {n['labels'] - n['images']}개는 이 PC에 내려받지 않은 것이라 라벨만 넣었습니다. (--fetch로 함께 받기)")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="LabelLock 관리 명령")
    sub = p.add_subparsers(dest="command", required=True)

    def command(name, help, *options):
        c = sub.add_parser(name, help=help)
        for flag, kw in options:
            c.add_argument(flag, **kw)

    need = dict(required=True)
    command("init", "스키마 생성", ("--reset", dict(action="store_true", help="labellock 스키마를 지우고 다시 생성")))
    command("seed", "초기 데이터 입력", ("--samples", dict(type=int, default=2000)),
            ("--reviewed", dict(type=int, default=500, help="가상 검수 이력 수")),
            ("--images", dict(type=int, default=30, help="미리 내려받을 이미지 수")))
    command("add-detector", "모델 등록", ("--name", need), ("--version", need), ("--note", {}))
    command("add-class", "클래스 등록", ("--id", dict(type=int, **need)), ("--name", need))
    command("import", "예측 폴더 불러오기", ("--detector", dict(help='"이름 버전"', **need)), ("--dir", need))
    command("expire", "만료된 점유 회수")
    command("release", "릴리스 생성", ("--name", need), ("--by", dict(default="admin")),
            ("--pause-before-commit", dict(action="store_true", help="중단 시연용")))
    command("export", "릴리스 내보내기", ("--release", need), ("--out", need),
            ("--fetch", dict(action="store_true", help="없는 KITTI 이미지를 내려받아 함께 넣기")))
    return p


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    try:
        getattr(Manager(args), {"import": "import_"}.get(args.command, args.command.replace("-", "_")))()
    except LabelLockError as e:
        sys.exit(f"오류: {e}")
    except KeyboardInterrupt:
        sys.exit("\n중단됨")
