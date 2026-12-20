#!/usr/bin/env python3
# 로봇 Ubuntu + ROS2 Humble용. colcon 빌드 없이 파일 하나로 실행한다.
# 기본 센서/주행/조이스틱은 기존 방식으로 켜고, 다른 SLAM/AMCL은 종료한다.
# source /opt/ros/humble/setup.bash
# python3 jubjub_slam.py map --no-rviz   (SSH 터미널)
# python3 jubjub_slam.py save room-01    (다른 SSH 터미널)
# 결과: ~/jubjub-maps/room-01/map.yaml, map.pgm, session.json
# /scan, odom, base_footprint 기준. 실제 장비에서는 아직 검증하지 않았다.
"""Export an occupancy map into a new directory, checking files before success."""
# 역할: 현재 지도 토픽을 YAML+PGM 파일로 저장하고, 파일이 정상 생성됐는지 확인한다.
# SLAM 계산이나 로봇 이동은 하지 않는다. 매핑을 켜 둔 상태에서 별도로 실행한다.
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import shlex
import subprocess
import sys


def positive_seconds(value):
    # 대기 시간은 0보다 큰 유한한 숫자만 허용한다.
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError('timeout must be finite and positive')
    return seconds


def build_command(destination, topic, timeout, use_sim_time=False):
    # ROS의 지도 저장 도구를 실행할 명령 목록. 파일 이름은 폴더 안의 map이다.
    return [
        'ros2', 'run', 'nav2_map_server', 'map_saver_cli',
        '-f', str(destination / 'map'), '-t', topic,
        '--fmt', 'pgm', '--mode', 'trinary', '--ros-args',
        # 지도 발행자가 보관한 최근 지도도 받아올 수 있게 설정한다.
        '-p', 'map_subscribe_transient_local:=true',
        '-p', f'save_map_timeout:={float(timeout)}',
        '-p', f'use_sim_time:={str(use_sim_time).lower()}',
    ]


def validate_map(directory):
    # 성공 메시지만 믿지 않고 지도 설정과 실제 이미지 파일을 확인한다.
    import yaml

    yaml_file = directory / 'map.yaml'
    if not yaml_file.is_file():
        raise ValueError('map_saver did not create map.yaml')
    try:
        data = yaml.safe_load(yaml_file.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        raise ValueError('map.yaml is not valid YAML') from exc
    if not isinstance(data, dict):
        raise ValueError('map.yaml must contain a mapping')
    image = data.get('image')
    if not isinstance(image, str) or not image:
        raise ValueError('map.yaml has no image path')
    image_file = Path(image)
    if not image_file.is_absolute():
        image_file = directory / image_file
    if not image_file.is_file() or image_file.stat().st_size == 0:
        raise ValueError('map image is missing or empty')
    # Keep map.yaml relocatable together with its image.
    if image_file.resolve().parent != directory.resolve():
        raise ValueError('map image must be inside the output directory')
    # resolution = 지도 한 칸의 크기(m), origin = 지도의 원점 [x, y, 회전각].
    resolution = data.get('resolution')
    origin = data.get('origin')
    if (not isinstance(resolution, (float, int))
            or not math.isfinite(resolution) or resolution <= 0):
        raise ValueError('invalid map resolution')
    if (not isinstance(origin, list) or len(origin) != 3
            or not all(isinstance(v, (float, int)) and math.isfinite(v) for v in origin)):
        raise ValueError('invalid map origin')
    # 폴더를 다른 컴퓨터로 옮겨도 이미지를 찾도록 파일 이름만 기록한다.
    data['image'] = image_file.name
    yaml_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding='utf-8')
    return data


