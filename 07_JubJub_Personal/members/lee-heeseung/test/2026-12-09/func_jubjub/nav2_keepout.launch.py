# [금지구역 Nav2 실행] 기본 Nav2에 가상 벽(keepout) 필터만 덧붙여 실행 (로봇 원본 설정은 안 고침)
# 실행: ros2 launch nav2_keepout.launch.py map:=<지도 yaml> mask:=<keepout.yaml>

import yaml
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

# ===== 설정 =====
NAV = '/home/ubuntu/ros2_ws/src/navigation'   # JetRover 기본 navigation 폴더
RADIUS = None    # 전역 지도 로봇 반지름(m). None이면 기본값(0.1) 유지
PARAMS = '/tmp/nav2_params_keepout.yaml'     # 필터 설정을 추가해 쓸 임시 사본 파일
# ================


def generate_launch_description():   # ROS2 launch가 자동으로 부르는 함수 (켤 프로그램 목록 반환)
    with open(f'{NAV}/config/nav2_params.yaml') as f:
        p = yaml.safe_load(f)        # yaml.safe_load: YAML 설정 파일을 파이썬 딕셔너리로 읽기
    g = p['global_costmap']['global_costmap']['ros__parameters']
    g['filters'] = ['keepout_filter']
    g['keepout_filter'] = {'plugin': 'nav2_costmap_2d::KeepoutFilter', 'enabled': True,
                           'filter_info_topic': '/costmap_filter_info'}
    if RADIUS:
        g['robot_radius'] = RADIUS
    with open(PARAMS, 'w') as f:
        yaml.safe_dump(p, f)         # yaml.safe_dump: 수정한 설정을 임시 사본 YAML 파일로 저장

    # LaunchDescription: 아래에 나열한 ROS2 설정·프로그램들을 한꺼번에 실행
    return LaunchDescription([
        DeclareLaunchArgument('map'),    # DeclareLaunchArgument: 실행 시 map:=... 옵션을 받겠다고 선언
        DeclareLaunchArgument('mask'),   # 실행 시 mask:=... 옵션을 받겠다고 선언

        # IncludeLaunchDescription: 기존 JetRover Nav2 런치 파일을 통째로 불러와 실행
        # LaunchConfiguration: 실행할 때 넘겨받은 map/mask 옵션 값을 꺼내 씀
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(f'{NAV}/launch/include/bringup.launch.py'),
            launch_arguments={'map': LaunchConfiguration('map'), 'params_file': PARAMS, 'namespace': '/',
                              'use_namespace': 'false', 'autostart': 'true', 'use_teb': 'true',
                              'use_sim_time': 'false'}.items()),

        # Node: ROS2 프로그램(노드) 1개 실행 설정
        # 1) 금지구역 지도를 /keepout_filter_mask 토픽으로 발행
        Node(package='nav2_map_server', executable='map_server', name='filter_mask_server', output='screen',
             parameters=[{'yaml_filename': LaunchConfiguration('mask'), 'topic_name': '/keepout_filter_mask',
                          'frame_id': 'map'}]),
        # 2) 위 지도가 진입 금지(type 0) 용도라고 Nav2에 알림
        Node(package='nav2_map_server', executable='costmap_filter_info_server', name='costmap_filter_info_server',
             output='screen',
             parameters=[{'type': 0, 'filter_info_topic': '/costmap_filter_info',
                          'mask_topic': '/keepout_filter_mask', 'base': 0.0, 'multiplier': 1.0}]),
        # 3) 위 두 노드는 대기 상태로 켜지므로 자동으로 활성화(autostart)시킴
        Node(package='nav2_lifecycle_manager', executable='lifecycle_manager',
             name='lifecycle_manager_costmap_filters', output='screen',
             parameters=[{'autostart': True, 'node_names': ['filter_mask_server', 'costmap_filter_info_server']}]),
    ])
