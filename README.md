# LabelLock: Detection Label Review and Dataset Release

본 저장소는 비전 모델이 예측한 2D 박스를 사람이 검수하고, 승인된 라벨만 묶어 변경되지 않는 학습 데이터셋(릴리스)으로 내보내는 코드입니다.  
웹 화면에서 박스를 고치고, 라벨·검수 이력·릴리스는 PostgreSQL에 저장합니다. 예제 데이터로는 KITTI Object Detection의 이미지와 2D 라벨을 사용합니다.

여러 사람이 함께 라벨을 고칠 때 생기는 문제를 트랜잭션과 제약조건으로 막습니다.

1. **동시 요청**: 샘플(사진) 하나는 한 검수자만 점유합니다. 동시에 요청해도 `FOR UPDATE SKIP LOCKED`로 잠긴 샘플을 건너뛰어 서로 다른 샘플을 받습니다.
2. **늦은 저장**: 점유 시간(30분)이 지나 다른 사람에게 넘어간 샘플은 `version` 비교로 저장을 거부합니다.
3. **잘못된 값**: 박스가 이미지 범위를 벗어나면 `CHECK` 제약조건이 막고, 함께 저장하던 다른 변경도 모두 롤백합니다.
4. **실행 중 강제 종료**: 릴리스를 만들다가 프로그램이 꺼지면 전체가 롤백되어 일부만 남지 않습니다.

릴리스는 만든 시점의 라벨을 복사해 고정하며, 이후의 수정과 삭제는 트리거로 막습니다.

데이터는 `예측 불러오기 → 샘플 배정 → 검수·저장 → 릴리스 생성 → YOLO 형식 내보내기` 순서로 흐릅니다.

| 항목 | 링크 |
|---|---|
| 시연 동영상 (실습 서버 DB) | https://youtu.be/230uYP9dLuQ |
| 시연 동영상 (내 PC의 DB, 전체 기능) | https://youtu.be/jvtpZ2d6j4w |
| 최종 보고서 | [docs/LabelLock_report.pdf](docs/LabelLock_report.pdf) |
| 발표자료 | [slides/LabelLock_slides.pdf](slides/LabelLock_slides.pdf) |

## Why LabelLock

CVAT, Label Studio 같은 범용 라벨링 도구가 이미 있습니다. LabelLock은 그 편집기를 대신하려는 것이 아니라, **모델이 예측한 박스를 여러 사람이 검수해 학습 데이터 버전으로 만드는 과정**에 맞춘 프로그램입니다.

- **데이터 규칙을 데이터베이스가 지킵니다.** 중복 배정, 늦은 저장, 부분 저장, 만든 버전의 변경을 화면 코드가 아니라 트랜잭션, 제약조건, 트리거로 막아서, SQL이나 다른 스크립트로 데이터를 다뤄도 규칙이 유지됩니다.
- **모델의 약점을 바로 보여 줍니다.** 예측 원본과 사람이 고친 결과를 따로 저장해, 모델·물체 종류별로 사람이 얼마나 고쳤는지 SQL 한 번으로 계산합니다.
- **사람의 시간을 틀린 곳에 먼저 씁니다.** 모델이 자신 없어 한(신뢰도가 낮은) 사진부터 배정합니다.
- **학습 데이터를 버전으로 남깁니다.** 승인된 라벨만 담은 수정 불가능한 버전을 만들어 같은 실험을 다시 할 수 있습니다.
- **가볍습니다.** PostgreSQL과 Python 웹 서버 하나로 동작하고, 작업자는 브라우저만 있으면 됩니다.

마스크나 키포인트 같은 다양한 라벨 형식, 로그인과 세밀한 권한 관리가 필요하면 기존 도구가 더 알맞습니다. LabelLock의 대상은 모델 예측을 박스 단위로 검수하고 학습 데이터 버전을 관리하려는 연구실이나 소규모 팀입니다.

## Repository Structure

