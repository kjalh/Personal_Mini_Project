"""Launch perception and optionally the real server-connected robot client."""

from pathlib import Path

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, EmitEvent, ExecuteProcess, OpaqueFunction, RegisterEventHandler
from launch.conditions import IfCondition
from launch.event_handlers import OnProcessExit
from launch.events import Shutdown
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackagePrefix


def create_processes(context):
    model_path = LaunchConfiguration("model_path")
    max_hz = LaunchConfiguration("max_hz")
    debug = LaunchConfiguration("debug")
    start_client = IfCondition(LaunchConfiguration("start_client")).evaluate(context)

    detector = Node(
        package="jubjub_robot",
        executable="trash_detector",
        output="screen",
        respawn=True,
        respawn_delay=5.0,
        parameters=[{
            "model_path": ParameterValue(model_path, value_type=str),
            "max_hz": ParameterValue(max_hz, value_type=float),
            "debug": ParameterValue(debug, value_type=bool),
        }],
    )
    tracker = Node(
        package="jubjub_robot",
        executable="trash_tracker",
        output="screen",
        respawn=True,
        respawn_delay=5.0,
    )
    processes = [detector, tracker]

    if start_client:
        # The client owns its own argparse CLI and internally creates RobotInputs.
        # Execute it directly, without injecting ROS launch CLI arguments.
        cmd = [
            PathJoinSubstitution([FindPackagePrefix("jubjub_robot"), "lib", "jubjub_robot", "client"]),
            "--log-level", LaunchConfiguration("log_level"),
            "--log-file", LaunchConfiguration("log_file"),
        ]
        server_debug = LaunchConfiguration("server_debug")
        if IfCondition(debug).evaluate(context) and IfCondition(server_debug).evaluate(context):
            cmd.append("--debug")
        processes.append(ExecuteProcess(cmd=cmd, name="jubjub_client", output="screen"))

    # A client crash restarts the service; perception nodes respawn in place.
    handlers = []
    if start_client:
        handlers.append(RegisterEventHandler(OnProcessExit(
            target_action=processes[-1],
            on_exit=[EmitEvent(event=Shutdown(reason="Jubjub client exited"))],
        )))
    return handlers + processes


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("model_path", description="Absolute path to YOLO weights (.engine or .pt)"),
        DeclareLaunchArgument("max_hz", default_value="4.0",
                              description="Maximum YOLO inference rate (Hz)"),
        DeclareLaunchArgument("debug", default_value="false",
                              description="Publish ROS debug images"),
        DeclareLaunchArgument("server_debug", default_value="false",
                              description="With debug:=true, forward images to a server that accepts debug_frame"),
        DeclareLaunchArgument("start_client", default_value="true",
                              description="Run the real server client; false for perception-only mapping"),
        DeclareLaunchArgument("log_level", default_value="INFO"),
        DeclareLaunchArgument("log_file", default_value=str(Path.home() / "jubjub_client" / "logs" / "jubjub.log")),
        OpaqueFunction(function=create_processes),
    ])
