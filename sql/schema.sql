-- LabelLock 스키마: 테이블 10개, 제약조건, 트리거, 인덱스
-- 실행: python manage.py init   또는   psql -f sql/schema.sql
-- 같은 DB의 다른 테이블과 섞이지 않도록 전용 스키마(labellock) 안에 만든다.
CREATE SCHEMA labellock;
SET search_path TO labellock;

CREATE TABLE detector (
    detector_id SERIAL PRIMARY KEY,
    name        VARCHAR(50) NOT NULL,
    version     VARCHAR(30) NOT NULL,
    note        TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);

CREATE TABLE object_class (
    class_id SMALLINT PRIMARY KEY,
    name     VARCHAR(50) NOT NULL UNIQUE
);

CREATE TABLE reviewer (
    reviewer_id SERIAL PRIMARY KEY,
    name        VARCHAR(30) NOT NULL UNIQUE,
    role        VARCHAR(10) NOT NULL CHECK (role IN ('admin', 'reviewer'))
);

CREATE TABLE sample (
    sample_id       SERIAL PRIMARY KEY,
    detector_id     INT NOT NULL REFERENCES detector,
    file_path       TEXT NOT NULL UNIQUE,
    width           INT NOT NULL,
    height          INT NOT NULL,
    status          VARCHAR(10) NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'claimed', 'on_hold', 'approved')),
    version         INT NOT NULL DEFAULT 0,
    review_priority REAL NOT NULL CHECK (review_priority BETWEEN 0 AND 1),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (width > 0 AND height > 0)
);

CREATE TABLE prediction (
    pred_id    BIGSERIAL PRIMARY KEY,
    sample_id  INT NOT NULL REFERENCES sample,
    box_no     INT NOT NULL,
    class_id   SMALLINT NOT NULL REFERENCES object_class,
    x1 NUMERIC(7,6) NOT NULL, y1 NUMERIC(7,6) NOT NULL,
    x2 NUMERIC(7,6) NOT NULL, y2 NUMERIC(7,6) NOT NULL,
    confidence NUMERIC(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    UNIQUE (sample_id, box_no),
    UNIQUE (pred_id, sample_id),
    CHECK (0 <= x1 AND x1 < x2 AND x2 <= 1 AND 0 <= y1 AND y1 < y2 AND y2 <= 1)
);

CREATE TABLE label (
    label_id   BIGSERIAL PRIMARY KEY,
    sample_id  INT NOT NULL REFERENCES sample,
    pred_id    BIGINT UNIQUE,
    class_id   SMALLINT NOT NULL REFERENCES object_class,
    x1 NUMERIC(7,6) NOT NULL, y1 NUMERIC(7,6) NOT NULL,
    x2 NUMERIC(7,6) NOT NULL, y2 NUMERIC(7,6) NOT NULL,
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (pred_id, sample_id) REFERENCES prediction (pred_id, sample_id),
    CHECK (0 <= x1 AND x1 < x2 AND x2 <= 1 AND 0 <= y1 AND y1 < y2 AND y2 <= 1)
);

CREATE TABLE assignment (
    assignment_id BIGSERIAL PRIMARY KEY,
    sample_id     INT NOT NULL REFERENCES sample,
    reviewer_id   INT NOT NULL REFERENCES reviewer,
    claimed_at    TIMESTAMPTZ NOT NULL,
    expires_at    TIMESTAMPTZ NOT NULL,
    status        VARCHAR(10) NOT NULL
                  CHECK (status IN ('active', 'submitted', 'expired', 'released')),
    CHECK (expires_at > claimed_at)
);

CREATE TABLE review_log (
    log_id       BIGSERIAL PRIMARY KEY,
    sample_id    INT NOT NULL REFERENCES sample,
    label_id     BIGINT REFERENCES label,
    reviewer_id  INT NOT NULL REFERENCES reviewer,
    action       VARCHAR(10) NOT NULL
                 CHECK (action IN ('create', 'update', 'delete', 'approve', 'hold', 'reopen')),
    before_value JSONB,
    after_value  JSONB,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE release (
    release_id SERIAL PRIMARY KEY,
    name       VARCHAR(50) NOT NULL UNIQUE,
    created_by INT NOT NULL REFERENCES reviewer,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE release_label (
    release_id INT REFERENCES release,
    label_id   BIGINT REFERENCES label,
    class_id   SMALLINT NOT NULL REFERENCES object_class,
    x1 NUMERIC(7,6) NOT NULL, y1 NUMERIC(7,6) NOT NULL,
    x2 NUMERIC(7,6) NOT NULL, y2 NUMERIC(7,6) NOT NULL,
    PRIMARY KEY (release_id, label_id),
    CHECK (0 <= x1 AND x1 < x2 AND x2 <= 1 AND 0 <= y1 AND y1 < y2 AND y2 <= 1)
);

-- QRY-26: 만든 릴리스는 수정·삭제할 수 없다.
CREATE FUNCTION forbid_release_change() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'release_label is immutable';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_release_label_immutable
BEFORE UPDATE OR DELETE ON release_label
FOR EACH ROW EXECUTE FUNCTION forbid_release_change();

-- QRY-27: 인덱스
CREATE INDEX idx_sample_queue ON sample (review_priority, sample_id) WHERE status = 'pending';
CREATE UNIQUE INDEX uq_assignment_active ON assignment (sample_id) WHERE status = 'active';
CREATE INDEX idx_assignment_expiry ON assignment (expires_at) WHERE status = 'active';
CREATE INDEX idx_label_sample ON label (sample_id);
CREATE INDEX idx_prediction_sample_class ON prediction (sample_id, class_id);
CREATE INDEX idx_review_log_time ON review_log (created_at, reviewer_id);
