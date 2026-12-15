"""조회 업무: 검색과 통계 (FEAT-07). 모두 읽기 전용이다."""
from __future__ import annotations

from datetime import date

from .db import Service

# QRY-22: 검색. 실행 계획 비교(TEST-08)에서도 그대로 쓴다.
SEARCH = """
    SELECT s.sample_id, s.file_path, s.status, s.review_priority, d.name AS detector,
           COUNT(l.label_id) FILTER (WHERE NOT l.is_deleted) AS label_cnt
    FROM sample s
    JOIN detector d ON d.detector_id = s.detector_id
    LEFT JOIN label l ON l.sample_id = s.sample_id
    WHERE (%(status)s::varchar IS NULL OR s.status = %(status)s)
      AND (%(detector_id)s::int IS NULL OR s.detector_id = %(detector_id)s)
      AND (%(class_id)s::smallint IS NULL OR EXISTS (
            SELECT 1 FROM prediction p
            WHERE p.sample_id = s.sample_id AND p.class_id = %(class_id)s))
      AND s.created_at >= %(start)s AND s.created_at < %(end)s
    GROUP BY s.sample_id, d.name
    ORDER BY s.review_priority, s.sample_id
    LIMIT %(limit)s OFFSET %(offset)s"""


class Reporter(Service):

    def search_samples(self, status: str | None, detector_id: int | None, class_id: int | None,
                       start: date, end: date, page: int = 1, size: int = 20) -> list[dict]:
        """FUNC-10. 조건에 맞는 샘플을 검수 우선순위 순으로 한 쪽씩 돌려준다."""
        return self.conn.execute(SEARCH, dict(
            status=status, detector_id=detector_id, class_id=class_id, start=start, end=end,
            limit=size, offset=(page - 1) * size)).fetchall()

    def get_statistics(self, start: date, end: date) -> dict:
        """FUNC-11. 모델이 어떤 클래스를 자주 틀리는지, 누가 얼마나 검수했는지 집계한다."""
        return {
            # QRY-23
            "modify_rate": self.all("""
                WITH reviewed AS (
                  SELECT s.detector_id, p.class_id,
                         (l.is_deleted OR l.class_id <> p.class_id
                          OR (l.x1, l.y1, l.x2, l.y2) IS DISTINCT FROM (p.x1, p.y1, p.x2, p.y2)) AS modified
                  FROM prediction p
                  JOIN label l ON l.pred_id = p.pred_id
                  JOIN sample s ON s.sample_id = p.sample_id
                  WHERE s.status = 'approved')
                SELECT d.name, d.version, c.name AS class_name,
                       COUNT(*) AS boxes, ROUND(AVG(modified::int), 3) AS modify_rate
                FROM reviewed r
                JOIN detector d ON d.detector_id = r.detector_id
                JOIN object_class c ON c.class_id = r.class_id
                GROUP BY d.name, d.version, c.name ORDER BY modify_rate DESC"""),
            # QRY-24
            "throughput": self.all("""
                SELECT r.name, date_trunc('day', g.created_at)::date AS day,
                       COUNT(*) FILTER (WHERE g.action = 'approve') AS approved,
                       COUNT(*) FILTER (WHERE g.action = 'hold') AS held
                FROM review_log g JOIN reviewer r ON r.reviewer_id = g.reviewer_id
                WHERE g.created_at >= %s AND g.created_at < %s AND g.action IN ('approve', 'hold')
                GROUP BY r.name, day ORDER BY day DESC, r.name""", start, end),
            "status": self.all("SELECT status, COUNT(*) AS n FROM sample GROUP BY status ORDER BY status"),  # QRY-31
        }

    def releases(self) -> list[dict]:
        """FUNC-16. 릴리스 목록"""
        # QRY-32
        return self.all("""
            SELECT r.release_id, r.name, v.name AS created_by, r.created_at,
                   COUNT(rl.label_id) AS labels, COUNT(DISTINCT l.sample_id) AS samples
            FROM release r JOIN reviewer v ON v.reviewer_id = r.created_by
            LEFT JOIN release_label rl USING (release_id) LEFT JOIN label l USING (label_id)
            GROUP BY r.release_id, v.name ORDER BY r.release_id DESC""")

    def choices(self) -> dict:
        """FUNC-17, QRY-33. 화면의 선택 목록"""
        return {"reviewers": self.all("SELECT reviewer_id, name, role FROM reviewer ORDER BY reviewer_id"),
                "detectors": self.all("SELECT detector_id, name, version FROM detector ORDER BY detector_id"),
                "classes": self.all("SELECT class_id, name FROM object_class ORDER BY class_id")}

    def history(self, sample_id: int) -> list[dict]:
        """FUNC-18. 샘플 하나의 검수 이력"""
        # QRY-34
        return self.all("""
            SELECT g.created_at, r.name, g.action, g.label_id, g.before_value, g.after_value
            FROM review_log g JOIN reviewer r USING (reviewer_id)
            WHERE g.sample_id = %s ORDER BY g.log_id""", sample_id)
