from glob import glob
from setuptools import setup

setup(
    name='jubjub_mapping',
    version='0.1.0',
    packages=['jubjub_mapping'],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/jubjub_mapping']),
        ('share/jubjub_mapping', ['package.xml']),
        ('share/jubjub_mapping/launch', glob('launch/*.launch.py')),
        ('share/jubjub_mapping/config', glob('config/*.yaml')),
        ('share/jubjub_mapping/rviz', glob('rviz/*.rviz')),
    ],
    install_requires=['setuptools', 'PyYAML'],
    entry_points={'console_scripts': ['save_map = jubjub_mapping.save_map:main']},
)