```text
LabelLock/
├── labellock/
│   ├── dataset.py
│   ├── db.py
│   ├── kitti.py
│   ├── models.py
│   ├── report.py
│   ├── review.py
│   └── seed.py
├── sql/
│   ├── schema.sql             # 테이블, 제약조건, 트리거, 인덱스
│   └── seed.sql               # 초기 데이터 (가상 데이터)
├── static/
│   ├── editor.js
│   ├── page.js
│   └── style.css
├── templates/
├── data/
│   ├── kitti/                 # 예제 이미지 40장
│   │   ├── 000025.jpg
│   │   └── ...
│   ├── kitti_index.json.gz    # 이미지 크기, 원본 위치, 2D 정답 박스
│   └── preds/                 # 시연용 예측 폴더 batch02, bad (batch01은 seed가 생성, git 제외)
├── docs/                      # 설계 문서, 최종 보고서
├── slides/                    # 발표자료
├── export/                    # 내보낸 릴리스 (git 제외)
├── app.py
├── demo.py
├── manage.py
├── .env.example
└── requirements.txt
```

## Installation

| 항목 | 내용 |
|---|---|
| DBMS | PostgreSQL 16 (실습 서버 16.14, 내 PC 16.2) |
| 언어 | Python 3.12, JavaScript(브라우저) |
| 라이브러리 | Flask 3.1, psycopg 3.3, Pillow (`requirements.txt`) |
| 확인한 환경 | Windows 11, Ubuntu 22.04 (WSL) |

```bash
git clone https://github.com/taeyoung-03/LabelLock.git
cd LabelLock
conda create -n DB python=3.12 -y
conda activate DB
pip install -r requirements.txt pgserver
```

`pgserver`는 PostgreSQL을 따로 설치하지 않고 내 PC에서 실행할 때 필요합니다. 이미 있는 PostgreSQL을 쓴다면 빼도 됩니다.

`.env.example`을 `.env`로 복사합니다. 그대로 두면 내 PC에서 실행되고, 다른 데이터베이스를 쓰려면 `DATABASE_URL`을 바꿉니다.

```bash
cp .env.example .env
```

| 실행 방법 | `DATABASE_URL` |
|---|---|
| PostgreSQL을 따로 설치하지 않고 내 PC에서 실행 (기본값) | `local`. 데이터는 `~/.labellock_pg`에 저장됩니다. `pgserver`는 Windows, macOS, x86 리눅스의 Python 3.9~3.12에서만 설치됩니다. |
| 이미 있는 PostgreSQL 사용 | `postgresql://사용자:비밀번호@호스트:5432/데이터베이스` |

`pgserver`를 설치할 수 없는 환경(Jetson 같은 ARM 리눅스 등)에서는 위 설치 명령에서 `pgserver`를 빼고 PostgreSQL을 직접 설치합니다. Ubuntu에서는 다음과 같습니다.

```bash
sudo apt install -y postgresql
sudo -u postgres createuser "$USER"
sudo -u postgres createdb -O "$USER" labellock
echo 'DATABASE_URL=postgresql:///labellock?host=/var/run/postgresql' > .env
```

테이블은 전용 스키마 `labellock` 안에 만들므로 같은 데이터베이스의 다른 테이블과 섞이지 않습니다.

## Quick Start

### PostgreSQL이 있을 때 (실습 서버 등)

`psql`로 SQL 파일을 그대로 실행합니다. 주소의 `사용자`, `비밀번호`, `호스트`, `포트`, `데이터베이스`를 자신의 값으로 바꿉니다.

```bash
# 1. 스키마 생성 (테이블 10개, 제약조건, 트리거, 인덱스)
psql "postgresql://사용자:비밀번호@호스트:포트/데이터베이스" -f sql/schema.sql

# 2. 초기 데이터 입력 (사진 2,000장, 예측 박스 8,886개, 검수 이력 500건의 가상 데이터)
psql "postgresql://사용자:비밀번호@호스트:포트/데이터베이스" -f sql/seed.sql

# 3. 접속 정보 설정: .env의 DATABASE_URL을 위와 같은 주소로 바꿉니다.
cp .env.example .env

# 4. 프로그램 실행 후 http://127.0.0.1:60000 접속
python app.py
```

### PostgreSQL 없이 내 PC에서

`.env`를 그대로 두면(`DATABASE_URL=local`) `pgserver`가 내 PC에서 PostgreSQL을 실행합니다. `psql` 없이 같은 스키마와 같은 초기 데이터를 만듭니다.

```bash
cp .env.example .env          # 접속 정보 (기본값 local)
python manage.py init         # 스키마 생성 (sql/schema.sql 실행)
python manage.py seed         # 초기 데이터 입력 (sql/seed.sql과 같은 데이터)
python app.py                 # 프로그램 실행 후 http://127.0.0.1:60000 접속
```

