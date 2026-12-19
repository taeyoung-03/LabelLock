# 사용자 시나리오 — LabelLock: 비전 모델 예측 결과 검수 및 데이터셋 릴리스 관리 시스템

| 항목 | 내용 |
|---|---|
| 팀명 | LabelLock |
| 팀원 (이름/학번) | 이태영 / 2022112051 |
| 제출일 | 2026-12-18 |
| 문서 버전 | v2 (구현 결과에 맞춰 명령과 파일 구성을 수정) |

## 1. 프로젝트 개요

비전 모델을 개선하려면 모델의 예측 결과를 사람이 검수하여 학습 데이터로 다시 활용해야 한다. 이 과정을 파일과 메신저로 관리하면 같은 샘플을 여러 사람이 중복으로 검수하거나, 늦게 저장한 수정이 다른 사람의 수정을 덮어쓰거나, 어떤 라벨이 어떤 데이터셋 버전에 들어갔는지 추적하기 어렵다.

LabelLock은 모델의 예측 결과, 검수 중인 라벨, 검수 이력, 데이터셋 릴리스를 PostgreSQL로 관리한다. 검수자는 신뢰도가 낮은 샘플부터 배정받아 라벨을 수정·승인하고, 관리자는 승인된 라벨을 버전이 고정된 릴리스로 묶어 학습용 파일로 내보낸다.

1차 구현의 라벨 형식은 YOLO 형식의 2차원 바운딩 박스이며, 좌표는 이미지 크기로 나눈 0~1 범위의 값(x1, y1, x2, y2)으로 저장한다. 핵심 업무 규칙은 "한 샘플은 동시에 한 검수자만 처리할 수 있고, 승인된 샘플의 라벨만 릴리스에 포함되며, 한 번 만든 릴리스는 변경되지 않는다"이다.

## 2. 사용자

| 사용자 | 설명 | 데이터 접근 범위 |
|---|---|---|
| 관리자 | 모델·클래스를 등록하고 예측 결과를 불러오며, 릴리스를 만들고 통계를 확인한다. | 모든 테이블 조회, `detector`·`object_class`·`sample`·`prediction`·`release` 등록, 보류 샘플 상태 변경 |
| 검수자 | 샘플을 배정받아 라벨을 수정·추가·삭제하고 샘플을 승인 또는 보류한다. | 본인이 점유한 샘플의 `label` 변경, `review_log` 추가, 샘플 검색 조회 |
| 만료 처리 작업 (시스템) | 일정 주기로 점유 시간이 지난 배정을 회수한다. | `assignment`·`sample` 상태 변경 |

로그인은 구현하지 않으며, 화면에서 `reviewer` 테이블의 사용자를 선택해 역할(관리자/검수자)을 구분한다.

## 3. 시나리오

### SC-01. 예측 결과를 검수해 릴리스로 내보내기 (정상)

- **사용자**: 관리자, 검수자 A
- **상황**: 새로 학습한 탐지 모델의 예측 결과를 검수하여 재학습용 데이터셋 v1을 만들려고 한다.
- **목표**: 예측 박스를 사람이 확인·수정한 뒤, 승인된 라벨만 담긴 릴리스를 YOLO 학습 형식으로 내보낸다.

**진행 흐름**

1. 관리자가 모델(`detector`)과 클래스(`object_class`)를 등록한다.
2. 관리자가 예측 결과 폴더를 불러온다. 프로그램은 하나의 트랜잭션 안에서 이미지마다 `sample`을 만들고, 예측 박스를 `prediction`에 저장하고, 같은 값을 검수용 `label`로 복사한다. 샘플의 검수 우선순위(`review_priority`)는 예측 신뢰도의 최솟값으로 정한다.
3. 검수자 A가 "다음 샘플"을 요청한다. 프로그램은 `sample`에서 대기 상태이면서 우선순위가 가장 낮은 행을 `FOR UPDATE SKIP LOCKED`로 잠가 가져오고, 상태를 점유로 바꾸고 `version`을 1 올린 뒤 `assignment`에 30분 기한의 점유 기록을 남긴다.
4. 검수자 A가 화면에서 박스 하나의 크기를 고치고, 놓친 객체에 박스를 추가하고, 잘못된 박스를 삭제한 뒤 승인한다.
5. 프로그램은 하나의 트랜잭션에서 점유 기록을 종료하고, `version`을 비교해 샘플을 승인 상태로 바꾸고, `label`을 변경하고, 변경 전후 값을 `review_log`에 저장한다.
6. 3~5를 반복해 충분한 샘플이 승인되면, 관리자가 릴리스 `v1`을 만든다. 프로그램은 REPEATABLE READ 트랜잭션에서 `release` 행을 만들고 승인된 샘플의 라벨을 `release_label`로 복사한다.
7. 관리자가 릴리스를 내보낸다. 프로그램은 `release_label`을 읽어 `images/`, `labels/`, `data.yaml` 구조의 파일을 만든다.

