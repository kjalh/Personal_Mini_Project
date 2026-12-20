from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    slam = Node(
        package='slam_toolbox',                  # SLAM 라이브러리
        executable='sync_slam_toolbox_node',     # 지도 만드는 프로그램
        name='slam_toolbox',
        output='screen',
        parameters=[{
            'resolution': 0.05,                  # 지도 한 칸 5cm
            'max_laser_range': 12.0,             # 라이다 최대 12m
            'minimum_travel_distance': 0.1,      # 10cm 가면 반영
            'minimum_travel_heading': 0.2,       # 약 11도 돌면 반영
        }],
    )
    return LaunchDescription([slam])