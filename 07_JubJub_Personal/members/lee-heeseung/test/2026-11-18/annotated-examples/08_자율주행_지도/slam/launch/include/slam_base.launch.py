# 역할: 설정 파일을 읽어 slam_toolbox를 실행한다. 주행·라이다는 별도 실행이 필요하다.
# 입력: 라이다 scan과 TF 위치 관계 / 출력: 지도 map과 map→odom 좌표 변환.
import os
from ament_index_python.packages import get_package_share_directory

from launch_ros.actions import Node
from nav2_common.launch import RewrittenYaml
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch import LaunchDescription, LaunchService
from launch.substitutions import LaunchConfiguration

def launch_setup(context):
    # perform(context)는 실행 옵션을 현재 값으로 꺼낸다.
    compiled = os.environ['need_compile']
    enable_save = LaunchConfiguration('enable_save', default='true').perform(context)
    use_sim_time = LaunchConfiguration('use_sim_time', default='false')
    # 지도 좌표계 / 이동 기준 좌표계 / 로봇 기준 좌표계 / 라이다 토픽.
    map_frame = LaunchConfiguration('map_frame', default='map')
    odom_frame = LaunchConfiguration('odom_frame', default='odom')
    base_frame = LaunchConfiguration('base_frame', default='base_footprint')
    scan_topic = LaunchConfiguration('scan_topic', default='scan')
    # 참고: 원본은 scan_topic 옵션을 선언만 하고 아래 YAML 덮어쓰기에는 전달하지 않는다.

    # 명령줄·상위 launch에서 받을 옵션 등록.
    enable_save_arg = DeclareLaunchArgument('enable_save', default_value=enable_save)
    use_sim_time_arg = DeclareLaunchArgument('use_sim_time', default_value=use_sim_time)
    map_frame_arg = DeclareLaunchArgument('map_frame', default_value=map_frame)
    odom_frame_arg = DeclareLaunchArgument('odom_frame', default_value=odom_frame)
    base_frame_arg = DeclareLaunchArgument('base_frame', default_value=base_frame)
    scan_topic_arg = DeclareLaunchArgument('scan_topic', default_value=scan_topic)

    # 설치된 패키지 또는 제조사 소스 폴더에서 설정을 찾는다.
    if compiled == 'True':
        slam_package_path = get_package_share_directory('slam')
    else:
        slam_package_path = '/home/ubuntu/ros2_ws/src/slam'

    # 원본 YAML은 그대로 두고, 실행 중 사용할 설정의 시각·좌표계 값만 바꾼다.
    slam_params = RewrittenYaml(
        source_file=os.path.join(slam_package_path, 'config/slam.yaml'),
        param_rewrites={
            'use_sim_time': use_sim_time,
            'map_frame': map_frame,
            'odom_frame': odom_frame,
            'base_frame': base_frame,
            },
        convert_types=True
    )

    # 절대 이름을 상대 이름으로 바꿔 로봇 namespace를 적용할 수 있게 한다.
    remappings=[
        ('/tf', 'tf'),
        ('/tf_static', 'tf_static'),
        ('/map', 'map'),
        ('/map_metadata', 'map_metadata'),
    ]
    # false일 때 저장 서비스 이름을 바꾼다. 자동 저장을 켜고 끄는 기능은 아니다.
    if enable_save == 'false':
        remappings.append(('/slam_toolbox/save_map', '/save_map'))

    # 실제 SLAM 계산은 이 외부 프로그램이 담당한다.
    sync_node = Node(package='slam_toolbox',
         executable='sync_slam_toolbox_node',
         name='slam_toolbox',
         output='screen',
         parameters=[
           slam_params,
         ],
         remappings=remappings
    )

    return [
        enable_save_arg,
        use_sim_time_arg,
        map_frame_arg,
        odom_frame_arg,
        base_frame_arg,
        scan_topic_arg,
        sync_node
    ]

def generate_launch_description():
    # 실행 옵션이 준비된 시점에 위 설정 함수를 호출한다.
    return LaunchDescription([
        OpaqueFunction(function = launch_setup)
    ])

if __name__ == '__main__':
    # 创建一个LaunchDescription对象(create a LaunchDescription object)
    ld = generate_launch_description()

    ls = LaunchService()
    ls.include_launch_description(ld)
    ls.run()