**실행 예시**

```bash
$ python manage.py import --detector "yolo-det v8n-1" --dir data/preds/batch02
샘플 10건, 예측 박스 44건, 검수 라벨 44건을 등록했습니다.

# 검수자 A: 웹 화면 http://127.0.0.1:60000/review 에서 [다음 샘플] → 수정 → [승인]
# 화면 응답: 샘플 #128 승인 완료 (라벨 수정 1, 추가 1, 삭제 1)

$ python manage.py release --name v1 --by admin
릴리스 v1을(를) 만들었습니다. 라벨 2,268건

$ python manage.py export --release v1 --out export/v1
export/v1에 data.yaml, labels/ 422개, images/ 2개를 만들었습니다.
이미지 420개는 이 PC에 내려받지 않은 것이라 라벨만 넣었습니다. (--fetch로 함께 받기)
```

**결과**: `sample` 422건이 승인 상태가 되고, `label`에는 수정·추가·삭제가 반영되며, `review_log`에 변경마다 한 행이 쌓인다. `release` 1행과 `release_label` 2,268행이 추가되며, `release_label`은 트리거로 수정·삭제가 막혀 릴리스 시점의 값이 그대로 유지된다.

### SC-02. 동시 배정 요청과 점유 만료 후 늦은 저장 (예외: 동시 갱신)

- **사용자**: 검수자 A, 검수자 B, 만료 처리 작업
- **상황**: 두 검수자가 동시에 "다음 샘플"을 누르고, 검수자 A는 샘플을 연 채 자리를 비워 점유 시간이 지난다. 그 사이 샘플이 검수자 B에게 넘어간 뒤 A가 돌아와 저장을 누른다.
- **기대 동작**: 두 검수자는 서로 다른 샘플을 받는다. 만료된 A의 저장은 거부되고, B의 작업은 덮어써지지 않는다.

**진행 흐름**

1. A와 B가 동시에 배정을 요청한다. A의 트랜잭션이 샘플 #7을 잠그면, B의 `FOR UPDATE SKIP LOCKED`는 #7을 건너뛰고 #9를 받는다.
2. A의 점유 기한(30분)이 지나면 만료 처리 작업이 `assignment`를 만료 상태로 바꾸고, 샘플 #7을 대기 상태로 되돌리며 `version`을 올린다.
3. B가 #9를 마친 뒤 다음 샘플로 #7을 배정받는다. 이때 `version`이 한 번 더 오른다.
4. A가 예전 화면에서 저장을 누른다. 프로그램은 A의 점유 기록이 더 이상 유효하지 않고, A가 가진 `version`도 현재 값과 다르다는 것을 확인하고 트랜잭션을 롤백한다.
5. A의 화면에는 "다른 검수자가 이어받은 샘플입니다. 새로고침 후 다시 배정받으세요."가 표시된다.

**실행 예시**

```bash
$ python demo.py claim
  검수자A -> 샘플 #7
  검수자B -> 샘플 #9  (같은 방법으로 20번 반복)

$ python demo.py late
  거부됨: 다른 검수자가 이어받은 샘플입니다. 새로고침 후 다시 배정받으세요.
```

**결과**: `assignment`에는 A의 만료 기록과 B의 점유 기록이 남는다. 샘플 #7의 `label`과 `review_log`에는 A의 늦은 저장이 하나도 반영되지 않는다.

### SC-03. 잘못된 좌표 저장과 릴리스 생성 중 중단 (예외: 제약조건 위반·실행 중 중단)

- **사용자**: 검수자 A, 관리자
- **상황**: 검수자가 이미지 밖으로 나간 박스가 섞인 상태로 저장하고, 관리자는 릴리스를 만드는 도중 프로그램을 강제로 종료한다.
- **기대 동작**: 잘못된 박스가 하나라도 있으면 그 샘플의 변경 전체가 롤백된다. 중단된 릴리스는 행이 하나도 남지 않는다.

