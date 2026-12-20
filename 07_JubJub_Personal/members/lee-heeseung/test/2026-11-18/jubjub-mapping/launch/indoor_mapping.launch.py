"""ROS 2 Humble: attach SLAM to an already running JetRover base."""
# 역할: 이미 켜진 라이다·주행 기능에 SLAM과 지도 확인 화면만 추가한다.
# 조이스틱이나 바퀴 구동을 다시 켜지 않는다.
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    # 빌드·설치된 패키지 안에서 설정 파일을 찾는다.
    share = get_package_share_directory('jubjub_mapping')
    # 실행 옵션의 기본값. scan_topic:=/robot1/scan처럼 명령줄에서 바꿀 수 있다.
    arguments = {
        'params_file': os.path.join(share, 'config', 'indoor.yaml'),
        'scan_topic': '/scan',
        'map_topic': '/map',
        'map_frame': 'map',  # SLAM이 만드는 전체 지도 좌표계.
        'odom_frame': 'odom',  # 주행 이동량을 추정하는 기준 좌표계.
        'base_frame': 'base_footprint',  # 바닥에 투영한 로봇 기준점.
        'use_sim_time': 'false',  # 실제 로봇은 false, /clock을 쓰는 재생·시뮬레이션은 true.
        'rviz': 'true',
        'rviz_config': os.path.join(share, 'rviz', 'indoor.rviz'),
    }
    # 문자열 옵션 'false'/'true'를 노드가 받을 bool 값으로 변환한다.
    clock = ParameterValue(LaunchConfiguration('use_sim_time'), value_type=bool)
    return LaunchDescription([
        # 모든 실행 옵션을 등록한다.
        *[DeclareLaunchArgument(key, default_value=value)
          for key, value in arguments.items()],
        # 라이다와 TF를 받아 지도를 계산하는 SLAM 프로그램.
        Node(
            package='slam_toolbox', executable='sync_slam_toolbox_node',
            name='slam_toolbox', output='screen',
            # YAML을 먼저 읽고, 명령줄의 시각·좌표계·토픽 값으로 덮어쓴다.
            parameters=[LaunchConfiguration('params_file'), {
                'use_sim_time': clock,
                **{key: ParameterValue(LaunchConfiguration(key), value_type=str)
                   for key in ('scan_topic', 'map_frame', 'odom_frame', 'base_frame')},
            }],
            # 계산한 지도를 사용자가 지정한 토픽으로 보낸다.
            remappings=[('map', LaunchConfiguration('map_topic'))],
        ),
        # 지도·라이다·좌표계를 보여주는 RViz. rviz:=false면 실행하지 않는다.
        Node(
            package='rviz2', executable='rviz2', name='mapping_rviz',
            arguments=['-d', LaunchConfiguration('rviz_config')],
            parameters=[{'use_sim_time': clock}],
            condition=IfCondition(LaunchConfiguration('rviz')),
        ),
    ])
