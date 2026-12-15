"""PostgreSQL 연결.

연결은 autocommit으로 열고, 여러 문장을 묶을 때만 `with conn.transaction():`을 쓴다.
따라서 코드에서 이 블록이 곧 트랜잭션 범위이고, 블록 안에서 예외가 나면 전부 ROLLBACK된다.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .models import LabelLockError

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
logging.getLogger("psycopg").setLevel(logging.ERROR)  # KST-9 표기를 모른다는 경고를 끈다


def load_env(path: Path = ROOT / ".env") -> None:
    """.env의 KEY=VALUE를 환경 변수로 올린다. 이미 있는 환경 변수가 우선한다."""
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())


class Database:
    def __init__(self, url: str | None = None):
        load_env()
        self.url = url or os.environ.get("DATABASE_URL", "")
        if not self.url:
            raise SystemExit("DATABASE_URL이 없습니다. .env.example을 .env로 복사해 채우세요.")
        if self.url == "local":  # 서버 없이 내 PC에서 실행
            import pgserver
            self.url = pgserver.get_server(Path.home() / ".labellock_pg", cleanup_mode=None).get_uri()

    def connect(self) -> psycopg.Connection:
        return psycopg.connect(self.url, autocommit=True, row_factory=dict_row,
                               connect_timeout=10, options="-c search_path=labellock -c timezone=KST-9")

    def init(self, reset: bool = False) -> None:
        """스키마를 만든다. reset이면 labellock 스키마만 지우고 다시 만든다."""
        with self.connect() as conn, conn.transaction():
            if reset:
                conn.execute("DROP SCHEMA IF EXISTS labellock CASCADE")
            try:
                conn.execute((ROOT / "sql" / "schema.sql").read_text(encoding="utf-8"))
            except psycopg.errors.DuplicateSchema:
                raise LabelLockError("이미 만든 스키마가 있습니다. 지우고 다시 만들려면 --reset을 붙이세요.") from None


class Service:
    """연결 하나를 받아 업무 규칙을 실행하는 클래스들의 공통 부모."""

    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def one(self, sql: str, *args) -> dict | None:
        return self.conn.execute(sql, args).fetchone()

    def all(self, sql: str, *args) -> list[dict]:
        return self.conn.execute(sql, args).fetchall()

    def run(self, sql: str, *args) -> int:
        """변경 문장을 실행하고 영향받은 행 수를 돌려준다."""
        return self.conn.execute(sql, args).rowcount