**진행 흐름**

1. 검수자 A가 박스 3개를 수정하는데, 그중 하나의 x2가 1.2이다.
2. 저장 트랜잭션에서 세 번째 박스의 `UPDATE label`이 `CHECK (0 <= x1 AND x1 < x2 AND x2 <= 1 ...)`에 걸려 오류가 난다. 프로그램은 ROLLBACK하고 앞의 두 박스 변경과 상태 변경도 취소한다.
3. 관리자가 릴리스 `v2` 생성을 시작한다. 시연용 옵션(`--pause-before-commit`)으로 COMMIT 직전에 멈춘 상태에서 Ctrl+C로 프로그램을 종료한다.
4. 연결이 끊기면 PostgreSQL이 열린 트랜잭션을 롤백한다.

**실행 예시**

```bash
# 화면 응답: 저장 실패 - 박스 좌표가 이미지 범위를 벗어났습니다. 변경 사항이 저장되지 않았습니다.

$ python manage.py release --name v2 --by admin --pause-before-commit
release_label 2,268행 복사 완료. COMMIT 전 대기 중... (Ctrl+C)
^C 중단됨

$ psql "$DATABASE_URL" -c "SELECT count(*) FROM labellock.release WHERE name = 'v2';"
 count
-------
     0
```

**결과**: 샘플은 점유 상태와 이전 라벨 값을 그대로 유지하고, `review_log`에도 아무것도 추가되지 않는다. `release`와 `release_label`에 `v2` 관련 행은 남지 않는다.

## 4. 시스템 구조

### 4.1 구성 요소

```
[검수자 브라우저 (HTML Canvas)] ──HTTP──▶ [Flask 웹 서버 (Python, psycopg 3)] ──SQL──▶ [PostgreSQL 16]
[관리자 터미널 (manage.py)] ──────────────────────────┘        │                      └─ 스키마: labellock
[만료 처리 작업 (app.py 안의 스레드, 1분 주기)] ─────────────────┘
                                                               └─ 오류 시 ROLLBACK, 사용자에게 메시지 출력
[이미지·예측 파일 (로컬 디스크)] ◀── 경로만 DB에 저장
```

| 구성 요소 | 역할 | 사용 기술 |
|---|---|---|
| 검수 화면 | 이미지 위에 박스를 그리고 드래그로 이동·크기 조절, 추가·삭제, 승인·보류 | HTML, JavaScript (Canvas) |
| 웹 서버 | 배정, 저장, 검색, 통계 요청 처리와 트랜잭션 관리 | Python 3.12, Flask, psycopg 3 |
| 관리 명령 | 모델·클래스 등록, 예측 불러오기, 일괄 재검수, 릴리스 생성·내보내기 | Python CLI (`manage.py`) |
| 만료 처리 작업 | 기한이 지난 점유를 회수 | Python (`app.py`의 백그라운드 스레드, `manage.py expire`) |
| 단독 라벨링 도구 | KITTI 이미지 한 장에 박스를 치고 YOLO 형식·픽셀 좌표를 받는다. DB에 저장하지 않는다 | 검수 화면과 같은 편집기 (`/label`) |
| 데이터베이스 | 모든 메타데이터, 라벨, 이력, 릴리스 저장 | PostgreSQL 16 |

### 4.2 테이블 구성