def save_main(argv=None):
    # --name, --output-dir 등 터미널에서 지정한 옵션을 읽는다.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default=datetime.now().strftime('indoor-%Y%m%d-%H%M%S'))
    parser.add_argument('--output-dir', type=Path, default=Path.home() / 'jubjub-maps')
    parser.add_argument('--map-topic', default='/map')
    parser.add_argument('--timeout', type=positive_seconds, default=15.0)
    parser.add_argument('--use-sim-time', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='print command without ROS or writes')
    args = parser.parse_args(argv)
    # 지도 이름에 경로 문자가 들어가 엉뚱한 폴더에 저장되는 것을 막는다.
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', args.name):
        parser.error('name must be 1-80 letters/digits, hyphens or underscores')
    if not args.map_topic.startswith('/') or any(c.isspace() for c in args.map_topic):
        parser.error('map-topic must be an absolute ROS topic, e.g. /map')
    destination = args.output_dir.expanduser().resolve() / args.name
    command = build_command(destination, args.map_topic, args.timeout, args.use_sim_time)
    # 로봇·ROS 없이 명령만 미리 확인한다. 폴더도 만들지 않는다.
    if args.dry_run:
        print(shlex.join(command))
        return 0
    try:
        # 같은 이름의 폴더가 있으면 중단해 기존 지도를 보호한다.
        destination.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        print(f'Cannot create new map directory: {exc}', file=sys.stderr)
        return 1
    try:
        # 지도 저장 도구를 실행한다. 실패하거나 오래 걸리면 예외로 처리한다.
        subprocess.run(command, check=True, timeout=args.timeout + 30)
        data = validate_map(destination)
        # 파일 검사까지 통과한 경우에만 저장 기록을 남긴다(지도 품질 보증은 아님).
        manifest = {
            'saved_at': datetime.now(timezone.utc).isoformat(),
            'map_topic': args.map_topic,
            'yaml': 'map.yaml', 'image': data['image'],
            'resolution': data['resolution'], 'origin': data['origin'],
            'format': 'occupancy-grid',
        }
        (destination / 'session.json').write_text(
            json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    # 실패한 부분 파일은 확인용으로 남기고, 종료 코드 1로 실패를 알린다.
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f'Map export failed: {exc}\nPartial output: {destination}\n'
              'No session.json success marker was written. Retry with a new name.',
              file=sys.stderr)
        return 1
    print(f'Saved map: {destination / "map.yaml"}')
    return 0



SLAM_CONFIG = r"""
# 작은 실내에서 시작할 SLAM 설정. 실제 지도 상태를 보고 조정한다.
# 토픽 = 데이터 통로 이름, frame = 좌표계 이름. JetRover 예제 기본값에 맞췄다.
slam_toolbox:
  ros__parameters:
    # 지도 오차를 줄이는 수치 계산 방식. 처음에는 아래 solver 설정을 유지한다.
    solver_plugin: solver_plugins::CeresSolver
    ceres_linear_solver: SPARSE_NORMAL_CHOLESKY
    ceres_preconditioner: SCHUR_JACOBI
    ceres_trust_strategy: LEVENBERG_MARQUARDT
    ceres_dogleg_type: TRADITIONAL_DOGLEG
    ceres_loss_function: None
    mode: mapping  # 새 지도 생성 모드.
    map_frame: map  # 전체 지도 좌표계.
    odom_frame: odom  # 주행 이동량 추정의 기준 좌표계.
    base_frame: base_footprint  # 바닥에 투영한 로봇 기준점.
    scan_topic: /scan  # 필터를 거친 라이다 거리 데이터.
    use_sim_time: false  # 실제 로봇 시각 사용.
    use_map_saver: true  # SLAM의 지도 저장 서비스 사용. 자동 저장은 아님.

    # 먼저 이해할 값: 지도 크기 단위와 스캔 처리 간격.
    resolution: 0.05  # 지도 한 칸 = 5cm.
    max_laser_range: 12.0  # 지도 생성에 사용할 최대 라이다 거리(m).
    throttle_scans: 1  # 매 스캔을 처리 후보로 사용(2면 두 번 중 한 번).
    map_update_interval: 1.0  # 지도 토픽 갱신 간격(초).
    minimum_time_interval: 0.2  # 스캔 처리 사이 최소 시간(초).
    minimum_travel_distance: 0.1  # 새 스캔 반영 판단에 쓰는 이동 기준(m).
    minimum_travel_heading: 0.2  # 새 스캔 반영 판단에 쓰는 회전 기준(rad).

    # TF = 좌표계 사이의 위치·방향 관계. 센서 측정 시각에 맞춰 사용한다.
    transform_publish_period: 0.02  # map→odom 좌표 변환 발행 간격(초).
    transform_timeout: 0.2  # 좌표 변환을 기다리는 시간(초).
    tf_buffer_duration: 30.0  # 좌표 변환 이력을 보관하는 시간(초).
    stack_size_to_use: 40000000  # 지도 직렬화 등에 쓸 스택 크기(바이트).

    # 연속된 라이다 모양을 맞춰 로봇 이동을 보정한다(스캔 정합).
    use_scan_matching: true
    use_scan_barycenter: true  # 정합에 스캔 중심 정보를 사용한다.
    scan_buffer_size: 20  # 정합을 위해 유지할 최근 스캔 수.
    scan_buffer_maximum_scan_distance: 12.0  # 스캔 버퍼의 거리 범위(m).
    # 스캔 연결의 거리·일치도 기준. 처음에는 기본값을 유지한다.
    link_match_minimum_response_fine: 0.1
    link_scan_maximum_distance: 1.5
    # 루프 폐쇄: 이전에 왔던 장소를 다시 발견하면 누적된 지도 오차를 보정한다.
    do_loop_closing: true
    loop_search_maximum_distance: 3.0
    loop_match_minimum_chain_size: 10
    loop_match_maximum_variance_coarse: 3.0
    loop_match_minimum_response_coarse: 0.35
    loop_match_minimum_response_fine: 0.45
    debug_logging: false  # 상세 디버그 로그 끄기.
    enable_interactive_mode: false  # 지도 그래프 수동 편집 기능 끄기.
"""

