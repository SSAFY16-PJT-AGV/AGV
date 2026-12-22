"""Find a unique projected sticker pair without a caller-selected crop.

This provides an image candidate only, not depth, clearance, or permission to
move. A global scan can miss objects or backgrounds that resemble the target.
"""
import cv2
import numpy as np
import itertools
from .two_view_candidates import front_sticker_pair
from .onboard_gripper_bands import RAISED_MARKER_ROI, yellow_marker


def locate_clipped_cube_hint(frame):
    """Identify a partial edge pair for bounded camera search, not grasping."""
    unknown = {'status':'unknown', 'motion_authorized':False}
    if not isinstance(frame, np.ndarray) or frame.shape != (360,640,3) or frame.dtype != np.uint8:
        return unknown
    hints = []
    for direction, view in ((-1,frame),(1,np.ascontiguousarray(frame[:,::-1,:]))):
        crop=view[220:355,:200]; gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
        hsv=cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)
        mask=((gray>130)&(hsv[:,:,1]<150)).astype(np.uint8)
        mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
        count,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
        clipped=[]; visible=[]
        for x,y,w,h,area in stats[1:count]:
            if x<=1 and 2<=w<=35 and 12<=h<=36 and 35<=area<=1200:
                clipped.append((x,y,w,h))
            if 40<=x<=175 and 8<=w<=35 and 8<=h<=35 and 50<=area<=1200 and .55<=w/h<=1.8:
                visible.append((x,y,w,h))
        for x,y,w,h in clipped:
            for X,Y,W,H in visible:
                if not 45 < (X+W/2)-(x+w/2) < 190:continue
                if abs((y+h/2)-(Y+H/2)) > max(h,H)*.85:continue
                top=max(y,Y);bottom=min(y+h,Y+H)
                if bottom-top<4 or x+w>=X:continue
                inside=gray[top:bottom,x+w:X]
                if not inside.size or float(np.mean(inside<105))<.8:continue
                px=float(X+W/2)
                hints.append({'status':'candidate','direction':direction,
                              'visible_x':px if direction==-1 else 639.0-px,
                              'motion_authorized':False})
    if len(hints)==1:return hints[0]
    if hints:return unknown
    # A second sticker may be entirely beyond the image edge. Only issue a
    # search hint when the one visible marker is embedded in a dark region
    # extending to that edge; subsequent steps still validate displacement.
    singles=[]
    for direction,view in ((-1,frame),(1,np.ascontiguousarray(frame[:,::-1,:]))):
        crop=view[220:360,:200];gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
        hsv=cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)
        mask=((gray>130)&(hsv[:,:,1]<150)).astype(np.uint8)
        mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
        count,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
        for x,y,w,h,area in stats[1:count]:
            if not (30<=x<=165 and 65<=y<=120 and 12<=w<=40 and 12<=h<=45 and
                    80<=area<=1500 and .5<=w/h<=1.8 and y>=45):continue
            upper=gray[y-45:y-10,:x+w]
            toward_edge=gray[y:y+h,:x-5]
            if (upper.size==0 or toward_edge.size==0 or
                    float(np.mean(upper<105))<.85 or float(np.mean(toward_edge<105))<.8):continue
            px=float(x+w/2)
            singles.append({'status':'candidate','direction':direction,
                            'visible_x':px if direction==-1 else 639.0-px,
                            'motion_authorized':False})
    return singles[0] if len(singles)==1 else unknown


def locate_stickered_cube(frame, min_center_y=None):
    def unknown(reason):
        return {'status': 'unknown', 'reason': reason, 'motion_authorized': False}
    if not isinstance(frame, np.ndarray) or frame.shape != (360, 640, 3) or frame.dtype != np.uint8:
        return unknown('unsupported_frame')
    marker = yellow_marker(frame, RAISED_MARKER_ROI)
    marker_center = marker.get('center_px') if marker.get('status') == 'candidate' else None
    candidates = []
    for adaptive, blue_stickers in ((False, False), (True, False), (True, True)):
        for y in (0, 80, 160):
            # Wide nearby sticker pairs may fit between the old 25 px crops,
            # while either adjacent crop clips one of the stickers.
            for x in sorted(set(range(0, 421, 10)) | set(range(0, 401, 25))):
                result = front_sticker_pair(frame, (x, y, 220, 200),
                                            max_face_brightness=105, adaptive_lighting=adaptive,
                                            blue_stickers=blue_stickers)
                if result.get('status') == 'candidate':
                    points = result['sticker_centers_px']
                    if marker_center is not None and any(
                            (p[0]-marker_center[0])**2 + (p[1]-marker_center[1])**2 <= 55**2
                            for p in points):
                        continue
                    match = next((p for p in candidates if all(
                        abs(points[i][j] - p['sticker_centers_px'][i][j]) <= 8
                        for i in (0, 1) for j in (0, 1))), None)
                    if match is None: candidates.append(result)
    if min_center_y is not None:
        if type(min_center_y) is not int or not 0 <= min_center_y < 360:
            return unknown('invalid_search_region')
        candidates = [c for c in candidates if c['cube_face_center_px'][1] >= min_center_y]
    if len(candidates) > 1:return unknown('no_unique_sticker_pair')
    if candidates:
        return dict(candidates[0], scope='scanned 2D sticker midpoint; depth unknown',
                    motion_authorized=False)
    return unknown('no_unique_sticker_pair')


