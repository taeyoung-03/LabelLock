"""예외 상황 시연 겸 검증. 실제 DB에 여러 연결을 동시에 열어 확인한다.

python demo.py claim     TEST-02 두 검수자의 동시 배정
python demo.py late      TEST-03 점유 만료 후 늦은 저장
python demo.py bad-save  TEST-04 범위를 벗어난 좌표 저장
python demo.py bad-import TEST-05 잘못된 값이 섞인 예측 폴더
python demo.py crash     TEST-06 릴리스 생성 중 강제 종료, 릴리스 수정 시도
python demo.py deadlock  TEST-07 겹치는 일괄 재검수와 교착 재시도
python demo.py index     TEST-08 인덱스 전후 실행 계획
python demo.py all       전부 실행
"""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import psycopg

from labellock.dataset import DatasetManager
from labellock.db import DATA, ROOT, Database
from labellock.models import Box, ImportFailed, InvalidLabelError, LabelChange, StaleClaimError
from labellock.report import SEARCH
from labellock.review import ReviewDesk


class Demo:
    def __init__(self):
        self.db, self.failed = Database(), []
        self.conn = self.db.connect()
        self.desk = ReviewDesk(self.conn)
        users = {r["name"]: r["reviewer_id"] for r in self.desk.all("SELECT name, reviewer_id FROM reviewer")}
        self.admin, self.a, self.b = users["admin"], users["검수자A"], users["검수자B"]

    # ---------- 도우미 ----------
    def check(self, what: str, ok: bool):
        print(f"  [{'통과' if ok else '실패'}] {what}")
        if not ok:
            self.failed.append(what)

    def rejected(self, error, work) -> bool:
        """work가 error로 거부되는지 본다."""
        try:
            work()
        except error as e:
            print(f"  거부됨: {str(e).splitlines()[0]}")
            return True
        return False

    def state(self, sample_id: int) -> dict:
        """저장 전후를 비교할 샘플의 DB 상태."""
        return self.desk.one("""
            SELECT s.status, s.version,
                   (SELECT count(*) FROM review_log g WHERE g.sample_id = s.sample_id) AS logs,
                   (SELECT md5(string_agg(l::text, ',' ORDER BY l.label_id)) FROM label l
                     WHERE l.sample_id = s.sample_id) AS labels,
                   (SELECT reviewer_id FROM assignment a
                     WHERE a.sample_id = s.sample_id AND a.status = 'active') AS holder
            FROM sample s WHERE s.sample_id = %s""", sample_id)

    def give_back(self, *sample_ids: int):
        """시연에 쓴 샘플을 대기 상태로 돌려놓는다."""
        with self.conn.transaction():
            self.desk.run("UPDATE assignment SET status = 'released' WHERE sample_id = ANY(%s) AND status = 'active'",
                          list(sample_ids))
            self.desk.run("UPDATE sample SET status = 'pending', version = version + 1 "
                          "WHERE sample_id = ANY(%s) AND status = 'claimed'", list(sample_ids))

    def together(self, *works):
        """일을 각자 다른 연결로 동시에 시작한다."""
        barrier = threading.Barrier(len(works))

        def run(work):
            with self.db.connect() as conn:
                barrier.wait()
                return work(conn)
        with ThreadPoolExecutor(len(works)) as ex:
            return list(ex.map(run, works))

    # ---------- 시연 ----------
    def claim(self):
        """TEST-02 두 검수자가 동시에 다음 샘플 요청"""
        got = []
        for _ in range(20):
            got += self.together(lambda c: ReviewDesk(c).claim_sample(self.a), lambda c: ReviewDesk(c).claim_sample(self.b))
        print(f"  검수자A -> 샘플 #{got[0].sample_id}\n  검수자B -> 샘플 #{got[1].sample_id}  (같은 방법으로 20번 반복)")
        ids = [c.sample_id for c in got]
        self.check(f"동시 배정 {len(ids)}건이 모두 다른 샘플", len(set(ids)) == len(ids))
        twice = self.desk.all("SELECT sample_id FROM assignment WHERE status = 'active' GROUP BY 1 HAVING count(*) > 1")
        self.check("유효 점유가 둘 이상인 샘플 없음", not twice)
        self.give_back(*ids)

    def late(self):
        """TEST-03 점유가 만료되어 B에게 넘어간 샘플을 A가 늦게 저장"""
        old = self.desk.claim_sample(self.a)
        print(f"  A가 샘플 #{old.sample_id} 배정 (version={old.version})")
        self.desk.run("""UPDATE assignment SET claimed_at = claimed_at - interval '1 hour',
                         expires_at = now() - interval '1 second'
                         WHERE sample_id = %s AND status = 'active'""", old.sample_id)
        print(f"  30분이 지난 것으로 바꾸고 만료 처리 -> {self.desk.expire_assignments()}건 회수")
        new = self.desk.claim_sample(self.b)
        print(f"  B가 샘플 #{new.sample_id} 배정 (version={new.version})")
        self.check("회수된 샘플이 B에게 넘어감", new.sample_id == old.sample_id)
        before = self.state(old.sample_id)
        change = [LabelChange("create", box=Box(0, 0.1, 0.1, 0.2, 0.2))]
        self.check("A의 늦은 저장 거부", self.rejected(
            StaleClaimError, lambda: self.desk.save_sample(old.sample_id, self.a, old.version, change, "approved")))
        self.check("점유가 있어도 예전 version이면 거부", self.rejected(
            StaleClaimError, lambda: self.desk.save_sample(old.sample_id, self.b, old.version, change, "approved")))
        self.check("라벨·이력·B의 점유가 그대로", self.state(old.sample_id) == before)
        self.give_back(old.sample_id)

    def bad_save(self):
        """TEST-04 박스 3개 중 하나의 x2가 1.2"""
        c = self.desk.claim_sample(self.a)
        before = self.state(c.sample_id)
        changes = [LabelChange("create", box=Box(0, 0.1, 0.1, x2, 0.5)) for x2 in (0.3, 0.4, 1.2)]
        self.check("저장 거부", self.rejected(
            InvalidLabelError, lambda: self.desk.save_sample(c.sample_id, self.a, c.version, changes, "approved")))
        self.check("앞의 두 박스와 상태 변경도 취소됨", self.state(c.sample_id) == before)
        self.give_back(c.sample_id)

    def bad_import(self):
        """TEST-05 신뢰도 1.5가 섞인 예측 폴더 불러오기"""
        count = lambda: self.desk.one("""SELECT (SELECT count(*) FROM sample) AS 샘플, (SELECT count(*) FROM prediction) AS 예측,
                                         (SELECT count(*) FROM label) AS 라벨""")
        before, ds = count(), DatasetManager(self.conn)
        self.check("불러오기 거부", self.rejected(ImportFailed, lambda: ds.import_predictions(
            ds.find("detector", "yolo-det", "v8n-1"), DATA / "preds" / "bad")))
        print(f"  전 {before}\n  후 {count()}")
        self.check("세 테이블의 건수가 그대로", count() == before)

    def crash(self):
        """TEST-06 릴리스 생성 중 강제 종료, 만든 릴리스 수정 시도"""
        name = f"crash-{time.time_ns()}"
        p = subprocess.Popen([sys.executable, "-X", "utf8", ROOT / "manage.py", "release", "--name", name,
                              "--pause-before-commit"], stdout=subprocess.PIPE, text=True, encoding="utf-8")
        line = p.stdout.readline().strip()
        print(f"  {line}")
        p.kill(), p.wait(), p.stdout.close()
        print("  프로그램 강제 종료")
        self.check("COMMIT 직전까지 진행했음", "COMMIT" in line)
        time.sleep(1)
        self.check("release에 행 없음", not self.desk.one("SELECT 1 FROM release WHERE name = %s", name))
        self.check("release_label에 주인 없는 행 없음", not self.desk.one(
            "SELECT 1 FROM release_label WHERE release_id NOT IN (SELECT release_id FROM release) LIMIT 1"))

        def change(sql):
            with self.conn.transaction():
                self.conn.execute(sql)
        with self.conn.transaction(force_rollback=True):  # 시연용 릴리스는 끝나면 사라진다
            self.desk.run("""
                WITH r AS (INSERT INTO release (name, created_by) VALUES (%s, %s) RETURNING release_id)
                INSERT INTO release_label
                SELECT release_id, label_id, class_id, x1, y1, x2, y2
                FROM r, (SELECT * FROM label WHERE NOT is_deleted LIMIT 5) l""", name, self.admin)
            for sql in ("UPDATE release_label SET x1 = 0", "DELETE FROM release_label"):
                self.check(f"릴리스 {sql.split()[0]} 거부",
                           self.rejected(psycopg.errors.RaiseException, lambda: change(sql)))

    def deadlock(self):
        """TEST-07 겹치는 보류 샘플을 반대 순서로 동시에 재검수 지정"""
        ids = [r["sample_id"] for r in self.desk.all(
            "SELECT sample_id FROM sample WHERE status = 'pending' ORDER BY review_priority DESC LIMIT 50")]
        hold = lambda: self.desk.run("UPDATE sample SET status = 'on_hold' WHERE sample_id = ANY(%s)", ids)
        pending = lambda: self.desk.one("SELECT count(*) AS n FROM sample WHERE sample_id = ANY(%s) AND status = 'pending'",
                                        ids)["n"]
        hold()
        done = self.together(lambda c: ReviewDesk(c).reopen_samples(self.admin, ids),
                             lambda c: ReviewDesk(c).reopen_samples(self.admin, ids[::-1]))
        print(f"  요청 1 -> {done[0]}건, 요청 2 -> {done[1]}건")
        self.check("교착 없이 50건이 한 번씩만 처리됨", sum(done) == 50 and pending() == 50)

        # 순서를 지키지 않는 트랜잭션이 끼어들어 실제로 교착이 나는 경우
        hold()
        low, high, deadlocks = min(ids), max(ids), []

        class Watched(ReviewDesk):
            def all(self, sql, *args):
                try:
                    return super().all(sql, *args)
                except psycopg.errors.DeadlockDetected:
                    deadlocks.append(1)
                    raise

        with self.db.connect() as rude, self.db.connect() as polite, ThreadPoolExecutor(1) as ex:
            with rude.transaction():
                lock = "SELECT 1 FROM sample WHERE sample_id = %s FOR UPDATE"
                rude.execute("SET LOCAL deadlock_timeout = '10s'") if self._superuser() else None
                rude.execute(lock, (high,))
                job = ex.submit(Watched(polite).reopen_samples, self.admin, ids)
                time.sleep(0.5)          # polite가 low를 잡고 high를 기다리게 둔다
                rude.execute(lock, (low,))
            n = job.result(timeout=30)
        print(f"  일부러 만든 교착 {len(deadlocks)}회 -> 재시도 후 {n}건 처리")
        self.check("교착이 나도 다시 시도해 완료됨", len(deadlocks) >= 1 and n == 50 and pending() == 50)

    def _superuser(self) -> bool:
        return self.desk.one("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")["rolsuper"]

    def index(self):
        """TEST-08 인덱스 전후 실행 계획. 트랜잭션 안에서 인덱스를 지우고 잰 뒤 롤백해 원래대로 돌린다."""
        queue = """SELECT sample_id FROM sample WHERE status = 'pending'
                   ORDER BY review_priority, sample_id LIMIT 1 FOR UPDATE SKIP LOCKED"""
        search = (SEARCH, dict(status="pending", detector_id=None, class_id=2, limit=20, offset=0,
                               start=date.today() - timedelta(days=30), end=date.today() + timedelta(days=1)))

        def plan(sql, params=None):
            runs = [[r["QUERY PLAN"] for r in self.conn.execute("EXPLAIN ANALYZE " + sql, params)] for _ in range(5)]
            return min(runs, key=lambda lines: float(lines[-1].split()[2]))  # 5번 중 가장 빠른 실행
        self.conn.execute("ANALYZE sample, prediction, label")
        after = [plan(queue), plan(*search)]
        with self.conn.transaction(force_rollback=True):
            self.conn.execute("DROP INDEX idx_sample_queue, idx_label_sample, idx_prediction_sample_class")
            before = [plan(queue), plan(*search)]
        for name, b, a in zip(("QRY-06 배정", "QRY-22 검색"), before, after):
            print(f"\n  == {name}: {b[-1].split()[2]}ms -> {a[-1].split()[2]}ms")
            for title, lines in (("인덱스 없음", b), ("인덱스 있음", a)):
                print(f"  -- {title}", *lines, sep="\n     ")
            self.check(f"{name}에서 새 인덱스 사용", "idx_" in "".join(a) and "idx_" not in "".join(b))

    TESTS = {"claim": claim, "late": late, "bad-save": bad_save, "bad-import": bad_import,
             "crash": crash, "deadlock": deadlock, "index": index}

    def main(self, name: str):
        for test in self.TESTS.values() if name == "all" else [self.TESTS[name]]:
            print(f"\n{test.__doc__.splitlines()[0]}")
            test(self)
        print(f"\n{'모두 통과' if not self.failed else f'실패 {len(self.failed)}건: {self.failed}'}")
        return bool(self.failed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2 or sys.argv[1] not in (*Demo.TESTS, "all"):
        sys.exit(__doc__)
    sys.exit(Demo().main(sys.argv[1]))
