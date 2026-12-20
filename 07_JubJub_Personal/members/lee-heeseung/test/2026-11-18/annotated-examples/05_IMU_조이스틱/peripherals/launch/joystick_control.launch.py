# 역할: 조이스틱 입력을 바퀴 이동 명령으로 바꾸는 노드를 실행한다.
# Node = 실행할 프로그램, LaunchConfiguration = 실행할 때 받는 옵션.
from launch_ros.actions import Node
from launch.actions import DeclareLaunchArgument
from launch import LaunchDescription, LaunchService
from launch.substitutions import LaunchConfiguration

def generate_launch_description():
    # 최대 직선 속도(m/s), 회전 속도(rad/s), 명령을 보낼 토픽 이름.
    max_linear = LaunchConfiguration('max_linear', default='0.5')
    max_angular = LaunchConfiguration('max_angular', default='2.0')
    remap_cmd_vel = LaunchConfiguration('remap_cmd_vel', default='controller/cmd_vel')

    # 위 옵션을 ros2 launch 명령에서 바꿀 수 있도록 등록한다.
    max_linear_arg = DeclareLaunchArgument('max_linear', default_value=max_linear)
    max_angular_arg = DeclareLaunchArgument('max_angular', default_value=max_angular)
    remap_cmd_vel_arg = DeclareLaunchArgument('remap_cmd_vel', default_value=remap_cmd_vel)

    # peripherals 패키지의 joystick_control 프로그램을 실행한다.
    joystick_control_node = Node(
        package='peripherals',
        executable='joystick_control',
        name='joystick_control',
        output='screen',
        parameters=[
            {'max_linear': max_linear,
            'max_angular': max_angular,
            'disable_servo_control': True}  # 팔 서보 조작은 끄고 주행에 사용한다.
        ],
        # 노드가 쓰는 토픽 이름을 실제 바퀴 제어 토픽에 연결한다.
        remappings=[('controller/cmd_vel', remap_cmd_vel)]
    )

    # 옵션 등록과 노드 실행을 하나의 실행 목록으로 묶는다.
    return LaunchDescription([
        max_linear_arg,
        max_angular_arg,
        remap_cmd_vel_arg,
        joystick_control_node
    ])

if __name__ == '__main__':
    # python으로 직접 실행할 때도 위 실행 목록을 시작한다.
    # 创建一个LaunchDescription对象(create a LaunchDescription object)
    ld = generate_launch_description()

    ls = LaunchService()
    ls.include_launch_description(ld)
    ls.run()
