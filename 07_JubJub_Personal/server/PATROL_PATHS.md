# 지난 순찰 경로

서버는 working/returning 상태의 순찰 위치를 메모리에 모으고 종료 결과와 같은 트랜잭션으로 `patrol_paths`에 저장합니다. 정상 종료·관리자 중지·오류 중단·idle hello 재접속 정리에 적용됩니다. 오프라인 전환만으로는 버퍼를 지우지 않습니다.

## 적용

서버 코드 배포 시 `server/`에서 가상환경을 활성화하고 `alembic upgrade head`를 실행합니다. 새 revision은 `20261204_0019`이며 기존 순찰 데이터는 변경하지 않습니다. 이후 API 서버를 재시작합니다.

- `PATROL_PATH_MIN_STEP_M=0.5`: 직전 저장 점에서 최소 이동 거리 (SLAM 미터).
- `PATROL_PATH_MAX_POINTS=5000`: 순찰당 점 개수 상한. 상한 이후 점은 생략하므로 거리는 저장된 점 기준입니다.
- uvicorn 프로세스는 **하나**로 실행합니다. 여러 워커 간 버퍼 공유는 지원하지 않습니다.
- 서버 재시작 시 진행 중인 순찰 버퍼가 사라집니다. 재시작 이후 받은 위치만 남을 수 있으며, 남은 위치가 없으면 빈 경로입니다.

## 앱 연동

두 API 모두 관리자 Bearer 인증과 승인된 본인 공원 범위를 적용합니다.

- `GET /patrols?date=2026-12-04`: 시작 시각 기준 한국 날짜별 목록, 최신순. 진행 중은 `running`, 미시작은 `missed`이며 경로가 없으면 `hasPath: false`, `distanceM: 0`입니다. 큰 points JSON은 목록에서 조회하지 않습니다.
- `GET /patrols/{taskId}/path`: 실제 경로 points와 탐지·오류 마커. x/y와 당시 위경도를 함께 반환합니다. 좌표 키는 `latitude`/`longitude`, 시간은 UTC입니다. 앵커가 없는 경로 점의 위경도는 null입니다.
- 미래 날짜: 400 `patrol_date_in_future`.
- 없거나 다른 공원의 순찰: 404 `patrol_not_found`.
- 경로가 없거나 진행 중인 순찰: 200과 `points: []`.

앱의 지난 순찰 화면은 별도 구현입니다. 전체 계약은 루트 `patrol-path-handoff.md`와 서버 `/docs`의 patrol-history를 참고하세요.
