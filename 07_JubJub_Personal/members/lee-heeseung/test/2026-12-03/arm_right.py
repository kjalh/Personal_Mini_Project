# 팔 받침(1번 서보)을 오른쪽으로 조금 돌리기
import time
import rclpy
from rclpy.node import Node
from servo_controller_msgs.msg import ServosPosition, ServoPosition

# ---- 조절값 ----
CENTER = 500   # 1번 서보 가운데 (0~1000)
STEP = 50      # 얼마나 돌릴지 (50 ≈ 12도). 왼쪽으로 가면 -50으로
TIME = 1.0     # 움직이는 시간(초)
# ----------------

rclpy.init()
node = Node('arm_right')
pub = node.create_publisher(ServosPosition, '/servo_controller', 1)
time.sleep(1)  # 연결될 때까지 잠깐 기다림

msg = ServosPosition()
msg.duration = TIME
msg.position_unit = 'pulse'
msg.position = [ServoPosition(id=1, position=float(CENTER + STEP))]
pub.publish(msg)
print('보냄:', CENTER + STEP)

time.sleep(TIME + 0.5)
node.destroy_node()
rclpy.shutdown()