| 테이블 | 설명 | 기본키 | 외래키 | 주요 제약조건 (UNIQUE, CHECK, NOT NULL) |
|---|---|---|---|---|
| `detector` | 예측을 만든 모델 | `detector_id` | — | `UNIQUE (name, version)` |
| `object_class` | 객체 클래스 | `class_id` | — | `UNIQUE (name)` |
| `reviewer` | 관리자·검수자 | `reviewer_id` | — | `UNIQUE (name)`, `CHECK (role IN ('admin','reviewer'))` |
| `sample` | 이미지 한 장과 검수 상태 | `sample_id` | `detector_id → detector` | `UNIQUE (file_path)`, `CHECK (width > 0 AND height > 0)`, `CHECK (status IN ('pending','claimed','on_hold','approved'))`, `CHECK (review_priority BETWEEN 0 AND 1)` |
| `prediction` | 모델 예측 박스 원본 (변경하지 않음) | `pred_id` | `sample_id → sample`, `class_id → object_class` | `UNIQUE (sample_id, box_no)`, `UNIQUE (pred_id, sample_id)`, 좌표 CHECK, `CHECK (confidence BETWEEN 0 AND 1)` |
| `label` | 검수 중인 박스 | `label_id` | `sample_id → sample`, `class_id → object_class`, `(pred_id, sample_id) → prediction` (NULL 허용) | `UNIQUE (pred_id)`, 좌표 CHECK, `is_deleted NOT NULL` |
| `assignment` | 샘플 점유 기록 | `assignment_id` | `sample_id → sample`, `reviewer_id → reviewer` | `CHECK (expires_at > claimed_at)`, 상태 CHECK, 부분 UNIQUE `(sample_id) WHERE status = 'active'` |
| `review_log` | 검수 이력 (변경 전후 값) | `log_id` | `sample_id → sample`, `reviewer_id → reviewer`, `label_id → label` (NULL 허용) | 동작 CHECK (`create, update, delete, approve, hold, reopen`) |
| `release` | 데이터셋 릴리스 | `release_id` | `created_by → reviewer` | `UNIQUE (name)` |
| `release_label` | 릴리스 시점의 라벨 값 | `(release_id, label_id)` | `release_id → release`, `label_id → label`, `class_id → object_class` | 좌표 CHECK, 트리거로 UPDATE·DELETE 거부 |

좌표 CHECK는 `0 <= x1 AND x1 < x2 AND x2 <= 1 AND 0 <= y1 AND y1 < y2 AND y2 <= 1`이다.

- **정규화 수준**: 3NF. 모델 정보는 `detector`에만, 클래스 이름은 `object_class`에만 두고, 예측 원본(`prediction`)과 검수 결과(`label`)를 분리했다.
- **NULL 처리**: 사람이 새로 추가한 박스는 예측 원본이 없으므로 `label.pred_id`가 NULL이다. 샘플 단위 동작(승인·보류)의 이력은 `review_log.label_id`가 NULL이다.
- **반정규화 1 — `sample.review_priority`**: 예측 신뢰도의 최솟값으로 `prediction`에서 계산할 수 있지만, 배정 질의가 매번 집계하지 않고 인덱스로 바로 찾도록 불러올 때 한 번 계산해 저장한다. `prediction`은 불러온 뒤 바뀌지 않으므로 값이 어긋나지 않는다. 예측이 없는 샘플은 미탐 가능성이 있어 0으로 두어 먼저 검수한다.
- **반정규화 2 — `release_label`의 좌표·클래스**: `label`의 값을 복사하지만, 릴리스 시점의 값을 보존하는 것이 목적이므로 의도적으로 따로 저장한다.
- **복합 FK**: `label (pred_id, sample_id)`가 `prediction (pred_id, sample_id)`를 참조하게 하여, 라벨과 예측 원본이 같은 샘플에 속하도록 보장한다.

### 4.3 트랜잭션·동시성 처리

| 작업 | 트랜잭션 범위 (포함되는 질의 ID) | 격리 수준 · 잠금 방식 | 사용 이유 |
|---|---|---|---|
| 예측 불러오기 | QRY-03 ~ QRY-05 | READ COMMITTED | 파일 하나라도 형식이나 값이 잘못되면 그 배치 전체를 롤백해 절반만 들어간 데이터를 막는다. |
| 샘플 배정 | QRY-06 ~ QRY-08 | READ COMMITTED + `FOR UPDATE SKIP LOCKED` + 부분 UNIQUE | 동시 요청이 같은 샘플을 기다리지 않고 서로 다른 샘플을 받는다. 부분 UNIQUE가 한 샘플의 유효 점유를 하나로 제한한다. |
| 점유 만료 회수 | QRY-09 ~ QRY-10 | READ COMMITTED, 잠금 순서 `assignment` → `sample` | 회수할 때 `version`을 올려 이전 점유자의 저장을 무효로 만든다. 저장 트랜잭션과 잠금 순서를 같게 해 교착을 피한다. |
| 샘플 저장 | QRY-11 ~ QRY-16 | READ COMMITTED + 조건부 UPDATE (낙관적 잠금) | QRY-11이 유효한 본인 점유인지, QRY-12가 `version`이 같은지 확인한다. 영향받은 행이 0이면 롤백해 갱신 손실을 막는다. |
| 보류 샘플 일괄 재검수 | QRY-17, QRY-18, QRY-16 | READ COMMITTED + `ORDER BY sample_id FOR UPDATE` | 여러 행을 항상 같은 순서로 잠가 교착을 예방한다. 그래도 `DeadlockDetected`(40P01)가 나면 롤백 후 최대 3회 재시도한다. |
| 릴리스 생성 | QRY-19, QRY-20 | REPEATABLE READ | 생성 도중 다른 검수가 승인되어도 트랜잭션 시작 시점의 승인 목록만 복사한다. 중단되면 전체가 롤백된다. |

