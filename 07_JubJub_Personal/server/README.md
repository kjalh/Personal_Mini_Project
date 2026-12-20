# API 서버와 로봇 연결

[줍줍 홈](../README.md) · [문서 목록](../docs/README.md)

FastAPI가 공원·로봇·순찰 이력을 PostgreSQL에 저장하고, 연결된 로봇에 명령을 전달합니다. 로봇 연결을 프로세스 메모리에서 관리하므로 시연 서버는 **워커 하나**로 실행합니다.

## 어디서부터 확인할까

| 확인할 내용 | 문서 또는 경로 |
|---|---|
| 계정 승인과 할당 | [인증](AUTH.md) · [관리자](ADMIN.md) · [로봇 배정](ROBOT_ASSIGNMENTS.md) |
| 공원 및 순찰 정보 | [공원 경계 데이터](data/README.md) · [순찰 설정](PATROL.md) · [지난 경로](PATROL_PATHS.md) |
| 로봇 접속과 명령 | `/ws/robots` · [메시지 규격](ROBOT_PROTOCOL_API.md) |
| 실시간 경로 | `/ws/robots/{robot_id}/live-path` |
| 모니터링 영상 | `/ws/robots/{robot_id}/debug-frame` |

로그인이 성공해도 로봇 상태, 경로, 카메라는 각각 따로 확인해야 합니다. [라우터](app/routers/robot_protocol.py)에서 연결을, [서비스](app/services/robot_protocol.py)에서 메시지 처리와 기록을 확인합니다. 실물이 없다면 [시뮬레이터](../robot/simulator/README.md)로 접속부터 시험할 수 있습니다.

## 처음 실행하기

Python 3.11 이상이 필요해요. 명령은 모두 `server/` 폴더에서 실행해요.

```bash
cd server
python -m venv .venv
```

가상환경을 켜요. 터미널을 새로 열 때마다 다시 켜야 해요.

```bash
# Windows (Git Bash)
source .venv/Scripts/activate
# Windows (PowerShell)
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate
```

패키지를 설치하고 `.env`를 만들어요.

```bash
pip install -r requirements-dev.txt
cp .env.example .env
```