처음부터 다시 하려면 `python manage.py init --reset`을 실행합니다. `labellock` 스키마의 데이터가 모두 지워집니다.

## Demo Scenarios

시연에서 보여 준 네 가지 상황을 다시 실행하는 방법입니다. 화면 시연은 브라우저 두 개(일반 창, 시크릿 창)를 띄우고, 명령은 `app.py`를 켠 터미널과 다른 터미널에서 실행합니다.

| 상황 | 화면에서 | 명령으로 |
|---|---|---|
| 정상 실행과 결과 검증 | 검수자로 [다음 샘플] → 박스 수정·추가·삭제 → [승인]. 관리자로 [릴리스]에서 `v1` 생성 | `python manage.py import --detector "yolo-det v8n-1" --dir data/preds/batch02`<br>`python manage.py release --name v1`<br>`python manage.py export --release v1 --out export/v1` |
| 동시 트랜잭션 | 두 브라우저에서 검수자A, 검수자B로 거의 동시에 [다음 샘플] → 서로 다른 사진 | `python demo.py claim` (동시 요청 20회), `python demo.py late` (늦은 저장 거부), `python demo.py deadlock` |
| 잘못된 입력 | 주소창에 `localhost:60000/samples?status=' OR 1=1 --` → 결과 없음 | `python manage.py import --detector "yolo-det v8n-1" --dir data/preds/bad` (거부, 건수 그대로)<br>`python demo.py bad-save` (범위 밖 좌표 → 전체 롤백) |
| 실행 중 중단과 롤백 | | `python manage.py release --name v2 --pause-before-commit` → "COMMIT 전 대기 중"에서 Ctrl+C → v2가 0건 |

전체를 한 번에 확인하려면 다음을 실행합니다. 항목마다 통과 여부를 출력하고, 사용한 샘플은 원래 상태로 되돌립니다.

```bash
python demo.py all
```

## Database Design

테이블 10개를 3NF 기준으로 설계했습니다. 전체 정의는 `sql/schema.sql`에 있습니다.

| 테이블 | 저장하는 내용 |
|---|---|
| `detector` | 예측을 만든 모델의 이름과 버전 |
| `object_class` | 물체 종류 (Car, Pedestrian, Cyclist) |
| `reviewer` | 관리자와 검수자 |
| `sample` | 이미지 한 장의 경로, 크기, 검수 상태, `version` |
| `prediction` | 모델이 예측한 박스 원본 |
| `label` | 사람이 검수하는 박스 |
| `assignment` | 샘플을 점유한 검수자와 기한 |
| `review_log` | 수정 전후 값을 포함한 검수 이력 |
| `release` | 릴리스 이름과 만든 사람 |
| `release_label` | 릴리스를 만든 시점의 라벨 값 |

- **예측과 라벨 분리**: 모델의 예측 원본은 `prediction`에 그대로 두고, 사람이 고친 값은 `label`에 저장해 모델이 틀린 부분을 비교할 수 있습니다.
- **NULL**: 사람이 새로 그린 박스는 예측 원본이 없으므로 `label.pred_id`가 NULL입니다. 승인·보류처럼 샘플 전체에 대한 이력은 `review_log.label_id`가 NULL입니다.
- **의도적인 중복 저장**: `sample.review_priority`는 배정 순서를 인덱스로 바로 찾기 위해, `release_label`의 좌표는 릴리스 시점의 값을 보존하기 위해 따로 저장합니다.
- **SQL 인젝션 방지**: 사용자가 입력한 값은 SQL 문자열에 붙이지 않고 매개변수로 전달합니다.

| 작업 | 격리 수준 | 동시성 처리 |
|---|---|---|
| 샘플 배정 | READ COMMITTED | `FOR UPDATE SKIP LOCKED`, 샘플마다 유효한 점유를 하나로 제한하는 부분 UNIQUE 인덱스 |
| 검수 저장 | READ COMMITTED | 점유 확인과 `version` 비교. 라벨, 이력, 상태를 한 트랜잭션으로 저장 |
| 보류 샘플 일괄 재검수 | READ COMMITTED | ID 순서로 잠가 교착을 예방하고, 교착이 나면 최대 3회 재시도 |
| 릴리스 생성 | REPEATABLE READ | 생성 도중 다른 샘플이 승인되어도 시작 시점의 승인 목록만 복사 |

