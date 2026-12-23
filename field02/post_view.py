"""Export the final buffered trial frame. It does not prove a stationary vehicle."""
import base64
from pathlib import Path


def remote_source():
    """Invoke only after stopping the motors and flushing the trial result."""
    return '''
def after_stop_photo(frames):
    if not frames:
        return
    import base64
    import cv2
    ok, jpeg = cv2.imencode('.jpg', frames[-1][1], [cv2.IMWRITE_JPEG_QUALITY, 95])
    if ok:
        print('AGV_STOP_PHOTO ' + base64.b64encode(jpeg.tobytes()).decode('ascii'), flush=True)

'''


def save_photo(folder, line):
    """Validate the received JPEG before creating last.jpg in the trial folder."""
    import cv2
    import numpy as np

    prefix = 'AGV_STOP_PHOTO '
    if not isinstance(line, str) or not line.startswith(prefix) or len(line) > 524288:
        raise ValueError('Invalid trial photo line')
    raw = base64.b64decode(line[len(prefix):], validate=True)
    if not raw.startswith(b'\xff\xd8\xff') or not raw.endswith(b'\xff\xd9'):
        raise ValueError('Expected a complete JPEG')
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None or image.shape != (240, 320, 3) or image.dtype != np.uint8:
        raise ValueError('Expected a 320x240 BGR trial frame')
    path = Path(folder) / 'last.jpg'
    with path.open('xb') as output:
        output.write(raw)
    return path
