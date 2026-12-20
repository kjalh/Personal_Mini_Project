import math                              # 각도 계산 (도 → 라디안)
import signal                            # 프로그램 종료 신호 받기 (안전용)
import time                              # 기다리기

import rclpy                             # ROS2를 파이썬에서 쓰기
from rclpy.node import Node              # 내 프로그램(노드) 만들기
from rclpy.signals import SignalHandlerOptions   # Ctrl+C 때 정지부터 보내기 (안전용)
from geometry_msgs.msg import Twist      # 속도 명령 상자

# depth
import numpy as np                                # 숫자표 계산
import rclpy                                      # 파이썬에서 ROS2 쓰기
from rclpy.qos import qos_profile_sensor_data     # 센서 받기 설정
from sensor_msgs.msg import Image                 # 사진 상자

SPEED = 0.1  # (m/s)
TURN_SPEED = 0.5  # (m/s)


class MyRobot():

    def move(self, x, y, z):
        msg = Twist()
        msg.linear.x = float(x)     # 앞(양수)
        msg.linear.y = float(y)     # 옆(양 왼쪽)
        msg.angular.z = float(z)    # 회전(양 왼쪽)
        self.pub.publish(msg)

    def stop(self):
        self.move(0, 0, 0)

    def forward(self):
        self.move(SPEED, 0, 0)

    def backward(self):
        self.move(-SPEED, 0, 0)

    def left(self):
        self.move(0, SPEED, 0)

    def right(self):
        self.move(0, -SPEED, 0)

    def turn_left(self):
        self.move(0, 0, TURN_SPEED)

    def turn_right(self):
        self.move(0, 0, -TURN_SPEED)


class DepthCam():
    def on_depth(msg):                                # [내가] 사진이 올 때마다 ROS2가 불러 줌
        img = np.frombuffer(msg.data, dtype=np.uint16)    # [기본] 받은 데이터를 숫자로
        img = img.reshape(msg.height, msg.step // 2)      # [기본] 세로 × 가로 표로
        mm = img[msg.height // 2, msg.width // 2]         # 함수 아님: 가운데 칸 읽기 (mm)
        distance = float(mm) / 1000                       # [기본] float: 소수로, mm → m
        print(distance)                                   # [기본] 화면에 출력 (0.0 = 못 잼)

    rclpy.init()                                      # [기본] 내 프로그램에서 ROS2 쓸 준비 (카메라는 안 켜짐)
    node = rclpy.create_node('depth')                 # [기본] 내 노드 만들기 (이름: depth)

    node.create_subscription(                         # [기본] depth 사진 받기 신청
        Image,                                        #   무엇을: 사진
        '/depth_cam/depth/image_raw',                 #   어디서: 카메라가 내보내는 토픽
        on_depth,                                     #   오면 부를 함수 (괄호 없음)
        qos_profile_sensor_data)                      #   어떻게: 센서용 받기 방식

    try:
        rclpy.spin(node)                              # [기본] 사진을 계속 기다리기 (카메라가 꺼져 있으면 아무것도 안 나옴)
    except KeyboardInterrupt:                         # Ctrl+C를 누르면
        pass                                          # 오류를 띄우지 않고 아래로

    node.destroy_node()                               # [기본] 내 노드 없애기
    rclpy.try_shutdown()                              # [기본] 내 프로그램의 ROS2 사용 끝 (카메라는 안 꺼짐)