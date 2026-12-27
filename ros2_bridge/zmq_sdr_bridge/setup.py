from glob import glob
import os

from setuptools import find_packages, setup

package_name = "zmq_sdr_bridge"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        (os.path.join("share", package_name, "launch"), glob("launch/*.launch.py")),
    ],
    install_requires=["setuptools", "pyzmq"],
    zip_safe=True,
    maintainer="Yixin Fang",
    maintainer_email="213251880@seu.edu.cn",
    description="Ultra-thin ZeroMQ to ROS 2 bridge for RM27-SDR facts only.",
    license="MIT",
    entry_points={
        "console_scripts": [
            "zmq_sdr_bridge_node = zmq_sdr_bridge.bridge_node:main",
            "mock_radar_context_pub = zmq_sdr_bridge.mock_tools:main_mock_context_pub",
        ],
    },
)