RVIZ_CONFIG = r"""
Panels:
  - Class: rviz_common/Displays
    Name: Displays
Visualization Manager:
  Class: ""
  Global Options:
    Fixed Frame: map
    Background Color: 48; 48; 48
    Frame Rate: 30
  Displays:
    - Class: rviz_default_plugins/Grid
      Name: Grid
      Enabled: true
      Cell Size: 1
      Plane Cell Count: 20
    - Class: rviz_default_plugins/Map
      Name: Map
      Enabled: true
      Alpha: 0.8
      Topic:
        Value: /map
        Reliability Policy: Reliable
        Durability Policy: Transient Local
        History Policy: Keep Last
        Depth: 1
    - Class: rviz_default_plugins/LaserScan
      Name: LaserScan
      Enabled: true
      Size (m): 0.03
      Style: Points
      Topic:
        Value: /scan
        Reliability Policy: Best Effort
        Durability Policy: Volatile
        History Policy: Keep Last
        Depth: 5
    - Class: rviz_default_plugins/TF
      Name: TF
      Enabled: true
      Show Names: true
      Show Axes: true
      Show Arrows: false
  Tools:
    - Class: rviz_default_plugins/Interact
    - Class: rviz_default_plugins/MoveCamera
    - Class: rviz_default_plugins/Measure
  Views:
    Current:
      Class: rviz_default_plugins/TopDownOrtho
      Name: Current View
      Scale: 40
      Target Frame: <Fixed Frame>
"""

import os
import signal
import tempfile
import time


def require_robot_environment():
    if sys.platform != 'linux' or os.environ.get('ROS_DISTRO') != 'humble':
        raise ValueError('로봇 Ubuntu에서 source /opt/ros/humble/setup.bash 후 실행하세요.')


