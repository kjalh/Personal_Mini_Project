# 로봇에 옮겨서 테스트

대상: ROS 2 Humble이 설치된 로봇 Ubuntu. Windows에서 실행하지 않는다.
기존 조이스틱·라이다·오도메트리 구동은 사용하던 방식으로 켠다.
이 파일은 지도 생성·저장 테스트용이며 자율주행이나 팔 동작을 시작하지 않는다.

## 1. ZIP을 로봇으로 복사하고 압축 해제

USB 또는 SFTP로 `jubjub-indoor-slam-test.zip`을 로봇 홈 폴더로 복사한다.
파일 관리자에서 압축을 풀거나 터미널에서 실행한다.

```bash
cd ~
unzip jubjub-indoor-slam-test.zip
cd jubjub-indoor-slam-test
bash robot-test.sh help
```

ZIP 안에는 ROS 패키지 소스·설정·RViz 화면·테스트·스크립트가 있다.
가상환경, 비밀키, 데이터셋, JetRover 예제 전체는 포함하지 않는다.

## 2. 빌드 (처음 한 번)

```bash
bash robot-test.sh build
```

기본 ROS 위치는 `/opt/ros/humble/setup.bash`, 제조사 환경은
`~/ros2_ws/install/setup.bash`, 빌드 위치는 `~/jubjub_mapping_ws`다.
다른 위치라면 아래처럼 지정한다. 실행할 터미널마다 같은 환경을 지정한다.

```bash
export ROBOT_SETUP=/실제/로봇워크스페이스/install/setup.bash
bash robot-test.sh build
```

필요한 패키지가 없으면 스크립트가 설치 명령을 안내하고 멈춘다.
빌드 후에도 압축을 푼 폴더를 이동·삭제하지 않는다(symlink 빌드).

## 3. 매핑 (터미널 A)

기존 라이다·오도메트리·조이스틱을 실행한다. 다른 SLAM·AMCL은 종료한다.
이후 압축을 푼 폴더에서:

```bash
bash robot-test.sh check
bash robot-test.sh map
```

RViz가 열리면 조이스틱으로 작은 실내를 천천히 돌고 출발점으로 돌아온다.
벽이 겹치지 않고 지도와 스캔이 맞는지 확인한다.
팔이 라이다를 가리지 않도록 하고, 저장 전에 로봇을 정지시킨다.
화면이 없는 SSH 환경에서는 `bash robot-test.sh map rviz:=false`를 쓴다.

토픽이나 좌표계가 다르면 실행 전에 지정한다.

```bash
export SCAN_TOPIC=/scan
export MAP_TOPIC=/map
export MAP_FRAME=map
export ODOM_FRAME=odom
export BASE_FRAME=base_footprint
```

사용자 정의 값은 RViz에도 맞춰야 한다. TF 점검 명령:

```bash
ros2 run tf2_ros tf2_echo odom base_footprint
```

`check`는 라이다 1개 메시지 수신만 확인한다. TF·주행·지도 품질 전체의 합격 판정은 아니다.

## 4. 저장 (터미널 B)

터미널 A의 매핑을 종료하지 않은 상태에서 새 터미널을 연다.

```bash
cd ~/jubjub-indoor-slam-test
bash robot-test.sh save room-01
```

`~/jubjub-maps/room-01/`에 `map.yaml`, `map.pgm`, `session.json`이 생기면 저장 성공이다.
동일 이름은 덮어쓰지 않는다. 재시도할 때는 `room-02`처럼 새 이름을 쓴다.
`session.json`은 파일 저장 검사 결과이며 지도 정확도의 검증 결과는 아니다.

## 5. 재로딩 확인

매핑 창을 Ctrl+C로 종료한 후:

```bash
bash robot-test.sh view room-01
```

화면에 안내되는 configure → activate 명령을 다른 ROS 터미널에서 실행하고
RViz로 지도가 다시 보이는지 확인한다. 위치 추정·자율주행은 별도 단계다.

## 테스트 결과를 볼 때

- SLAM 실행 실패: 해당 터미널의 오류 메시지를 확인한다.
- 라이다 수신 실패: 기존 드라이버 실행, 토픽 이름, ROS_DOMAIN_ID를 확인한다.
- 지도 미생성: TF와 시각 설정을 확인한다. 실제 로봇은 use_sim_time=false다.
- 지도 겹침: 저속 주행, 바퀴 미끄러짐, 오도메트리, 라이다 설치 TF를 확인한다.
- 저장 실패: 매핑을 켜 둔 상태인지 확인하고 다른 이름으로 다시 저장한다.

배포 전에는 Windows에서 저장 로직과 파일 문법을 확인했다.
실제 로봇의 ROS 실행·지도 정합·RViz 화면은 아직 시험하지 않았다.
