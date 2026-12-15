# LabelLock: Detection Label Review and Dataset Release

본 저장소는 비전 모델이 예측한 2D 박스를 사람이 검수하고, 승인된 라벨만 묶어 변경되지 않는 학습 데이터셋(릴리스)으로 내보내는 코드입니다.  
웹 화면에서 박스를 고치고, 라벨·검수 이력·릴리스는 PostgreSQL에 저장합니다. 예제 데이터로는 KITTI Object Detection의 이미지와 2D 라벨을 사용합니다.

여러 사람이 함께 라벨을 고칠 때 생기는 세 가지 문제를 데이터베이스에서 막습니다.

1. **중복 작업**: 샘플 하나는 한 검수자만 점유합니다. 동시에 요청해도 `FOR UPDATE SKIP LOCKED`로 서로 다른 샘플을 받습니다.
2. **늦은 저장**: 점유가 만료되어 다른 사람에게 넘어간 샘플은 `version` 비교로 저장을 거부합니다.
3. **학습 데이터 변경**: 릴리스는 만든 시점의 라벨을 복사해 고정하며, 트리거로 수정과 삭제를 막습니다.

데이터는 `예측 불러오기 → 샘플 배정 → 검수·저장 → 릴리스 생성 → YOLO 형식 내보내기` 순서로 흐릅니다.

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
│   └── schema.sql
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
│   └── preds/                 # 가상 예측 (seed가 생성, git 제외)
├── export/                    # 내보낸 릴리스 (git 제외)
├── app.py
├── demo.py
├── manage.py
├── .env.example
└── requirements.txt
```

## Installation

개발·검증 환경은 Windows 11, Python 3.12, PostgreSQL 16입니다.

```bash
git clone https://github.com/taeyoung-03/LabelLock.git
cd LabelLock
pip install -r requirements.txt
```

`.env.example`을 `.env`로 복사하고 `DATABASE_URL`을 정합니다.

```bash
cp .env.example .env
```

| 실행 방법 | `DATABASE_URL` |
|---|---|
| PostgreSQL을 따로 설치하지 않고 내 PC에서 실행 (기본값) | `local`. `pip install pgserver`가 추가로 필요하며, 데이터는 `~/.labellock_pg`에 저장됩니다. |
| 이미 있는 PostgreSQL 사용 | `postgresql://사용자:비밀번호@호스트:5432/데이터베이스` |

테이블은 전용 스키마 `labellock` 안에 만들므로 같은 데이터베이스의 다른 테이블과 섞이지 않습니다.

## Quick Start

```bash
# 1. 스키마 생성
python manage.py init

# 2. 예제 데이터 입력 (샘플 2,000건, 예측 박스 8,886건, 검수 이력 500건)
python manage.py seed

# 3. 웹 서버 실행 후 http://127.0.0.1:60000 접속
python app.py

# 4. 예측 폴더 추가로 불러오기
python manage.py import --detector "yolo-det v8n-1" --dir data/preds/batch02

# 5. 승인된 라벨로 릴리스를 만들고 내보내기
python manage.py release --name v1
python manage.py export --release v1 --out export/v1

# 6. (선택) 동시 요청, 롤백, 교착, 인덱스 동작 확인
python demo.py all
```

처음부터 다시 하려면 `python manage.py init --reset`을 실행합니다. `labellock` 스키마의 데이터가 모두 지워집니다.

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
  테이블 10개와 제약조건, 릴리스 변경을 막는 트리거, 인덱스를 만드는 파일입니다. `manage.py init`이 실행합니다.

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
  `manage.py seed`가 만드는 예측 폴더입니다. 저장소에는 올리지 않습니다. `batch01`은 자동으로 불러오고, `batch02`는 직접 불러와 볼 정상 예제, `bad`는 신뢰도 1.5가 섞인 오류 예제입니다.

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
