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


def main(argv=None):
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


if __name__ == '__main__':
    sys.exit(main())
