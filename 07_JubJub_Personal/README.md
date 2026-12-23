<img src="app/assets/icons/bot-brand.svg" width="64" alt="줍줍 로봇">

# JubJub · 공원지킴이 줍줍

관리자가 지도에 순찰 경로를 지정하면 **줍줍이 쓰레기를 찾아 집고, 복귀한 뒤 종류별 상자에 배출합니다.** 관리자는 앱에서 로봇 카메라와 이동 경로를 함께 보고 수거 기록을 확인할 수 있습니다.

| [01 · 개인 개발](#direct-drop) | [02 · 팀 프로젝트](#team-project) |
| --- | --- |
| **직접 배출** — 집은 쓰레기를 그대로 운반해 상자에 투하 | **바구니 수납** — 순찰 중 수거한 쓰레기를 복귀 후 분리배출 |
| [실물 시연 기록](#field-demo) · 마커 인식과 위치 보정 | [팀 시연 영상](#team-demo) · [팀원별 역할](#team-roles) |

---

<a id="direct-drop"></a>

## 01 · 개인 개발 — 직접 배출 (Direct Drop)


팀 프로젝트에서 저는 SLAM 지도 기반 순찰 주행과 실시간 카메라 영상 전송을 담당했습니다. 이후 **쓰레기를 집은 로봇이 집게를 놓지 않고 배출 상자까지 운반한 뒤, 상자 위에서 집게를 여는 방식**을 추가했습니다.

| 단계 | 기존 팀 프로젝트 | 개인 추가 개발 |
| --- | --- | --- |
| 수거 | 집은 쓰레기를 차체 바구니에 수납 | 집게에 물체를 잡은 채 복귀 시작 |
| 복귀 | 바구니에 담긴 쓰레기를 운반 | 집게를 닫은 상태로 배출 상자에 접근 |
| 배출 | 바구니에서 다시 집어 종류별 상자에 배출 | 해당 종류의 ArUco 마커로 투하 위치를 계산해 바로 배출 |

<a id="field-demo"></a>

### 실물 시연 · 2026년 12월 22일

관리자가 앱에서 경로를 지정한 뒤에는 로봇이나 로봇팔을 수동으로 조작하지 않았습니다. 실내에서 촬영한 한 차례의 연속 시연에서 다음 동작을 확인했습니다.

| 촬영 구간 | 관찰한 동작 |
| --- | --- |
| 00:13–00:25 | 바닥의 포장지를 집게로 잡아 들어 올렸습니다. |
| 00:25–00:43 | 포장지를 잡은 상태로 회전해 배출 상자 쪽으로 이동했습니다. |
| 00:43–01:08 | 마커가 붙은 상자에 접근해 집게를 상자 위로 옮겼습니다. |
| 01:09–01:15 | 집게가 열리면서 포장지가 떨어졌고, 팔이 물러난 뒤에도 포장지가 상자 안에 남아 있었습니다. |

위 시간은 개인 촬영본 기준입니다. 아래 팀 시연 영상과는 별개이며, 한 차례의 성공만으로 반복 성공률이나 다른 종류의 쓰레기에 대한 성능을 판단할 수 없습니다.

<details>
<summary><strong>마커가 보이지 않을 때의 처리와 동작 흐름도 보기</strong></summary>

### 상자에 가까워져 마커가 보이지 않을 때

상자에 접근하면 낮게 붙인 마커가 카메라 시야에서 벗어나거나 집게에 든 물체에 가려질 수 있습니다. 직접 배출 모드에서는 **고정된 상자 좌표로 대체하지 않습니다.** 마지막으로 확인한 마커 위치와 그 뒤의 차체 이동량을 함께 사용할 수 있을 때만 이전 관측을 보정합니다.

```mermaid
flowchart TD
    A[쓰레기를 잡은 채 복귀] --> B[해당 종류의 마커 탐색]
    B --> C{현재 관측 또는 이전 관측 보정으로 위치 확보?}
    C -->|아니요| D{후진 공간과 재시도 여유가 있는가?}
    D -->|예| E[10cm 후진 후 재탐색]
    E --> B
    D -->|아니요| F[배출 중단]
    C -->|예| G{팔이 닿는 위치인가?}
    G -->|아니요| H[허용 범위 안에서 차체 위치 조정]
    H -->|조정 성공| B
    H -->|조정 불가| F
    G -->|예| I[역기구학으로 팔 자세 계산]
    I -->|자세 확보| J[상자 위에서 집게 열기]
    I -->|자세 확보 실패| F
    J --> K[배출 전후 관측 비교]
```

</details>

<details>
<summary><strong>직접 배출 모드 설정과 구현 코드 보기</strong></summary>

### 구현 코드

직접 배출은 `JUBJUB_DIRECT_DROP=1`로 선택하는 모드입니다. 아래 링크에서 기존 바구니 수납 방식과 분기되는 지점부터 확인할 수 있습니다.

| 코드 | 확인할 내용 |
| --- | --- |
| [수거 직후 상태 관리](robot/src/jubjub_robot/jubjub_robot/jubjub_manager.py#L3639) | 집은 물체의 종류를 기록하고 바구니 수납 단계를 건너뜁니다. |
| [복귀 후 배출 방식 선택](robot/src/jubjub_robot/jubjub_robot/jubjub_manager.py#L1254) | 직접 배출 모드에서 `direct_drop_front`를 호출합니다. |
| [마커 관측과 직접 배출](robot/src/jubjub_robot/jubjub_robot/bin_sorter.py#L2300) | 마커 위치를 보정하고 차체 접근, 로봇팔 자세 계산, 집게 개방을 제어합니다. |
| [배출 결과 확인](robot/src/jubjub_robot/jubjub_robot/bin_sorter.py#L2269) | 투하 전후에 배출 구역에서 관측한 물체를 비교합니다. |

</details>

---

<a id="team-project"></a>

## 02 · 팀 프로젝트 — 공원 순찰과 쓰레기 수거

[시연 화면](app/README.md) · [로봇 동작](robot/README.md) · [모델 실험](experiments/README.md) · [문서 목록](docs/README.md) · [기여 가이드](CONTRIBUTING.md)

<a id="team-demo"></a>

### 팀 프로젝트 시연 영상


아래 영상과 서비스 구성은 팀 프로젝트 당시의 바구니 수납 방식을 기준으로 합니다.

<a href="https://youtu.be/O5wU0mb-nH8"><img src="https://i.ytimg.com/vi/O5wU0mb-nH8/sddefault.jpg" alt="줍줍 프로젝트 시연 영상 재생" width="100%"></a>

[▶ YouTube에서 시연 영상 보기](https://youtu.be/O5wU0mb-nH8)

<details>
<summary><strong>앱·웹 화면과 로봇 수거 과정 보기</strong></summary>

### 공원 관리자 앱 · 실시간 순찰

관리자는 지도에 순찰 지점을 지정하고, 로봇이 이동하는 동안 카메라와 경로를 한 화면에서 확인합니다. 아래는 실내 시연 중 투명 플라스틱을 탐지한 순간입니다. 왼쪽 앱에는 물체를 둘러싼 탐지 상자가, 오른쪽 지도에는 로봇이 이동한 경로와 다음 지점이 표시됩니다.

[![앱의 플라스틱 탐지 화면과 1번 지점으로 향하는 순찰 경로](docs/assets/jubjub/patrol.png)](docs/assets/jubjub/patrol.png)

[앱 실행과 분할 화면 설정](app/README.md) · [카메라 화면 구현](app/src/screens/map/RobotCameraPanel.tsx)

### 총관리자 웹 · 공원과 로봇 배정

총관리자는 가입 요청을 검토하고 공원별로 로봇을 배정합니다. 대시보드에서 승인 대기 인원과 운영 중인 로봇 수를 확인하고, 개별 로봇의 순찰·복귀 상태와 배터리 잔량을 비교할 수 있습니다.

[![총관리자 홈의 관리자 승인 현황과 로봇별 상태 목록](docs/assets/jubjub/admin.png)](docs/assets/jubjub/admin.png)

*실제 [관리자 홈 컴포넌트](web/src/components/AdminHome.tsx)에 예시 계정과 로봇 데이터를 넣어 렌더링했습니다.*

### JetRover · 수거 로봇

<table>
<tr>
<td width="46%"><img src="docs/assets/jubjub/jetrover.jpg" alt="카메라와 로봇팔, 양쪽 수거 바구니가 장착된 JetRover" width="100%"></td>
<td>
<strong>주행과 위치 추정</strong><br>
메카넘 휠 차체가 2D LiDAR와 바퀴 이동량을 바탕으로 실내 지도를 따라 이동합니다.<br><br>
<strong>인식과 집기</strong><br>
Jetson Orin Nano에서 물체를 탐지하고 RGB-D 카메라의 깊이와 윤곽으로 집기 지점을 정합니다.<br><br>
<strong>두 개의 수거 바구니</strong><br>
차체 기준 왼쪽에는 플라스틱과 캔을, 오른쪽에는 일반 쓰레기와 유리를 담습니다.
</td>
</tr>
</table>

#### 투명 용기를 집어 옮기는 과정

같은 실기 녹화에서 36초부터 52초까지의 동작을 시간순으로 골랐습니다. 각 사진을 누르면 크게 볼 수 있습니다.

| ① 접근 | ② 집기 | ③ 들어 올리기 | ④ 수납 위치로 이동 |
|:---:|:---:|:---:|:---:|
| [![용기 앞에 멈춘 차체](docs/assets/jubjub/pick-36.jpg)](docs/assets/jubjub/pick-36.jpg) | [![용기까지 내려간 집게](docs/assets/jubjub/pick-43.jpg)](docs/assets/jubjub/pick-43.jpg) | [![투명 용기를 들어 올린 로봇팔](docs/assets/jubjub/pick-47.jpg)](docs/assets/jubjub/pick-47.jpg) | [![왼쪽 바구니 위로 이동한 집게](docs/assets/jubjub/pick-52.jpg)](docs/assets/jubjub/pick-52.jpg) |

사진은 바구니 위로 물체를 옮기는 과정까지 보여줍니다. 수납 확인과 복귀 후 분리배출은 별도로 기록합니다.

### 한 번의 순찰 · 바구니 수납 모드

| 단계 | 현장에서 일어나는 일 | 관련 코드 |
|---|---|---|
| 1. 경로 설정 | 총관리자가 계정과 로봇을 배정하고 공원 관리자가 순찰 지점과 시간표를 정합니다. | [관리자 웹](web/README.md) · [앱](app/README.md) |
| 2. 탐색 | JetRover가 경로를 따라가며 카메라 영상에서 물체를 찾고 프레임 사이에서 추적합니다. | [탐지](robot/src/jubjub_robot/jubjub_robot/trash_detector.py) · [추적](robot/src/jubjub_robot/jubjub_robot/trash_tracker.py) |
| 3. 수거 | 차체를 멈추고 가까이서 물체를 다시 확인합니다. 집을 지점을 정한 뒤 집게 피드백을 확인해 바구니에 담습니다. | [집기 지점](robot/src/jubjub_robot/jubjub_robot/grasp_surface.py) · [집기 실행](robot/src/jubjub_robot/jubjub_robot/pick_executor.py) |
| 4. 복귀와 배출 | 두 ArUco 마커로 박스 위치를 추정합니다. 한 자리에서 양쪽에 닿으면 차체를 고정하고 팔로 차례로 배출합니다. | [순찰 관리](robot/src/jubjub_robot/jubjub_robot/jubjub_manager.py) · [분리배출](robot/src/jubjub_robot/jubjub_robot/bin_sorter.py) |

</details>

<details>
<summary><strong>서비스와 로봇 아키텍처 보기</strong></summary>

### 전체 서비스 아키텍처

앱과 웹은 같은 FastAPI 서버를 사용합니다. 서버가 계정과 순찰 이력을 관리하고, 로봇은 WebSocket으로 명령을 받아 상태와 탐지 결과를 전송합니다.

[![전체 서비스 아키텍처](docs/assets/jubjub/service-architecture.png)](docs/assets/jubjub/service-architecture.png)

[전체 서비스 다이어그램 SVG 보기](docs/assets/jubjub/service-architecture.svg)

[서버 실행](server/README.md) · [로봇 통신 규격](server/ROBOT_PROTOCOL_API.md) · [실시간 경로와 영상 연결](server/app/routers/robot_protocol.py)

### 로봇 내부 아키텍처

순찰 관리자는 주행 중 발견한 물체를 수거할지 결정하고, 복귀하면 배출 단계로 전환합니다. 주행 중에는 YOLO11s로 쓰레기를 찾고, 배출할 때는 상자 뒤의 ArUco 마커를 기준으로 팔이 닿는 위치를 계산합니다.

[![로봇 내부 아키텍처](docs/assets/jubjub/robot-architecture.png)](docs/assets/jubjub/robot-architecture.png)

[로봇 내부 다이어그램 SVG 보기](docs/assets/jubjub/robot-architecture.svg)

[ROS 2 패키지와 실행 서비스](robot/README.md) · [탐지와 추적](robot/src/jubjub_robot/jubjub_robot/trash_tracker.py) · [학습 실험](experiments/README.md)

</details>

<details>
<summary><strong>실행 방법과 검증 기록 보기</strong></summary>

### 직접 확인하기

```bash
git clone https://github.com/hurwan0629/parkkeeper-jupjup.git
cd parkkeeper-jupjup
```

1. **화면만 보기** — [앱 실행 안내](app/README.md)를 따라 웹에서 앱을 엽니다. `?demo=split`을 붙이면 왼쪽에 앱, 오른쪽에 큰 순찰 지도가 표시됩니다.
2. **로봇 없이 연결 확인** — [API 서버](server/README.md)를 준비하고 [시뮬레이터](robot/simulator/README.md)를 연결합니다. 인증, 상태 갱신, 재접속을 확인할 수 있습니다.
3. **실기 구성 확인** — [JetRover 설치와 서비스 구성](robot/README.md)에서 ROS 패키지, 지도, 모델과 장치 설정을 확인합니다.

### 검증 기록과 한계

| 확인 범위 | 결과 | 근거 |
|---|---|---|
| 탐지 모델 | YOLO11n의 TACO 단독 학습과 AIHub 사전 학습 후 TACO 추가 학습을 비교했습니다. | [에포크별 지표와 비교 조건](experiments/README.md) |
| PC 회귀 시험 | Center676 복사본에서 ROS 통신을 모의 처리한 테스트 533개가 통과했습니다. | [테스트 소스](robot/src/jubjub_robot/test/) |
| 분리배출 | 순찰 #676 마지막 관측값을 재현했을 때 한 번 정렬한 후 두 배출 사이 차체 이동은 0회였습니다. 실제 투하 성공률은 이 시험으로 판단할 수 없습니다. | [좌표 재현 시험](robot/src/jubjub_robot/test/test_center676.py) |

실제 환경에서 투명 용기의 깊이값이 불안정하거나 차체가 목표 위치에서 벗어나는 경우를 다뤘습니다. [집기 지점 개선 기록](docs/design/grasp-surface-evolution.md)과 [현장 실패 분석](docs/design/2026-12-14-field-failures.md)에서 원인과 변경 과정을 볼 수 있습니다.

</details>

<a id="team-roles"></a>

### 팀원과 역할

| 팀원 | GitHub | 담당 | 주요 작업 |
|---|---|---|---|
| 권민이 | [@KwonMinee](https://github.com/KwonMinee) | 관리자 앱 | 실시간 지도, 순찰 경로 설정, 기록과 보고 화면 |
| 배성욱 | [@BaeSungUk](https://github.com/BaeSungUk) | 관리자 웹 | 총관리자 웹, 서버 API, 데이터베이스 |
| 이희승 | [@kjalh](https://github.com/kjalh) | 로봇 · 주행 | SLAM 지도 기반 이동, 카메라 영상 실시간 전송 |
| 허완 | [@hurwan0629](https://github.com/hurwan0629) | 로봇 · 비전 | ROS 프로젝트 구조 설계, YOLO 쓰레기 탐지 모델, 로봇팔 집기 |
| [팀장] 한혜원 | [@harwoon](https://github.com/harwoon) | 에이전트 · 서버 | 지도·운영 에이전트, 서버 API |

[팀원별 작업 자료](members/README.md) · [협업과 브랜치 규칙](CONTRIBUTING.md)

<details>
<summary><strong>폴더 구조와 관련 문서 보기</strong></summary>

### 폴더 구조

```text
parkkeeper-jupjup/
├── app/                  공원 관리자 앱과 분할 시연 화면
├── web/                  총관리자 웹
├── server/               FastAPI 서버, 데이터베이스 마이그레이션
├── robot/
│   ├── service/          systemd 서비스와 추가 설정
│   ├── scripts/          기동, 종료, 모델 변환
│   ├── src/
│   │   ├── jubjub_robot/              ROS 2 노드, 설정, 테스트
│   │   └── hurwan_robot_interfaces/   메시지와 서비스 정의
│   └── simulator/        WebSocket 연결 시험
├── data/                 데이터셋 라벨, 분할 목록, 변환 도구
├── experiments/          탐지 모델 학습 코드와 실험 결과
├── docs/                 설계 기록, 실기 분석, README 이미지
└── members/              팀원별 연구와 작업 자료
```

[데이터셋과 사용 조건](data/README.md) · [설계 문서 전체 목록](docs/README.md)

</details>
