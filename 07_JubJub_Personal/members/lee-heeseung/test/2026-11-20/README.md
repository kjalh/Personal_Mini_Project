# 2026-11-20 자율주행 (주행만)

11-18에 만든 SLAM 지도(`~/jubjub-maps/room-01/`) 위에서 AMCL로 위치를 잡고 Nav2로 이동한다.
지도에 없는 물체는 **라이다 + depth 카메라**로 보고 피해 간다.
쓰레기 인식·팔 동작은 이번에 뺐다. 나중에 따로 붙이고, 파일도 SLAM 생성용·주행용으로 나눌 예정이다.

로봇 환경: JetRover_Mecanum, ROS2 Humble, A1 라이다, Dabai DCW depth 카메라, zsh.
로봇 주소 `192.168.0.234` (같은 와이파이), 파일 위치 `~/hs_robot_test/jubjub_autonav.py`.

| 파일 | 내용 |
| --- | --- |
| `jubjub-autonav/jubjub_autonav.py` | 로봇에 복사해서 실행하는 단일 파일. **맨 위에 속도·depth 등 설정값** |
| `jubjub-autonav/test_jubjub_autonav.py` | ROS 없이 도는 계산 함수 테스트 (PC는 numpy 없어 depth 1개 건너뜀, 로봇은 전부) |

## 오늘 로봇에서 확인한 것

- `nav`: 라이다·depth 카메라·지도·AMCL·Nav2가 오류 없이 켜짐
- `start`: AMCL 위치가 지정한 값으로 바뀜 (처음엔 한 번만 보내서 무시됐던 버그를 고침)
- `go`: 목표 이동 성공, 앞에 둔 소화기를 피해서 지나감 (여러 번 반복 시험은 아직)
- depth 장애물: 한 번에 약 2,800점, 초당 5번 Nav2에 들어감. 바닥이 장애물로 잡히지 않음
- `patrol`은 아직 실제로 돌려보지 않음

## 흐름

```
터미널 1  nav (계속 켜 둠)
  제조사 robot.launch.py     라이다·카메라·바퀴·IMU
  제조사 bringup.launch.py   지도 서버 + AMCL + Nav2 (속도·시작좌표·depth 센서를 덮어쓴 설정)
  depth-obstacles            depth 이미지 → 8칸마다 한 점 → /jubjub/depth_obstacles → Nav2 장애물

터미널 2  명령
  start   AMCL에 지도 위 실제 위치 알려주기 (바뀔 때까지 최대 10번 재전송)
  go      Nav2에 목표 하나 → 남은 거리 출력 → succeeded / failed
  mark    지점 저장 (points.json)
  patrol  지점 순서대로 go 반복 → 시작 좌표 복귀
```

제조사 파일은 수정하지 않는다. `nav2_params.yaml`을 읽어서 임시 파일로 덮어쓴 뒤 넘긴다.

## 실행 (로봇 zsh)

```zsh
sudo systemctl stop start_app_node.service        # 제조사 자동 실행 끄기 (안 끄면 카메라 충돌)
source /opt/ros/humble/setup.zsh
source ~/ros2_ws/install/setup.zsh
python3 ~/hs_robot_test/jubjub_autonav.py check
python3 ~/hs_robot_test/jubjub_autonav.py nav --map room-01 --no-rviz   # 터미널 1, 계속 켜 둠
```

```zsh
python3 ~/hs_robot_test/jubjub_autonav.py start --x -1.40 --y 1.08 --yaw -57   # 터미널 2: 실제 위치
python3 ~/hs_robot_test/jubjub_autonav.py go --x 0.29 --y -1.00 --yaw -49
python3 ~/hs_robot_test/jubjub_autonav.py mark p1 --x 0.29 --y -1.00 --yaw -49
python3 ~/hs_robot_test/jubjub_autonav.py patrol --route p1
```

끝낼 때: nav 창에서 Ctrl+C → `sudo systemctl start start_app_node.service`.

## 알아둘 것

- **지도 좌표:** (0, 0, 0°)는 11-18 매핑을 시작한 자리·방향이다. room-01에서는 그 정면 바로 앞이 벽이다.
  로봇을 그 자리에 정확히 두기 어려우면, 라이다를 지도에 맞춰 실제 위치를 찾은 뒤 `start`로 알려준다.
- **장애물 회피:** 라이다(수평 한 줄) + depth(바닥 6cm~60cm, 2m 이내). 장애물에서 약 26cm 떨어지려 한다.
  목표가 장애물 위나 바로 뒤면 도착할 수 없어 failed가 된다.
- **카메라 오류 `No required type sensor found! OB_SENSOR_IR`:** 카메라가 이상한 상태에 걸린 것. 로봇 재부팅으로 풀렸다.
- **CPU 과부하:** 카메라·Nav2·영상 서버를 같이 켜면 부하가 코어 수(6)를 넘는다. TEB가
  `trajectory is not feasible`로 멈추는 원인일 수 있다. 계속 그러면 `USE_TEB = False`(DWB)도 시험해 본다.
- **카메라 보기:** 로봇에서 `ros2 run web_video_server web_video_server --ros-args -p port:=8080` 후
  브라우저로 `http://192.168.0.234:8080/stream_viewer?topic=/depth_cam/rgb/image_raw`. 주행 시험 땐 끄는 게 좋다.
