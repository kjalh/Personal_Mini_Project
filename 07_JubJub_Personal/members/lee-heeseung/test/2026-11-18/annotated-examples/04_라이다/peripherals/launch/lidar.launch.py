# 역할: 라이다 드라이버를 골라 켜고, 원본 거리 데이터를 필터링해 scan으로 내보낸다.
# 흐름: 라이다 → scan_raw(원본) → 필터 → scan(SLAM 입력).
import os
from ament_index_python.packages import get_package_share_directory

from launch_ros.actions import Node
from launch import LaunchDescription, LaunchService
from launch.substitutions import LaunchConfiguration
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource


def generate_launch_description():
    # 로봇 환경에 설정된 패키지 경로 방식과 라이다 모델명을 읽는다.
    compiled = os.environ['need_compile']
    lidar_type = os.environ['LIDAR_TYPE']
    # frame은 센서 좌표계, topic은 데이터가 오가는 통로의 이름이다.
    lidar_frame = LaunchConfiguration('lidar_frame', default='lidar_frame')
    scan_raw = LaunchConfiguration('scan_raw', default='scan_raw')
    scan_topic = LaunchConfiguration('scan_topic', default='scan')

    # 상위 launch나 명령줄에서 이름을 바꿀 수 있게 등록한다.
    lidar_frame_arg = DeclareLaunchArgument('lidar_frame', default_value=lidar_frame)
    scan_raw_arg = DeclareLaunchArgument('scan_raw', default_value=scan_raw)
    scan_topic_arg = DeclareLaunchArgument('scan_topic', default_value=scan_topic)

    # 드라이버 launch와 필터 설정 파일이 있는 폴더를 찾는다.
    if compiled == 'True':
        peripherals_package_path = get_package_share_directory('peripherals')
    else:
        peripherals_package_path = '/home/ubuntu/ros2_ws/src/peripherals'

    # 실제 라이다 모델에 맞는 드라이버 launch를 선택한다.
    # 아래 드라이버 선택은 LD19/A1/G4만 처리한다(필터 선택 목록과 다름).
    if lidar_type == 'LD19':
        lidar_launch_path = os.path.join(peripherals_package_path, 'launch/include/ldlidar_LD19.launch.py')
    elif lidar_type == 'A1':
        lidar_launch_path = os.path.join(peripherals_package_path, 'launch/include/sllidar_a1.launch.py')
    elif lidar_type == 'G4':
        lidar_launch_path = os.path.join(peripherals_package_path, 'launch/include/ydlidar_g4.launch.py')

    # 선택한 드라이버를 실행하고 원본 데이터를 scan_raw로 받는다.
    lidar_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(lidar_launch_path),
        launch_arguments={'lidar_frame': lidar_frame,
                          'scan_raw': scan_raw}.items())

    # 모델별 필터 규칙을 선택한다. 구체적인 제거 범위는 각 YAML에 있다.
    laser_filters_config = ''
    if lidar_type == 'A1':
        laser_filters_config = os.path.join(peripherals_package_path, 'config/lidar_filters_config_a1.yaml')
    elif lidar_type == 'G4':
        laser_filters_config = os.path.join(peripherals_package_path, 'config/lidar_filters_config_g4.yaml')
    elif lidar_type == 'LD14P':
        laser_filters_config = os.path.join(peripherals_package_path, 'config/lidar_filters_config_ld14p.yaml')
    elif lidar_type == 'LD19':
        laser_filters_config = os.path.join(peripherals_package_path, 'config/lidar_filters_config_ld19.yaml')
    # 원본 데이터에 필터를 적용한다.
    laser_filter_node = Node(
        package='laser_filters',
        executable='scan_to_scan_filter_chain',
        output='screen',
        parameters=[laser_filters_config],
        # 필터의 입력 이름(scan)은 원본으로, 출력 이름은 최종 scan으로 연결한다.
        remappings=[('scan', scan_raw),
                    ('scan_filtered', scan_topic)]
    )

    return LaunchDescription([
        lidar_frame_arg,
        scan_raw_arg,
        scan_topic_arg,
        lidar_launch,
        laser_filter_node,
    ])

if __name__ == '__main__':
    # 创建一个LaunchDescription对象(create a LaunchDescription object)
    ld = generate_launch_description()

    ls = LaunchService()
    ls.include_launch_description(ld)
    ls.run()
