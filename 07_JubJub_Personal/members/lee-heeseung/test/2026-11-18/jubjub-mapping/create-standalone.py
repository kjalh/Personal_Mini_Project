"""Generate the single-file robot entry point from the tested map exporter."""
from pathlib import Path

root = Path(__file__).resolve().parent
exporter = (root / 'jubjub_mapping/save_map.py').read_text(encoding='utf-8')
exporter = exporter.split("if __name__ == '__main__':")[0]
exporter = exporter.replace('def main(argv=None):', 'def save_main(argv=None):')
config = (root / 'config/indoor.yaml').read_text(encoding='utf-8')
rviz = (root / 'rviz/indoor.rviz').read_text(encoding='utf-8')
runtime = r'''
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
'''
header = '''#!/usr/bin/env python3
# 로봇 Ubuntu + ROS2 Humble용. colcon 빌드 없이 파일 하나로 실행한다.
# 기본 센서/주행/조이스틱은 기존 방식으로 켜고, 다른 SLAM/AMCL은 종료한다.
# source /opt/ros/humble/setup.bash
# python3 jubjub_slam.py map --no-rviz   (SSH 터미널)
# python3 jubjub_slam.py save room-01    (다른 SSH 터미널)
# 결과: ~/jubjub-maps/room-01/map.yaml, map.pgm, session.json
# /scan, odom, base_footprint 기준. 실제 장비에서는 아직 검증하지 않았다.
'''
(root / 'jubjub_slam.py').write_text(
    header + exporter + '\nSLAM_CONFIG = r"""\n' + config + '"""\n'
    + '\nRVIZ_CONFIG = r"""\n' + rviz + '"""\n' + runtime,
    encoding='utf-8', newline='\n')
print('Created jubjub_slam.py')