대기 샘플에는 부분 인덱스(`idx_sample_queue`)를 두어 배정할 샘플을 전체 탐색과 정렬 없이 찾습니다. 샘플 약 2,000건에서 배정 질의는 약 0.6~0.7ms에서 0.02~0.03ms로 줄었습니다. 검색 질의는 조건에 맞는 샘플의 라벨 수를 모두 세므로 차이가 작습니다. 실행 계획은 `python demo.py index`로 확인할 수 있습니다.

## Folder Description

### labellock

업무 규칙과 데이터베이스 접근을 담당하는 클래스가 포함된 폴더입니다.

- `review.py`: `ReviewDesk`. 샘플 배정, 검수 저장, 만료된 점유 회수, 보류 샘플 일괄 재검수
- `dataset.py`: `DatasetManager`. 모델·클래스 등록, 예측 불러오기, 릴리스 생성과 내보내기
- `report.py`: `Reporter`. 샘플 검색, 클래스별 수정 비율과 검수자별 처리량 통계
- `db.py`: `Database`(연결, 스키마 생성)와 위 세 클래스의 공통 부모 `Service`
- `models.py`: `Box`(좌표 변환, IoU), `LabelChange`, `Claim`, 업무 오류
- `kitti.py`: `Kitti`. KITTI 이미지를 한 장씩 내려받기, 정답 박스와 비교
- `seed.py`: `Seeder`. 정답 박스를 틀어 가상 예측과 검수 이력 생성

`with conn.transaction():` 블록이 트랜잭션 범위이며, 블록 안에서 오류가 나면 전체가 롤백됩니다. 주석의 `FUNC-xx`, `QRY-xx`, `TEST-xx`는 설계할 때 함수·질의·테스트에 붙인 번호입니다.

### sql

- `schema.sql`  
  테이블 10개와 제약조건, 릴리스 변경을 막는 트리거, 인덱스를 만드는 파일입니다. 빈 DB에서 그대로 실행할 수 있고, `manage.py init`도 이 파일을 실행합니다.

- `seed.sql`  
  `manage.py seed`가 넣는 초기 데이터를 SQL로 옮긴 파일입니다. 모두 가상 데이터이며, `schema.sql` 다음에 실행합니다.

### static, templates

웹 화면 파일이 포함된 폴더입니다.

- `editor.js`: `BoxEditor`. 이미지 위에 박스를 그리고 고치는 편집기입니다. 검수 화면과 단독 라벨링 화면이 함께 사용합니다.
- `page.js`: 편집기와 서버 API 연결

### data

- `kitti/`  
  예제 이미지가 저장되는 폴더입니다. 먼저 검수하게 될 이미지 40장이 들어 있고, 나머지는 화면에서 열 때 KITTI 서버에서 한 장씩 내려받습니다.

- `kitti_index.json.gz`  
  KITTI 학습 이미지 2,600장의 크기, 원본 zip 안에서의 위치, 2D 정답 박스(Car, Pedestrian, Cyclist)를 저장한 파일입니다. 12GB인 원본 zip을 모두 받지 않고 필요한 이미지만 받는 데 사용합니다.

- `preds/`  
  YOLO 형식의 예측 폴더입니다. `batch02`는 직접 불러와 볼 정상 예제, `bad`는 신뢰도 1.5가 섞인 오류 예제로 저장소에 포함되어 있습니다. 초기 데이터에 해당하는 `batch01`은 `manage.py seed`가 만들며 저장소에는 올리지 않습니다.

### docs

| 파일 | 내용 |
|---|---|
| `LabelLock_user-scenario.md` | 사용자 시나리오, 시스템 구조, 트랜잭션과 인덱스, UML 다이어그램 |
| `LabelLock_erd.pdf` | ERD |
| `LabelLock_spec.xlsx` | 요구사항, 기능, 함수, 질의, 테스트 명세와 결과 |
| `LabelLock_report.tex`, `LabelLock_report.pdf` | 최종 보고서. XeLaTeX로 컴파일하며, 그림(`LabelLock_erd.pdf`, `demo_*.png`)은 같은 폴더에 있습니다. |

### slides

| 파일 | 내용 |
|---|---|
| `LabelLock_slides.pdf` | 발표자료 |
| `LabelLock_slides.pptx` | 발표자료 원본 |

