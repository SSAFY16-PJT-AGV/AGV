"""Display-only ultrasonic interpretation; not a motion-safety sensor."""
import math
import statistics
from collections import deque


class DistanceFilter:
    def __init__(self):
        self.values = deque(maxlen=3)

    def add(self, value):
        if not isinstance(value, str) or len(value) > 32:
            value = 'UNKNOWN'
        try:
            distance = float(value)
        except (TypeError, ValueError, OverflowError):
            distance = None
        if distance is None or not math.isfinite(distance) or not 2 <= distance < 199:
            self.values.clear()
            return None
        self.values.append(distance)
        return min(distance, statistics.median(self.values))


def risk_message(robot, distance, pose):
    if distance <= 10:
        risk, status = 100, 'DANGER'
    elif distance <= 20:
        risk, status = 75, 'HIGH'
    elif distance <= 30:
        risk, status = 50, 'CAUTION'
    elif distance <= 40:
        risk, status = 25, 'LOW'
    else:
        risk, status = 0, 'CLEAR_AHEAD'
    return {'type': 'robot.risk', 'data': dict(agv_id=robot, distance_cm=distance,
        risk=risk, status=status, x=pose['x'], y=pose['y'], yaw=pose['yaw'])}
