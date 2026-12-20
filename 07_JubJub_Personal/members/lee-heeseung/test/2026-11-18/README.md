# 2026-11-18 실내 SLAM 테스트

오늘 만든 SLAM 코드·테스트·안내서·결과물을 이 폴더에 모았다.
로봇 환경: JetRover_Mecanum, ROS2 Humble, A1 라이다, Dabai 카메라, zsh.

| 위치 | 내용 |
| --- | --- |
| `jubjub-mapping/` | ROS2 패키지, 설정, RViz, 저장 코드, 테스트, 실행 스크립트 |
| `jubjub-mapping/jubjub_slam.py` | 로봇에 파일 하나만 복사해서 실행하는 코드 |
| `annotated-examples/` | 이해를 돕는 한국어 주석이 달린 제조사 예제 사본 5개 |
| `outputs/jubjub-indoor-slam-test.zip` | 앞서 만든 패키지 배포 ZIP |
| `outputs/jubjub_slam.py` | 로봇 전송용 단일 파일 사본 |
| `outputs/room-01/` | 로봇에서 저장한 지도 원본(PGM·YAML·저장 기록) 사본 |
| `outputs/room-01-map.png` | 지도 PNG 변환 결과 |
| `outputs/JUBJUB-document-analysis-2026-11-18.md` | Confluence 문서 분석 보고서 |

제조사 원본 `robot/JetRover`에 이 채팅에서 넣었던 주석은 원복했다.
주석을 읽을 때는 이 폴더의 `annotated-examples` 사본을 사용한다.
해당 사본은 학습용이고 필요한 제조사 패키지 전체를 포함하지 않는다.

로봇 zsh에서 단일 파일 실행:

```zsh
source /opt/ros/humble/setup.zsh
source ~/ros2_ws/install/setup.zsh
python3 ~/jubjub_slam.py check
python3 ~/jubjub_slam.py map --no-rviz
```

매핑을 켜 둔 채 다른 SSH 터미널에서 같은 환경을 source한 뒤:

```zsh
python3 ~/jubjub_slam.py save room-02
```

저장 성공 후에만 매핑 창을 Ctrl+C로 종료한다. 로봇 홈에 이미 복사한 파일과
Windows Downloads의 원본 지도는 유지했다. 기존 채팅의 다운로드 링크도 유지한다.