## Python Scripts

### app.py

웹 서버를 실행하는 코드입니다. 1분마다 기한이 지난 점유를 회수하는 작업도 함께 실행합니다.

```bash
python app.py
```

| 주소 | 기능 | 역할 |
|---|---|---|
| `/` | 사용자 선택 | 모두 |
| `/review` | 샘플 배정, 박스 수정·추가·삭제, 승인·보류 | 검수자 |
| `/samples` | 샘플 검색, 검수 이력, 보류 샘플 일괄 재검수(관리자) | 검수자, 관리자 |
| `/stats` | 클래스별 수정 비율, 검수자별 하루 처리량 | 관리자 |
| `/releases` | 릴리스 생성과 목록 | 관리자 |
| `/label` | 단독 라벨링. KITTI 이미지 한 장에 박스를 치고 YOLO 형식과 픽셀 좌표를 받음 (DB에 저장하지 않음) | 모두 |

편집기 조작

| 조작 | 동작 |
|---|---|
| 빈 곳 드래그 | 새 박스 (다른 박스 위에서는 Shift + 드래그) |
| 박스 드래그, 흰 점 드래그 | 이동, 크기 조절 |
| `1` `2` `3` | 클래스 변경 (Car, Pedestrian, Cyclist) |
| `Delete`, `Ctrl+Z` | 삭제, 되돌리기 |
| 휠, 오른쪽 드래그 | 확대·축소, 화면 이동 |

### manage.py

데이터베이스와 데이터셋을 관리하는 명령입니다.

| 명령 | 하는 일 |
|---|---|
| `init` | 스키마 생성. `--reset`이면 지우고 다시 생성 |
| `seed` | 예제 데이터 입력. `--samples`, `--reviewed`, `--images`로 수량 조절 |
| `add-detector`, `add-class` | 모델, 클래스 등록 |
| `import` | 예측 폴더 불러오기. 한 줄이라도 잘못되면 전체 취소 |
| `release` | 승인된 라벨로 릴리스 생성. `--pause-before-commit`이면 COMMIT 직전에 멈춤 (중단 시험용) |
| `export` | 릴리스를 `images/`, `labels/`, `data.yaml`로 내보내기. `--fetch`면 없는 이미지도 내려받음 |
| `expire` | 만료된 점유를 바로 회수 |

불러올 예측 폴더의 형식은 다음과 같습니다.

- `labels/*.txt`: 한 줄에 `class cx cy w h confidence` (0~1로 정규화, 공백 구분)
- `images.csv`: `file_path,width,height` (`data/` 기준 경로). 없으면 `images/` 폴더의 이미지를 읽으며, 이때 예측 폴더는 `data/` 아래에 있어야 합니다.

### demo.py

예외 상황을 실제 데이터베이스에서 일으켜 확인하는 코드입니다. 항목마다 통과 여부를 출력하고, 사용한 샘플은 대기 상태로 되돌립니다.

| 명령 | 확인하는 것 |
|---|---|
| `claim` | 두 검수자의 동시 배정 |
| `late` | 점유 만료 후 늦은 저장 거부 |
| `bad-save` | 잘못된 좌표 저장 시 전체 롤백 |
| `bad-import` | 잘못된 예측 폴더 거부 |
| `crash` | 릴리스 생성 중 강제 종료, 릴리스 수정·삭제 거부 |
| `deadlock` | 교착 예방과 재시도 |
| `index` | 인덱스 전후 실행 계획 비교 |
| `all` | 전부 실행 |

```bash
python demo.py all
```

## Notice

예제의 예측과 검수 이력은 실제 모델의 결과가 아니라, KITTI 정답 박스를 일부러 틀어 만든 가상 데이터입니다.

`data/`의 이미지와 정답 박스는 [KITTI Object Detection Benchmark](https://www.cvlibs.net/datasets/kitti/)에서 가져왔으며 [CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/) 라이선스를 따릅니다. 이미지는 PNG에서 JPEG로, 박스는 0~1 좌표로 바꾸었습니다.

로그인 기능은 없으며 화면에서 사용자를 선택합니다. 외부에 공개된 서버에서 그대로 운영하는 용도가 아닙니다.  
저장소에는 실제 접속 정보나 비밀번호가 포함되어 있지 않습니다.