모든 질의는 psycopg의 매개변수 바인딩(`%s`)으로 실행해 SQL 인젝션을 막는다. 명세서의 SQL은 읽기 쉽게 `$1, $2` 형태로 적었다.

### 4.4 인덱스

| 인덱스 | 테이블(컬럼) | 사용하는 질의 ID | 이유 |
|---|---|---|---|
| `idx_sample_queue` | `sample (review_priority, sample_id) WHERE status = 'pending'` | QRY-06 | 대기 샘플 중 우선순위가 가장 낮은 행을 정렬 없이 바로 찾는다. |
| `uq_assignment_active` | `assignment (sample_id) WHERE status = 'active'` (UNIQUE) | QRY-08 | 한 샘플의 유효 점유를 하나로 제한하는 제약 역할을 겸한다. |
| `idx_assignment_expiry` | `assignment (expires_at) WHERE status = 'active'` | QRY-09 | 만료된 점유만 빠르게 찾는다. |
| `idx_label_sample` | `label (sample_id)` | QRY-20, QRY-22, QRY-25 | 샘플별 라벨 조회와 릴리스 복사에서 JOIN을 빠르게 한다. |
| `idx_prediction_sample_class` | `prediction (sample_id, class_id)` | QRY-22, QRY-23 | 클래스 조건 검색과 클래스별 수정 비율 집계를 빠르게 한다. |
| `idx_review_log_time` | `review_log (created_at, reviewer_id)` | QRY-24 | 기간별 검수자 처리량 집계 범위를 줄인다. |

시연에서는 초기 데이터(샘플 2,000건, 예측 박스 약 8,900건)를 넣고, QRY-06과 QRY-22를 인덱스 생성 전후로 `EXPLAIN ANALYZE`하여 실행 계획(Seq Scan → Index Scan)과 실행 시간을 비교한다.

### 4.5 실행 환경과 초기화 절차

- PostgreSQL 버전: 16
- 언어·라이브러리: Python 3.12, Flask, psycopg 3 (`requirements.txt`)
- 접속 정보: 환경 변수 또는 `.env`의 `DATABASE_URL` (예: `postgresql://아이디:****@127.0.0.1:15433/아이디`)
- 스키마 생성: `python manage.py init` (`sql/schema.sql` 실행. 전용 스키마 `labellock`에 테이블, 제약조건, 인덱스, 트리거를 만든다)
- 초기 데이터 입력: `python manage.py seed --samples 2000` (모델·클래스·검수자 등록, KITTI 2D 정답 라벨을 일부러 틀어 만든 YOLO 형식 가상 예측 생성)
- 프로그램 실행: `python app.py` (웹 서버와 만료 처리 작업), `python manage.py --help` (관리 명령)
- 예외 상황 시연: `python demo.py all` (또는 `claim`, `late`, `bad-save`, `bad-import`, `crash`, `deadlock`, `index`)

## 5. UML 다이어그램

### 5.1 유스케이스 다이어그램

```mermaid
flowchart LR
    admin(["👤 관리자"])
    reviewer(["👤 검수자"])
    timer(["⏱ 만료 처리 작업"])

    subgraph LabelLock
        uc1(("모델·클래스 등록"))
        uc2(("예측 결과 불러오기"))
        uc3(("샘플 배정 요청"))
        uc4(("라벨 수정·추가·삭제"))
        uc5(("샘플 승인·보류 저장"))
        uc6(("보류 샘플 일괄 재검수"))
        uc7(("릴리스 생성"))
        uc8(("릴리스 내보내기"))
        uc9(("샘플 검색"))
        uc10(("통계 조회"))
        uc11(("만료 점유 회수"))
    end

    reviewer --- uc3
    reviewer --- uc4
    reviewer --- uc5
    reviewer --- uc9
    uc1 --- admin
    uc2 --- admin
    uc6 --- admin
    uc7 --- admin
    uc8 --- admin
    uc9 --- admin
    uc10 --- admin
    uc11 --- timer
    uc5 -. "include" .-> uc4
    uc8 -. "include" .-> uc7
```

