# JubJub 세션 인수인계서 (2026-12-12)

> **다른 PC의 새 Antigravity/AI 세션에서 그대로 이어가려면**, 새 대화를 열고 아래 한 줄을 입력하면 됩니다:
> ```text
> members/hur-wan/docs/handover-20261212/00-SESSION-HANDOVER.md 와 01-HISTORY-AND-STUDY-MAP.md 를 먼저 읽고, 3장부터 체득 모드로 이어가자.
> ```

---

## 1. AI 협업 규칙 (반드시 준수)

`members/hur-wan/AGENTS.md` 규칙과 사용자가 확정한 학습/작업 방식을 그대로 따릅니다.

1. **모드 분리 (`체득 모드` vs `속도 모드`)**
   - **현재 기본 모드: `체득 모드`** (사용자가 실기 급패치를 요청할 때만 `속도 모드`로 전환).
   - `체득 모드`에서는 AI가 길게 한 번에 쏟아내지 않고 **한 턴에 딱 1가지 개념·함수만** 다룹니다.
   - 복잡한 코드(`3×5×4`)는 **정상 경로(`1×1×1`) 뼈대부터** 보여준 뒤, 예외 `if`를 하나씩 덧붙여 설명합니다.
   - 설명 후에는 **짧은 확인 질문 1~2개**를 던져 사용자가 본인 말로 되돌려 말하며 체득하도록 돕습니다.
   - 사용자가 이해·납득하기 전에는 임의로 새 코드를 작성하거나 다음 단계로 넘어가지 않습니다.
2. **표현 & 보고 선호**
   - 간결한 한국어, 추상적 설명보다 **실제 파일 경로·줄 번호·명령어·코드 구현** 중심으로 설명.
   - 순찰 영상 이벤트는 `#1/#2` 번호가 아니라 **영상 기준 타임스탬프(`00:22`, `02:35`)**로 지칭.
   - 영어 코드가 길어 눈이 피로할 때는 **핵심 15줄만 발췌 + 한글 흐름표**로 먼저 보여주기.
3. **로봇 안전 규칙**
   - 사용자 명시 지시 없이 순찰 시작, Nav2 이동, 로봇팔 구동 명령 절대 금지.
   - Jetson에서 `jubjub_navigation`과 `jubjub_client`를 함께 재시작할 때는 반드시 순차 재시작(`jubjub_navigation` → 약 14초 대기 → `jubjub_client`).

---

## 2. 현재 프로젝트 스냅샷 (2026-12-12 기준)