def locate_work_surface_cube(frame):
    """Search the lower, calibrated work-surface view; higher cubes are out of scope."""
    return locate_stickered_cube(frame, min_center_y=260)


def locate_fast_work_surface_cube(frame):
    """Experimental bounded proposal scan; always verify in the original pair detector.

    Full-frame connected components only propose small ROIs. Occlusion, glare,
    clipping, or too many components can yield unknown. A returned point is
    still a 2D candidate and does not establish physical depth or contact.
    """
    def unknown():return {'status':'unknown','reason':'no_unique_sticker_pair','motion_authorized':False}
    if not isinstance(frame,np.ndarray) or frame.shape!=(360,640,3) or frame.dtype!=np.uint8:
        return unknown()
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    hsv=cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
    components=[]
    for threshold in (90,130,170,210):
        mask=((gray>threshold)&(hsv[:,:,1]<150)).astype(np.uint8)
        for size in (3,15):
            opened=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((size,size),np.uint8))
            count,_,stats,_=cv2.connectedComponentsWithStats(opened,8)
            for x,y,w,h,area in stats[1:count]:
                if not (6<=w<=45 and 6<=h<=45 and 40<=area<=2000 and
                        .55<=w/h<=1.8 and area/(w*h)>.45 and 210<y<320 and y+h<355):
                    continue
                component=tuple(int(v) for v in (x,y,w,h))
                cx,cy=x+w/2,y+h/2
                if not any(abs(cx-(a+c/2))<=5 and abs(cy-(b+d/2))<=5
                           for a,b,c,d in components):
                    components.append(component)
    if len(components)>80:return unknown()
    windows=set()
    for first,second in itertools.combinations(components,2):
        a,b=sorted((first,second));x,y,w,h=a;X,Y,W,H=b
        sep=X+W/2-(x+w/2)
        if not (30<sep<200 and abs((y+h/2)-(Y+H/2))<max(h,H)*.75):continue
        low=max(0,X+W-214); high=min(420,x-5)
        if low>high:continue
        windows.update((int(low),int((low+high)//2),int(high)))
    if len(windows)>24:return unknown()
    marker=yellow_marker(frame,RAISED_MARKER_ROI)
    marker_center=marker.get('center_px') if marker.get('status')=='candidate' else None
    matches=[]
    for x in sorted(windows):
        for adaptive,blue in ((False,False),(True,False),(True,True)):
            result=front_sticker_pair(frame,(x,160,220,200),max_face_brightness=105,
                                      adaptive_lighting=adaptive,blue_stickers=blue)
            if result.get('status')!='candidate':continue
            points=result['sticker_centers_px']
            if result['cube_face_center_px'][1]<260:continue
            if marker_center is not None and any((p[0]-marker_center[0])**2+(p[1]-marker_center[1])**2<=55**2 for p in points):continue
            if not any(all(abs(points[i][j]-old['sticker_centers_px'][i][j])<=8
                           for i in (0,1) for j in (0,1)) for old in matches):
                matches.append(result)
    if len(matches)!=1:return unknown()
    return dict(matches[0],scope='experimental scanned 2D sticker midpoint; depth unknown',motion_authorized=False)


def locate_contrast_work_surface_cube(frame):
    """Find a sticker pair with local contrast under backlight; 2D only."""
    def unknown():return {'status':'unknown','reason':'no_unique_contrast_pair','motion_authorized':False}
    if not isinstance(frame,np.ndarray) or frame.shape!=(360,640,3) or frame.dtype!=np.uint8:
        return unknown()
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY);parts=[]
    for size in (51,71):
        top=cv2.morphologyEx(gray,cv2.MORPH_TOPHAT,np.ones((size,1),np.uint8))
        for threshold in (20,30):
            mask=(top>threshold).astype(np.uint8);mask[:210]=0
            mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
            count,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
            for x,y,w,h,area in stats[1:count]:
                if not (8<=w<=50 and 10<=h<=45 and 100<=area<=2000 and
                        .5<=w/h<=1.8 and area/(w*h)>.4 and 210<=y<330 and y+h<352):continue
                candidate=tuple(int(v) for v in (x,y,w,h))
                cx,cy=x+w/2,y+h/2
                if not any(abs(cx-(a+c/2))<=8 and abs(cy-(b+d/2))<=8 for a,b,c,d in parts):
                    parts.append(candidate)
    if len(parts)>40:return unknown()
    pairs=[]
    for first,second in itertools.combinations(parts,2):
        a,b=sorted((first,second));x,y,w,h=a;X,Y,W,H=b
        sep=X+W/2-(x+w/2)
        if not (30<sep<200 and abs((y+h/2)-(Y+H/2))<max(h,H)*.9):continue
        values=[];valid=True
        for sx,sy,sw,sh in (a,b):
            l=sx+sw//4;r=sx+sw-sw//4
            patch=gray[sy:sy+sh,l:r]
            if not patch.size or sy<7 or sy+sh+7>360:valid=False;break
            level=float(np.median(patch));limit=min(105,level-12)
            rims=(gray[sy-7:sy-2,l:r],gray[sy+sh+2:sy+sh+7,l:r])
            if any(not z.size or float(np.mean(z<limit))<.6 for z in rims):valid=False;break
            values.append(level)
        if not valid:continue
        lo=x+w+2;hi=X-2;top=max(y,Y);bottom=min(y+h,Y+H)
        if lo>=hi or bottom-top<5:continue
        middle=gray[top:bottom,lo:hi];limit=min(105,min(values)-20)
        if not middle.size or float(np.mean(middle<limit))<.8:continue
        points=[[x+w/2,y+h/2],[X+W/2,Y+H/2]]
        if (points[0][1]+points[1][1])/2 < 260:continue
        if not any(all(abs(points[i][j]-old[i][j])<=8 for i in (0,1) for j in (0,1)) for old in pairs):pairs.append(points)
    if len(pairs)!=1:return unknown()
    points=pairs[0]
    return {'status':'candidate','sticker_centers_px':points,
            'cube_face_center_px':[(points[0][0]+points[1][0])/2,(points[0][1]+points[1][1])/2],
            'scope':'local-contrast 2D sticker midpoint; depth unknown','motion_authorized':False}


def locate_view_work_surface_cube(frame):
    """Combine independent 2D detectors, rejecting disagreement."""
    fast=locate_fast_work_surface_cube(frame)
    contrast=locate_contrast_work_surface_cube(frame)
    if fast.get('status')=='candidate' and contrast.get('status')=='candidate':
        if any(abs(fast['cube_face_center_px'][i]-contrast['cube_face_center_px'][i])>8 for i in (0,1)):
            return {'status':'unknown','reason':'detectors_disagree','motion_authorized':False}
        return fast
    return fast if fast.get('status')=='candidate' else contrast


def locate_complete_view_cube(frame):
    """Require a visible, brighter bottom strip below the projected dark face.

    This is a conservative image check for the current box appearance, not
    proof of object boundaries or a 3D position; dark supports can be rejected.
    """
    result=locate_view_work_surface_cube(frame)
    if result.get('status')!='candidate':return result
    points=result['sticker_centers_px'];left,right=sorted(p[0] for p in points)
    lo=int(round(left+(right-left)*.25));hi=int(round(right-(right-left)*.25))
    y=int(round(sum(p[1] for p in points)/2))
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    if lo<0 or hi>640 or hi-lo<10 or not 10<=y<=345:
        return {'status':'unknown','reason':'face_or_support_outside_image','motion_authorized':False}
    face=gray[y-3:y+4,lo:hi];bottom=gray[352:360,lo:hi]
    if not face.size or not bottom.size:
        return {'status':'unknown','reason':'face_or_support_outside_image','motion_authorized':False}
    face_level=float(np.median(face))
    if float(np.mean(bottom>face_level+6))<.7:
        return {'status':'unknown','reason':'cube_may_cross_bottom_edge','motion_authorized':False}
    return dict(result,scope='2D stickers and brighter bottom strip; full 3D bounds unverified',motion_authorized=False)