def run_mapping(no_rviz=False):
    # 두 프로그램을 함께 실행하고 Ctrl+C를 누르면 함께 종료한다.
    children = []
    with tempfile.TemporaryDirectory(prefix='jubjub-slam-') as folder:
        folder = Path(folder)
        params = folder / 'indoor.yaml'
        screen = folder / 'indoor.rviz'
        params.write_text(SLAM_CONFIG, encoding='utf-8')
        screen.write_text(RVIZ_CONFIG, encoding='utf-8')
        commands = [[
            'ros2', 'run', 'slam_toolbox', 'sync_slam_toolbox_node',
            '--ros-args', '--params-file', str(params),
        ]]
        if not no_rviz:
            if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
                raise ValueError('SSH에서는 --no-rviz를 붙이세요. 화면은 로봇 모니터/원격 데스크톱에서 볼 수 있습니다.')
            commands.append(['rviz2', '-d', str(screen)])
        try:
            print('기존 라이다·오도메트리·조이스틱은 켜고 다른 SLAM/AMCL은 종료하세요.', flush=True)
            print('종료: Ctrl+C / 지도 저장: 다른 SSH 창에서 python3 jubjub_slam.py save room-01', flush=True)
            for command in commands:
                children.append(subprocess.Popen(command, start_new_session=True))
            while True:
                for child in children:
                    if child.poll() is not None:
                        return child.returncode or 1
                time.sleep(0.2)
        except KeyboardInterrupt:
            return 0
        finally:
            for child in children:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGINT)
            for child in children:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(child.pid, signal.SIGKILL)
                        child.wait()


def standalone_main(argv=None):
    parser = argparse.ArgumentParser(description='줍줍 실내 SLAM: 파일 하나로 매핑·저장·지도 로딩')
    subs = parser.add_subparsers(dest='action', required=True)
    mapping = subs.add_parser('map', help='매핑 시작. SSH에서는 --no-rviz')
    mapping.add_argument('--no-rviz', action='store_true')
    saving = subs.add_parser('save', help='실행 중인 지도를 저장')
    saving.add_argument('name', nargs='?')
    saving.add_argument('--output-dir', default=str(Path.home() / 'jubjub-maps'))
    saving.add_argument('--timeout', type=positive_seconds, default=15.0)
    saving.add_argument('--dry-run', action='store_true')
    viewing = subs.add_parser('view', help='저장 지도 서버 실행 (매핑 종료 후)')
    viewing.add_argument('name')
    viewing.add_argument('--output-dir', default=str(Path.home() / 'jubjub-maps'))
    subs.add_parser('check', help='ROS 패키지와 기본 실행 환경 확인')
    args = parser.parse_args(argv)
    if args.action == 'save' and args.dry_run:
        options = ['--output-dir', args.output_dir, '--timeout', str(args.timeout), '--dry-run']
        if args.name:
            options += ['--name', args.name]
        return save_main(options)
    try:
        require_robot_environment()
        if args.action == 'check':
            for package in ['slam_toolbox', 'nav2_map_server', 'tf2_ros']:
                subprocess.run(['ros2', 'pkg', 'prefix', package], check=True, timeout=15)
            __import__('yaml')
            print('필수 패키지 확인 완료. 센서 수신·TF·지도 품질은 별도로 확인해야 합니다.')
            print('라이다: ros2 topic hz /scan')
            print('TF: ros2 run tf2_ros tf2_echo odom base_footprint')
            return 0
        if args.action == 'map':
            return run_mapping(args.no_rviz)
        if args.action == 'save':
            options = ['--output-dir', args.output_dir, '--timeout', str(args.timeout)]
            if args.name:
                options += ['--name', args.name]
            return save_main(options)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', args.name):
            raise ValueError('지도 이름은 영문·숫자·하이픈·밑줄로 지정하세요.')
        directory = Path(args.output_dir).expanduser().resolve() / args.name
        if not (directory / 'session.json').is_file():
            raise ValueError(f'정상 저장 기록을 찾을 수 없습니다: {directory}')
        validate_map(directory)
        print('다른 SLAM/지도 서버를 종료하세요. 다른 ROS 터미널에서 실행:', flush=True)
        print('ros2 lifecycle set /map_server configure', flush=True)
        print('ros2 lifecycle set /map_server activate', flush=True)
        print('화면이 있으면 rviz2에서 Fixed Frame=map, Map=/map, Transient Local로 표시', flush=True)
        return subprocess.call([
            'ros2', 'run', 'nav2_map_server', 'map_server', '--ros-args',
            '-p', f'yaml_filename:={directory / "map.yaml"}',
        ])
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        print(f'실행 실패: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(standalone_main())