`.env`의 `DATABASE_URL`에 Supabase 연결 문자열을 넣어요. 개인별로 허가받은 연결 정보를 사용하고 실제 값은 커밋하지 않습니다. 아래 [DB 연결](#db-연결-supabase)을 참고해 주세요.

서버를 켜요.

```bash
uvicorn app.main:app --reload --host 0.0.0.0
```

- API 문서(Swagger): http://localhost:8000/docs
- 상태 확인: http://localhost:8000/health → `{"status":"ok","db":"ok"}`가 나오면 DB까지 연결된 거예요.
- `--host 0.0.0.0`을 붙여야 같은 Wi-Fi의 휴대폰(Expo Go)에서 `http://<내 PC IP>:8000`으로 부를 수 있어요.

앱과 연결하려면 `app/.env`에 `EXPO_PUBLIC_API_URL=http://<내 PC IP>:8000`을 넣어요. 비워 두면 앱은 목업 데이터를 써요.

## DB 연결 (Supabase)

Supabase 대시보드 > 프로젝트 > **Connect** 버튼에서 연결 문자열을 복사해요. `postgresql://`로 시작하는 주소를 그대로 붙여 넣으면 서버가 알아서 psycopg 드라이버 주소로 바꿔요.

| 방식 | 포트 | 언제 쓰나 |
|---|---|---|
| Direct connection | 5432 | IPv6 네트워크에서만 돼요. 집·학원 Wi-Fi는 대부분 IPv4라 안 될 수 있어요 |
| **Session pooler** (권장) | 5432 | IPv4에서도 돼요. 개발·시연 기본값 |
| Transaction pooler | 6543 | 연결이 아주 많을 때. 서버에서 prepared statement를 꺼 둬서 이것도 동작해요 |

`/health`가 503 `db_unavailable`을 돌려주면 다음을 확인해 주세요.

1. 주소와 비밀번호. 비밀번호에 특수문자가 있으면 URL 인코딩이 필요해요 (예: `@` → `%40`).
2. Direct로 안 되면 Session pooler 주소로 바꿔 보기.
3. 학교·회사 네트워크가 5432/6543 포트를 막는지 확인. 휴대폰 핫스팟으로 바꿔 보면 빨리 알 수 있어요.

Supabase는 DB로만 써요. Supabase Auth와 자동 REST API는 쓰지 않고, 로그인은 이 서버의 JWT로 해요(KAN-88).

## 폴더 구조

```
server/
├─ app/
│  ├─ main.py        앱 생성, CORS, 라우터 등록
│  ├─ core/          설정(config), DB 연결(db), 에러 형식(errors)
│  ├─ routers/       URL과 요청·응답만 담당 (얇게)
│  ├─ schemas/       Pydantic 요청·응답 모양
│  ├─ services/      실제 로직 (DB 조회, 로봇 명령, 판단)
│  └─ models/        SQLAlchemy 테이블 정의
├─ alembic/          DB 마이그레이션
├─ tests/            pytest
├─ requirements.txt  서버 패키지 (버전 고정)
└─ requirements-dev.txt  + ruff, pytest
```

## API 추가하는 순서

`GET /health`가 이 순서대로 짜여 있어요. 그대로 따라 하면 돼요.

1. `schemas/<자원>.py`: 요청·응답 Pydantic 모델
2. `models/<자원>.py`: 테이블이 필요하면 SQLAlchemy 모델을 만들고 `models/__init__.py`에서 import
3. `services/<자원>.py`: 로직. 에러는 `raise AppError(404, "순찰 지점을 찾을 수 없어요", code="point_not_found")`
4. `routers/<자원>.py`: `APIRouter`를 만들고 `main.py`에서 `app.include_router(...)`
5. `tests/test_<자원>.py`: 테스트

## 에러 응답 형식

모든 에러는 같은 모양이에요. 앱의 `ApiError`가 `status`·`message`·`code`를 읽어요.

```json
{ "status": 404, "message": "순찰 지점을 찾을 수 없어요", "code": "point_not_found" }
```

입력값 검사 실패(422)는 `details`에 `[{ "field": "body.name", "reason": "..." }]`가 붙어요. 예상 못 한 에러는 500 `internal_error`로 내려가고, 자세한 내용은 서버 로그에만 남아요.

## DB 마이그레이션 (Alembic)

로그인·회원가입 API와 시드 계정 실행 방법은 [AUTH.md](AUTH.md)를 참고해 주세요.
서울 공원 검색 API·경계 데이터 적재와 프론트 연결 안내는 [PARKS.md](PARKS.md)에 있어요.

테이블은 Supabase 대시보드에서 직접 바꾸지 않고 Alembic으로만 바꿔요.

```bash
alembic revision --autogenerate -m "points 테이블 추가"   # models 변경을 보고 파일 생성
alembic upgrade head                                     # DB에 적용
alembic downgrade -1                                     # 하나 되돌리기
```

생성된 `alembic/versions/` 파일은 꼭 열어서 확인하고 커밋해요. DB를 같이 쓰기 때문에 `upgrade`는 팀에 알리고 실행해요.

기본 분리수거장은 활성 `routes.default_station_id`에서만 조회해요. `station_selections` 및 `PUT /robots/{robot_id}/default-station`은 0014에서 제거했어요. 선택 변경은 `PUT /route` 또는 `PUT /routes` 요청에 `defaultStationId`를 함께 보내요. 경로 저장 전에는 선택값이 null이며, 등록된 장소는 `GET /stations`로 조회해요. `GET /station?robotId=...`도 해당 활성 경로의 장소를 반환해요. 0014는 기존 선택 중 활성 경로와 다른 값이 있으면 중단하므로, 해당 선택을 경로에 반영한 뒤 재실행해 주세요.

## 린트 · 포맷 · 테스트

```bash
ruff check --fix .   # 린트 (import 정렬 포함)
ruff format .        # 포맷
pytest               # 테스트 (실제 DB 없이 돌아가요)
```

VS Code에 Ruff 확장을 설치하면 저장할 때 자동으로 포맷돼요.

## 환경 변수

모든 설정은 `.env`에서 읽어요 (`app/core/config.py`). 코드에 주소·키를 직접 쓰지 않아요.

`--reload`는 `.py` 파일만 지켜봐요. `.env`를 고친 뒤에는 서버를 껐다 켜야(Ctrl+C 후 다시 실행) 새 값이 적용돼요.

| 이름 | 설명 |
|---|---|
| `DATABASE_URL` | Supabase 연결 문자열 (필수) |
| `CORS_ORIGIN_REGEX` | 호출을 허용할 웹 주소. 기본값은 localhost와 사설 IP(같은 Wi-Fi) |
| `JWT_SECRET` | 로그인 토큰 서명 키 |
| `ROBOT_BRIDGE_URL` | 로봇 rosbridge 주소 (`ws://<로봇 IP>:9090`) |
| `USE_SIMULATOR` | `true`면 실제 로봇 없이 시뮬레이터 사용 |
| `PHOTO_DIR` | 사진 저장 폴더 (git에 안 올라가요) |
| `LLM_API_KEY`, `LLM_MODEL` | 운영 에이전트 LLM |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Langfuse 추적 (토큰·비용·걸린 시간). 비워 두면 추적 안 함 |

새 설정이 필요하면 `config.py`의 `Settings`와 `.env.example`에 같이 추가해요.

## 의존성 바꾸기

`requirements.txt`는 버전을 고정해요. 패키지를 추가하면 `pip install <패키지>==<버전>` 후 파일에 한 줄 추가하고, PR에 적어 주세요.
## R2 사진 저장 연동

비공개 사진 업로드·임시 조회 API와 연결 확인 방법은 [R2.md](R2.md)를 참고해 주세요.

## 로봇 통신과 순찰 제어

DB 0015의 상태·기록을 사용하는 API, 로봇 토큰 발급, WebSocket 메시지와 실행 설정은 [ROBOT_PROTOCOL_API.md](ROBOT_PROTOCOL_API.md)를 참고해요. 연결을 메모리에서 관리하므로 서버 worker는 한 개로 실행해요.

## SLAM 지도 금지구역 (keepout)

로봇이 SLAM 지도를 올리면 서버가 책상·의자 다리 점을 묶어 금지구역 후보를 만들어요. 관리자가 적용하면 로봇이 Nav2를 켜기 전에 받아 써요. 계산은 `services/map_keepout.py`(LLM 없음), 설계는 `members/han-hyewon/map-keepout-design.md`예요. DB `20261211_0021`이 필요해요.

| 누가 | 메서드 | 경로 | 내용 |
|---|---|---|---|
| 로봇 | PUT | `/robot/slam-map` | `map.yaml` 값 + `map.pgm`(base64) 올리기 → 자동 후보(proposed) |
| 로봇 | GET | `/robot/keepout` | 적용된 금지구역: `yaml`(keepout.yaml 내용) + `pgm`(keepout.pgm base64) |
| 관리자 | GET | `/robots/{robot_id}/slam-map` | 최근 지도와 금지구역 목록, 가장 최근 검토 상태(`review`) |
| 관리자 | GET | `/robots/{robot_id}/slam-maps/{map_id}/preview.png?keepoutId=` | 지도 위에 금지구역을 겹친 그림 |
| 관리자 | POST | `/robots/{robot_id}/keepouts/{keepout_id}/apply` | 적용 (`{"rects": [...]}`를 주면 고친 사각형으로) |
| 관리자 | POST | `/robots/{robot_id}/keepouts/{keepout_id}/dismiss` | 무시 |
| 관리자 | POST | `/robots/{robot_id}/keepouts/{keepout_id}/review` | 에이전트 다시 검토 (202, `runId`) |

로봇 API는 WebSocket과 같은 `X-Robot-Id` + `Authorization: Bearer <로봇 토큰>`으로 인증해요.

LLM이 설정돼 있으면 지도를 올린 뒤 금지구역 검토 에이전트(`agent/keepout_reviewer.py`)가 뒤에서 후보를 검토해요. 로봇보다 좁은 틈을 열거나 잡음 후보를 뺀 제안(source `agent`)과 설명(`summary`)을 새로 만들고, 실행은 판단 로그(kind `keepout`)에 남아요. 실험은 `python -m pytest scripts/keepout_experiment.py -p no:cacheprovider -q -s` (메모리 DB, 실제 LLM)예요.

시연(로봇·공용 DB 없이): `python scripts/keepout_demo.py setup`으로 로컬 SQLite 시연 DB(`server/.keepout-demo/`)를 만들고, 그 DB로 서버·웹을 켠 뒤 `python scripts/keepout_demo.py upload`로 로봇 대신 room_04 지도를 올려요. 자세한 순서는 스크립트 맨 위 설명에 있어요.
