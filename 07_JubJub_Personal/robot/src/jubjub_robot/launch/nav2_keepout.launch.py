"""Start one Nav2 stack with the room's existing keepout mask."""
from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, SetEnvironmentVariable
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from nav2_common.launch import RewrittenYaml


def generate_launch_description():
    config = Path(get_package_share_directory("jubjub_robot")) / "config"
    room = Path.home() / "jubjub-maps" / "room_04"
    vendor = Path.home() / "ros2_ws/src/navigation/launch/include/bringup.launch.py"
    params = RewrittenYaml(
        source_file=LaunchConfiguration("params_file"),
        param_rewrites={
            "default_nav_to_pose_bt_xml": str(config / "navigate_to_pose.xml"),
            "default_nav_through_poses_bt_xml": str(config / "patrol_through_poses.xml"),
        },
    )
    return LaunchDescription([
        DeclareLaunchArgument("map", default_value=str(room / "map.yaml")),
        DeclareLaunchArgument("mask", default_value=str(room / "keepout.yaml")),
        DeclareLaunchArgument("params_file", default_value=str(config / "nav2_params_lidar_only.yaml")),
        DeclareLaunchArgument("teb_params_file", default_value=str(config / "nav2_controller_teb_v2.yaml")),
        SetEnvironmentVariable("JUBJUB_TEB_PARAMS_FILE", LaunchConfiguration("teb_params_file")),
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(str(vendor)),
            launch_arguments={"map": LaunchConfiguration("map"), "params_file": params,
                              "namespace": "/", "use_namespace": "false", "autostart": "true",
                              "use_teb": "true", "use_sim_time": "false"}.items()),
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
