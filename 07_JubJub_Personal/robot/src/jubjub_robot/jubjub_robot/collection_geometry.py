"""Retained camera arm presets; travel orientation and downward observation view."""
import math
import os


def _box_size(name: str, default: float) -> float:
    value = float(os.environ.get(name, default))
    if not .05 <= value <= .60:
        raise ValueError(f"{name} must be 0.05-0.60 m, got {value}")
    return value


# Drop box in direct-drop mode, seen from the marker face. The box is below the lidar plane and the
# camera cannot measure its hidden sides, so the size is configured (robot.env), not detected.
FRONT_BOX_WIDTH_M = _box_size("JUBJUB_BOX_WIDTH_M", .25)
FRONT_BOX_DEPTH_M = _box_size("JUBJUB_BOX_DEPTH_M", .14)
FRONT_BOX_HEIGHT_M = _box_size("JUBJUB_BOX_HEIGHT_M", .11)
# Same upper bounds before planning and after the final coordinate transform.
PICK_DISTANCE_M = 0.30
# Feedback limit, not the commanded close position (665). A pulse alone
# cannot prove that the item was carried or left the basket.
GRIPPER_HELD_MAX_PULSE = 660  # Basket extraction
PICK_HELD_MAX_PULSE = 664  # Floor pickup and transfer to basket
MAX_FK_OFFSET_M = 0.06
# Detector label for a drop box that carries an ArUco marker. Never a pickup target.
MARKER_BOX_CLASS = "marker_box"
MARKER_BOX_CLASS_ID = 99
# Farthest box corner from the marker, plus 6 cm: its sides and contents are not targets either.
MARKER_BOX_RADIUS_M = math.hypot(FRONT_BOX_WIDTH_M / 2, FRONT_BOX_DEPTH_M) + .06

# Higher, wider patrol view: ~6.3 cm higher tip and ~10 deg shallower pitch than 47 deg scan view.
# FK: x=0.1402, z_tip=0.3004, z_wrist=0.3723, pitch=37.92 deg.
TRAVEL_PULSES = (500, 688, 112, 167, 500)
# Proven 47 deg floor-scan view kept for home ArUco marker scanning (ID 0 / ID 3 near robot front).
# FK: x=0.11416, z=0.23657, pitch=47.04 deg.
SCAN_PULSES = (500, 747, 13, 167, 500)
# Same tip location as SCAN_PULSES, pitch 59.04 deg: 12 deg farther down, not vertical.
# FK: x=0.11389, z=0.23668, pitch=59.04 deg.
OBSERVE_PULSES = (500, 677, 66, 134, 500)
# Vertical clearance lift after releasing an item into the side bin before moving back to front.
DEPOSIT_LIFT_OUT_Z_M = 0.04


def compute_grasp_heights(target_z: float) -> tuple[float, float]:
    """Compute (hover_z, grasp_z) from measured target surface height (base_footprint m)."""
    grasp_z = min(0.065, max(0.025, float(target_z) - 0.015))
    hover_z = max(0.135, grasp_z + 0.105)
    return hover_z, grasp_z
