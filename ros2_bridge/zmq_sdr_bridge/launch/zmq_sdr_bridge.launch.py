"""Launch description for the ultra-thin zmq_sdr_bridge ROS 2 node."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description() -> LaunchDescription:
    zmq_dir_arg = DeclareLaunchArgument(
        "zmq_base_dir",
        default_value="/run/rm27_sdr",
        description="Directory containing RM27-SDR ZeroMQ IPC sockets.",
    )
    bridge = Node(
        package="zmq_sdr_bridge",
        executable="zmq_sdr_bridge_node",
        name="zmq_sdr_bridge",
        output="screen",
        parameters=[{"zmq_base_dir": LaunchConfiguration("zmq_base_dir")}],
    )
    return LaunchDescription([zmq_dir_arg, bridge])
