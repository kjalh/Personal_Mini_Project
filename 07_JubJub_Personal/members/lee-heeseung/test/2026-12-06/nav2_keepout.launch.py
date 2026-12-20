# 금지 구역(keepout)을 더한 Nav2 켜기: JetRover bringup.launch.py를 그대로 부르고 필터 노드 3개만 더한다.
# JetRover 파일은 안 고친다. nav2_params.yaml을 읽어 전역 지도(global_costmap)에만 필터를 더한 사본을 /tmp에 써서 넘긴다.
# 실행: ros2 launch nav2_keepout.launch.py map:=<지도 yaml> mask:=<keepout.yaml>   (re_patrol.py, re_jubjub가 이렇게 켬)

import yaml
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

# ===== 설정 =====
NAV = '/home/ubuntu/ros2_ws/src/navigation'   # JetRover navigation 폴더
RADIUS = None    # 전역 지도 로봇 반지름(m). None이면 nav2_params.yaml 값(0.1) 그대로
PARAMS = '/tmp/nav2_params_keepout.yaml'     # 필터를 더한 설정 사본
# ================


def generate_launch_description():
    with open(f'{NAV}/config/nav2_params.yaml') as f:
        p = yaml.safe_load(f)
    g = p['global_costmap']['global_costmap']['ros__parameters']
    g['filters'] = ['keepout_filter']
    g['keepout_filter'] = {'plugin': 'nav2_costmap_2d::KeepoutFilter', 'enabled': True,
                           'filter_info_topic': '/costmap_filter_info'}
    if RADIUS:
        g['robot_radius'] = RADIUS
    with open(PARAMS, 'w') as f:
        yaml.safe_dump(p, f)

    return LaunchDescription([
        DeclareLaunchArgument('map'),
        DeclareLaunchArgument('mask'),
        # 실행방법.md 창 2와 같은 인자, params_file만 사본으로
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(f'{NAV}/launch/include/bringup.launch.py'),
            launch_arguments={'map': LaunchConfiguration('map'), 'params_file': PARAMS, 'namespace': '/',
                              'use_namespace': 'false', 'autostart': 'true', 'use_teb': 'true',
                              'use_sim_time': 'false'}.items()),
        # 금지 구역 지도를 /keepout_filter_mask로 낸다
        Node(package='nav2_map_server', executable='map_server', name='filter_mask_server', output='screen',
             parameters=[{'yaml_filename': LaunchConfiguration('mask'), 'topic_name': '/keepout_filter_mask',
                          'frame_id': 'map'}]),
        # 그 지도가 금지 구역(type 0)이라고 전역 지도에 알려 준다
        Node(package='nav2_map_server', executable='costmap_filter_info_server', name='costmap_filter_info_server',
             output='screen',
             parameters=[{'type': 0, 'filter_info_topic': '/costmap_filter_info',
                          'mask_topic': '/keepout_filter_mask', 'base': 0.0, 'multiplier': 1.0}]),
        # 위 두 노드를 켠다
        Node(package='nav2_lifecycle_manager', executable='lifecycle_manager',
             name='lifecycle_manager_costmap_filters', output='screen',
             parameters=[{'autostart': True, 'node_names': ['filter_mask_server', 'costmap_filter_info_server']}]),
    ])
