# 역할: 로봇 모델과 제어보드를 켜고, 주행 이동량을 추정하는 노드를 실행한다.
# 오도메트리(odom)는 출발 후 얼마나 움직였는지 추정한 값이며 오차가 누적될 수 있다.
import os
from ament_index_python.packages import get_package_share_directory

from launch import LaunchDescription, LaunchService
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node, PushRosNamespace
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, GroupAction

def generate_launch_description():
    # 설치된 패키지를 쓸지, 제조사의 고정 소스 경로를 쓸지 선택한다.
    compiled = os.environ['need_compile']
    # 좌표계와 로봇 이름 옵션. base_footprint는 바닥에 투영한 로봇 기준점이다.
    namespace = LaunchConfiguration('namespace', default='')
    use_namespace = LaunchConfiguration('use_namespace', default='false')
    odom_frame = LaunchConfiguration('odom_frame', default='odom')
    base_frame = LaunchConfiguration('base_frame', default='base_footprint')
    imu_frame = LaunchConfiguration('imu_frame', default='imu_link')
    frame_prefix = LaunchConfiguration('frame_prefix', default='')

    # 명령줄 또는 상위 launch에서 받을 옵션을 등록한다.
    namespace_arg = DeclareLaunchArgument('namespace', default_value=namespace)
    use_namespace_arg = DeclareLaunchArgument('use_namespace', default_value=use_namespace)
    odom_frame_arg = DeclareLaunchArgument('odom_frame', default_value=odom_frame)
    base_frame_arg = DeclareLaunchArgument('base_frame', default_value=base_frame)
    imu_frame_arg = DeclareLaunchArgument('imu_frame', default_value=imu_frame)
    frame_prefix_arg = DeclareLaunchArgument('frame_prefix', default_value=frame_prefix)

    # 로봇 모델·제어보드·바퀴 제어 패키지의 위치를 찾는다.
    if compiled == 'True':
        jetrover_description_package_path = get_package_share_directory('jetrover_description')
        robot_controller_package_path = get_package_share_directory('ros_robot_controller')
        controller_package_path = get_package_share_directory('controller')
    else:
        jetrover_description_package_path = '/home/ubuntu/ros2_ws/src/simulations/jetrover_description'
        robot_controller_package_path = '/home/ubuntu/ros2_ws/src/driver/ros_robot_controller'
        controller_package_path = '/home/ubuntu/ros2_ws/src/driver/controller'

    # 로봇 각 부품의 모양과 위치 관계(TF)를 제공하는 구성을 실행한다.
    robot_description_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([os.path.join(jetrover_description_package_path, 'launch/robot_description.launch.py')
        ]),
        launch_arguments={
            'frame_prefix': frame_prefix,
            'use_gui': 'false',
            'use_rviz': 'false',
            'use_sim_time': 'false',
            'use_namespace': use_namespace,
            'namespace': namespace,
        }.items()
    )

    # 실제 제어보드와 통신하는 구성을 실행한다.
    robot_controller_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([os.path.join(robot_controller_package_path, 'launch/ros_robot_controller.launch.py')
        ]),
        launch_arguments={
            'imu_frame': imu_frame,
        }.items()
    )

    # 이동량 계산 노드. 계산 방법 자체는 controller의 odom_publisher 코드에 있다.
    odom_publisher_node = Node(
        package='controller',
        executable='odom_publisher',
        name='odom_publisher',
        output='screen',
        # 주행 보정값과 좌표계 이름을 노드에 전달한다.
        parameters=[os.path.join(controller_package_path, 'config/calibrate_params.yaml'), {
            'base_frame_id': base_frame, 
            'odom_frame_id': odom_frame,
            'pub_odom_topic': True,  # 계산한 오도메트리를 토픽으로 발행한다.
            }],  
    )

    # 옵션과 세 가지 실행 항목을 묶는다.
    return LaunchDescription([
        namespace_arg,
        use_namespace_arg,
        odom_frame_arg,
        base_frame_arg,
        imu_frame_arg,
        frame_prefix_arg,
        robot_description_launch,
        robot_controller_launch,
        odom_publisher_node
    ])

if __name__ == '__main__':
    # 创建一个LaunchDescription对象(create a LaunchDescription object)
    ld = generate_launch_description()

    ls = LaunchService()
    ls.include_launch_description(ld)
    ls.run()
