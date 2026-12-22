"""Read-only ownership and motion evidence for tasks with an injected bus."""
import os
from glob import glob


def validate_rows(rows, previous=None, require_torque=False):
    if set(rows) != set(range(1, 6)):
        raise RuntimeError('missing axis')
    for i, row in rows.items():
        if (row['fault'] or row['moving'] or row['voltage'] <= 55 or
                (row['drive'] & 1023) >= 300 or row['torque'] not in (0, 1) or
                not 0 <= row['position'] <= 1023 or not 0 <= row['goal'] <= 1023 or
                abs(row['position'] - row['goal']) > 2 or
                (require_torque and not row['torque']) or
                (previous and abs(row['position'] - previous[i]['position']) > 2)):
            raise RuntimeError('unconfirmed stationary hold axis %s' % i)


def port_holders(device):
    """Linux exposes the resolved device path directly in the fd symlink."""
    owners=[]
    for fd in glob('/proc/[0-9]*/fd/*'):
        try:
            target=os.readlink(fd)
        except FileNotFoundError:
            # A process can close its descriptor between glob and readlink.
            continue
        if target==device:
            owners.append(fd)
    return owners


def upward_progress(before,after):
    """Require downward image motion in at least two independent strips."""
    import cv2
    import numpy as np
    def gray(f):
        f=cv2.resize(f,(640,360))
        if f.ndim==3:
            f=cv2.cvtColor(f,cv2.COLOR_BGR2GRAY)
        return cv2.GaussianBlur(f,(5,5),0)
    a,b=gray(before),gray(after)
    shifts=[]
    for x in (60,188,316,444):
        patch=a[40:325,x:x+110]
        if patch.std()<5:
            continue
        scores=cv2.matchTemplate(b[:,x-12:x+122],patch,cv2.TM_CCOEFF_NORMED)
        _,score,_,(_,y)=cv2.minMaxLoc(scores)
        if score>=.80:
            shifts.append(y-40)
    if len(shifts)>=2:
        dy=float(np.median(shifts))
        if 3<=dy<=32 and sum(abs(v-dy)<=5 for v in shifts)>=2:
            return dy