### 5.2 시퀀스 다이어그램 1 — 샘플 배정과 저장 (SC-01, SC-02)

```mermaid
sequenceDiagram
    actor A as 검수자 A
    actor B as 검수자 B
    participant App as 웹 서버
    participant DB as PostgreSQL

    A->>App: 다음 샘플 요청
    B->>App: 다음 샘플 요청 (동시)
    App->>DB: [A] BEGIN, QRY-06 SELECT ... FOR UPDATE SKIP LOCKED
    DB-->>App: [A] sample 7 잠금
    App->>DB: [B] BEGIN, QRY-06 SELECT ... FOR UPDATE SKIP LOCKED
    DB-->>App: [B] 잠긴 sample 7은 건너뛰고 sample 9
    App->>DB: [A] QRY-07 status='claimed', version 0 → 1
    App->>DB: [A] QRY-08 INSERT assignment (30분), COMMIT
    App->>DB: [B] QRY-07, QRY-08, COMMIT
    App-->>A: sample 7, version=1
    App-->>B: sample 9
    Note over App,DB: 30분 경과, 만료 처리 작업이 QRY-09·10 실행 (version → 2)<br/>B가 sample 9를 마친 뒤 sample 7을 배정받음 (version → 3)
    A->>App: 저장 요청 (version=1, 수정 내용)
    App->>DB: BEGIN
    App->>DB: QRY-11 UPDATE assignment ... AND status='active' AND expires_at > now()
    DB-->>App: 0 rows
    App->>DB: ROLLBACK
    App-->>A: 저장 거부 - 다른 검수자가 이어받은 샘플
    B->>App: 저장 요청 (version=3, 승인)
    App->>DB: BEGIN
    App->>DB: QRY-11 점유 종료 → 1 row
    App->>DB: QRY-12 UPDATE sample ... WHERE version=3 → 1 row
    App->>DB: QRY-13~15 라벨 변경, QRY-16 이력 저장
    App->>DB: COMMIT
    App-->>B: 승인 완료
```

### 5.3 시퀀스 다이어그램 2 — 릴리스 생성과 중단 (SC-01, SC-03)

```mermaid
sequenceDiagram
    actor M as 관리자
    participant CLI as manage.py
    participant DB as PostgreSQL

    M->>CLI: release --name v2
    CLI->>DB: BEGIN ISOLATION LEVEL REPEATABLE READ
    CLI->>DB: QRY-19 INSERT release ('v2')
    CLI->>DB: QRY-20 INSERT release_label SELECT ... status='approved'
    DB-->>CLI: 2,268 rows
    alt 정상 진행
        CLI->>DB: COMMIT
        CLI-->>M: 릴리스 v2 생성 완료
    else Ctrl+C 또는 연결 끊김
        M--xCLI: 강제 종료
        DB->>DB: 열린 트랜잭션 자동 ROLLBACK
        Note over DB: release, release_label에 v2 행 없음
    end
```

## 6. 역할 분담

| 팀원 | 담당 |
|---|---|
| 이태영 | 전체 (요구사항 분석, ERD·스키마 설계, FUNC-01 ~ FUNC-18 구현, 테스트·시연 준비) |

## 7. 기타 메모

- 1차 구현은 2차원 바운딩 박스를 대상으로 한다. 배정·저장·릴리스 규칙은 라벨 모양과 관계없으므로, 이후 마스크나 3차원 박스는 좌표 테이블과 화면, 불러오기·내보내기만 추가해 확장할 수 있다.
- 시연 데이터는 공개 데이터셋 KITTI의 이미지와 2D 라벨을 사용한다. 정답 박스를 이동·크기 변경·삭제·추가·클래스 변경하여 가상 예측을 만들고, 변형한 박스에는 낮은 신뢰도를 주어 우선 검수되게 한다. 정답 라벨은 DB에 넣지 않고 따로 보관하여 검수 후 라벨 품질을 비교하는 데 쓴다.
- 클래스는 Car, Pedestrian, Cyclist를 사용하고 KITTI의 DontCare 영역은 불러오지 않는다.
