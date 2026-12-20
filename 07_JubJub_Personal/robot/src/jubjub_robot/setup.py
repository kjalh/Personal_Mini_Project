from glob import glob
from setuptools import find_packages, setup

package_name = "jubjub_robot"

setup(
    name=package_name,
    version="0.1.0",
    packages=find_packages(exclude=["test"]),
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
        ("share/" + package_name + "/launch", glob("launch/*.launch.py")),
        ("share/" + package_name + "/config", glob("config/*.yaml") + glob("config/*.xml")),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="Jubjub team",
    maintainer_email="ubuntu@example.com",
    description="Jubjub robot perception, tracking and patrol client",
    license="TODO",
    entry_points={
        "console_scripts": [
            "trash_detector = jubjub_robot.trash_detector:main",
            "trash_tracker = jubjub_robot.trash_tracker:main",
            "client = jubjub_robot.main:cli",
            "lidar_watchdog = jubjub_robot.lidar_watchdog:main",
        ],
    },
)