### 브랜치 & 태그 상태
- **원격 저장소**: `https://github.com/hurwan0629/jubjub`
- **메인 작업 브랜치**: `hurwan0629`
  - **`r8`** (`357355206`, 태그 `robot/v2-20261211-r8-margin20-graspz`): **현재 Jetson(`192.168.0.234`)에 배포·실기 검증 완료(순찰 #162)**.
  - **`r9`** (`8697ff992`, 태그 `robot/v2-20261212-r9-confirm-batt`): PC 최신 기본판 (`MIN_DRIVE_VOLTAGE 10.0→9.8V`, Stage 3 `conf>=0.40` + `material` 변경 허용 및 높은 `conf` 쪽 유지). 단위 테스트 **54/54 OK**.
- **실험 브랜치**: `exp/r9b-far-confirm-fallback`
  - **`r9b`** (`fc36638cd`, 태그 `robot/v2-20261212-r9b-far-fallback`): `r9` 위에서 분기. `59°` 정반사로 Stage 3가 0탐지 타임아웃 시 Stage 2(`47°`) 정지 관측(`conf>=0.60`, `0.18~0.30m`) `odom` 좌표로 폴백 집기(stale `47°` bbox로 `grasp_surface` 미호출, 캐시된 `pending_tracks`엔 비활성). 단위 테스트 **56/56 OK**.

### 폴더 지도 (현역 vs 보관함)
- **현역 로봇 코드 (유일하게 볼 곳)**: `members/hur-wan/robot/jubjub_client_v2/src/jubjub_robot/`
  - `jubjub_robot/` (Python 18개), `config/` (Nav2/TEB/LiDAR), `launch/`, `test/`
- **팀 연동 서버·앱**: 로컬 별도 폴더 `parkkeeper-jupjup-team-test/` (`server/`, `app/`)
- **Jetson (`ubuntu@192.168.0.234`)**:
  - `/home/ubuntu/jubjub_client_v2` (실행 중, `r8`)
  - `/home/ubuntu/jubjub_client` (구 v1 백업 — 추후 정리 예정)
- **실기 로그·영상 (이전 PC OneDrive)**: `OneDrive/Documents/ChatGPT/줍줍/bags/` (`report_155` ~ `report_162`), `robot_debug_hub/`
- **과거 스냅샷 (안 열어도 됨)**: `members/hur-wan/robot/` 내 나머지 폴더(`jubjub_client`, `func_jubjub`, `20261203_*`, `deployment_history`, `tmp`, `ubuntu` 등)

### 외부 연동 현황
- **Atlassian Teamwork Graph CLI (`twg`)**: 이전 PC에서 `kdt-3team-finalterm.atlassian.net` (`hurwan0629@gmail.com`) OAuth 인증 완료. 다른 PC에서 Jira 조회가 필요하면 해당 PC에도 `twg` 설치/로그인 필요.

---

## 3. 코드 리딩(체득 모드) 현재 진도

| 챕터 | 내용 | 상태 |
|---|---|---|
| **1장** | `main.py` 부품 5개 조립 + 5개 비동기 루프(`spin_ros`, `server_adapter`, `command_loop`, `status_loop`, `motion_safety`), `FIRST_COMPLETED`, `finally` 종료, `jubjub_robot.launch.py` 프로세스/respawn, `lidar_watchdog` | ✅ **완료** |
| **2장** | `ready()` vs `motion_block_reason()`, `check_motion()` → `_move_once()` 이벤트 전파(`pause_event`/`stop_event`/`user_pause_event`), `map` vs `odom` 좌표계 및 `_distance_to()` 폴백 | ✅ **완료** |
| **3장** | **다음 시작점!** 서버 명령 5종(`start/stop/resume/return/pose_reset`) & 상태 머신 (`jubjub_manager.py` `L362-L680`, `handle_command()`부터 1개씩!) | 🔜 **예정** |
| **4장** | 순찰 주행 & Pause/복구 래퍼 (`run_patrol → _visit_point → _move_until_target → _move_once`) | ⬜ 대기 |
| **5장** | 수거 파이프라인 Stage 1~3 (`_select_target`, `pending_tracks`, `_approach_and_pick`, `_confirm_for_pick`, `_observe_target`) | ⬜ 대기 |
| **6장** | 수거 파이프라인 Stage 4 (`handle_detection`, `grasp_surface.py`, `pick_executor.py`, `_pick_visual_status`, `_side_retry_target`) | ⬜ 대기 |

---

## 4. 앞으로 남은 프로젝트 할 일 리스트

1. **코드 리딩(3~6장) 완료** + 리팩터링 후보 정리 (`jubjub_manager.py` 1,900줄 분리 포인트 파악)
2. **복귀 후 쓰레기통 분리배출 로직 구현**
3. **영상 송출 등 서버·팀원 협의 기능 확인**
   - 현재 `parkkeeper-jupjup-team-test/server`에는 실시간 영상 스트리밍 엔드포인트가 없음(사진 업로드 `photos.py`와 `live-path`만 존재). Jira(`kdt-3team-finalterm.atlassian.net`) 및 팀원과 스펙 확인 필요.
4. **로봇 켤 때 실기 작업**
   - Jetson의 구 `jubjub_client`, 백업 파일들, `debug_hub` 정리
   - `r9` (및 필요 시 `r9b` 실험안) Jetson 배포 및 순찰 테스트
   - 원하면 `OBSERVE_PULSES` `54~55°` 카메라 하단 잘림 여부 실측 확인
