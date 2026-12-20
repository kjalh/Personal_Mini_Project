# 집게(10번 서보) 벌렸다가 다시 오므리기
import time
import rclpy
from rclpy.node import Node
from servo_controller_msgs.msg import ServosPosition, ServoPosition

# ---- 조절값 ----
OPEN = 200     # 벌린 값
CLOSE = 540    # 오므린 값
TIME = 1.0     # 움직이는 시간(초)
# ----------------

rclpy.init()
node = Node('gripper')
pub = node.create_publisher(ServosPosition, '/servo_controller', 1)
time.sleep(1)  # 연결될 때까지 잠깐 기다림


def move(value):
    msg = ServosPosition()
    msg.duration = TIME
    msg.position_unit = 'pulse'
    msg.position = [ServoPosition(id=10, position=float(value))]
    pub.publish(msg)
    print('보냄:', value)
    time.sleep(TIME + 0.5)


move(OPEN)
move(CLOSE)

node.destroy_node()
rclpy.shutdown()
