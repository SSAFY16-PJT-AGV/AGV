"""Two-view image measurements for this stickered object, with no robot I/O.

The measurements are image-plane proposals only: two cameras are not stereo
calibrated, projected marker locations are not finger contact positions, and
camera arrival is not exposure time. Do not translate pixels directly to robot
coordinates without a calibrated, validated model. Return unknown rather than
selecting among multiple plausible targets or using a clipped support edge.
"""
import itertools
import math
import cv2
import numpy as np


def _image(frame):
    return isinstance(frame, np.ndarray) and frame.ndim == 3 and frame.shape[2] == 3 and frame.size > 0 and frame.dtype == np.uint8


def _rect(roi, shape):
    h,w = shape[:2]
    if roi is None: return (0,0,w,h)
    if not isinstance(roi,(list,tuple)) or len(roi)!=4 or any(type(v) is not int for v in roi):
        raise ValueError('ROI must be integer x, y, width, height')
    x,y,rw,rh=roi
    if x<0 or y<0 or rw<2 or rh<2 or x+rw>w or y+rh>h: raise ValueError('ROI outside image')
    return x,y,rw,rh


def _unknown(reason):
    return {'status':'unknown','reason':reason,'motion_authorized':False}


def front_sticker_pair(frame, roi=None, brightness_threshold=90, max_face_brightness=90, adaptive_lighting=False, blue_stickers=False):
    """Find two pale stickers separated by a dark face; coordinates are pixels.

    The conservative geometry and thresholds are specific to observed imagery.
    If candidates are missing or ambiguous no target is returned.
    """
    if not _image(frame): return _unknown('missing BGR frame')
    if type(brightness_threshold) is not int or not 60 <= brightness_threshold <= 160:
        raise ValueError('invalid sticker brightness threshold')
    x0,y0,w,h=_rect(roi,frame.shape)
    if (type(max_face_brightness) is not int or not 90 <= max_face_brightness <= 105 or
            (max_face_brightness > 90 and (roi is None or w > 240 or h > 200))):
        raise ValueError('relaxed face threshold requires an explicit small ROI')
    if type(adaptive_lighting) is not bool or (adaptive_lighting and max_face_brightness != 105):
        raise ValueError('adaptive lighting requires scoped relaxed search')
    if type(blue_stickers) is not bool or (blue_stickers and not adaptive_lighting):
        raise ValueError('blue sticker separation requires scoped adaptive search')
    if w<100 or h<100: return _unknown('ROI too small')
    crop=frame[y0:y0+h,x0:x0+w];gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    hsv=cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)
    factor=frame.shape[1]/640.0; candidates=[]
    max_side = 45 if adaptive_lighting else 35
    max_area = 2000 if adaptive_lighting else 1200
    # Different illumination may merge one sticker into a reflection while
    # another sticker is too dim to survive a high threshold. Extract across
    # several levels and merge overlapping detections of the same sticker.
    for threshold in sorted(set((brightness_threshold,130,170,210))):
        # Under the onboard camera's strong blue cast, the white stickers
        # can have saturation above 80. Keep the tighter default for other
        # callers; the scoped relaxed search still checks dark rims and face.
        saturation_limit = 150 if max_face_brightness > 90 else 80
        raw=((gray>threshold)&(hsv[:,:,1]<saturation_limit)).astype(np.uint8)
        if blue_stickers:
            raw &= ((hsv[:,:,1]>35)&(hsv[:,:,0]>=85)&(hsv[:,:,0]<=120)).astype(np.uint8)
        # A larger opening removes a narrow glare tail attached to a marker;
        # retain the small opening for small or dim markers.
        kernel=max(3,int(round(15*factor))) | 1
        groups=[]
        for size in sorted(set((3,kernel))):
            mask=cv2.morphologyEx(raw,cv2.MORPH_OPEN,np.ones((size,size),np.uint8))
            n,_,stats,_=cv2.connectedComponentsWithStats(mask,8)
            groups.extend(stats[1:n])
        for x,y,cw,ch,area in groups:
            if not (6*factor<=cw<=max_side*factor and 6*factor<=ch<=max_side*factor and
                    40*factor*factor<=area<=max_area*factor*factor and .55<=cw/ch<=1.8 and
                    area/(cw*ch)>.45 and .25*h<y<.8*h and
                    x>4*factor and y>4*factor and x+cw<w-4*factor and y+ch<h-4*factor):
                continue
            candidate=(int(x),int(y),int(cw),int(ch),int(area))
            matches=[]
            for i,(px,py,pw,ph,pa) in enumerate(candidates):
                overlap=max(0,min(x+cw,px+pw)-max(x,px))*max(0,min(y+ch,py+ph)-max(y,py))
                if overlap/(cw*ch+pw*ph-overlap)>.35:matches.append(i)
            if len(matches)>1:
                return _unknown('overlapping sticker candidates are ambiguous')
            if matches:
                if area>candidates[matches[0]][4]:candidates[matches[0]]=candidate
            else:candidates.append(candidate)
    pairs=[]
    for a,b in itertools.combinations(candidates,2):
        a,b=sorted((a,b));x,y,cw,ch,area=a;X,Y,CW,CH,AREA=b
        sep=(X+CW/2)-(x+cw/2)
        area_ok = (.35 < area/AREA < 2.85) if adaptive_lighting else (.5 < area/AREA < 2)
        y_tolerance = .75 if adaptive_lighting else .6
        if not (30*factor<sep<200*factor and abs((y+ch/2)-(Y+CH/2))<max(ch,CH)*y_tolerance and area_ok):continue
        if max_face_brightness > 90:
            rim_width=max(1,int(round(5*factor)))
            margin=max(1,int(round(3*factor)))
            valid_rims=True
            for mx,my,mw,mh,_ in (a,b):
                if my-margin-rim_width<0 or my+mh+margin+rim_width>h:
                    valid_rims=False;break
                rims=(gray[my-margin-rim_width:my-margin,mx:mx+mw],
                      gray[my+mh+margin:my+mh+margin+rim_width,mx:mx+mw])
                rim_limit = min(145, max(110, float(np.mean(gray[my:my+mh,mx:mx+mw]))-30)) if adaptive_lighting else 110
                if any(not rim.size or float(np.mean(rim<rim_limit))<.6 for rim in rims):
                    valid_rims=False;break
            if not valid_rims:continue
        l=x+cw;r=X;t=max(0,max(y,Y)-int(8*factor));bt=min(h,min(y+ch,Y+CH)+int(8*factor))
        if l>=r or t>=bt:continue
        interior=gray[t:bt,l:r]
        interior_limit = max_face_brightness if max_face_brightness > 90 else 85
        if not interior.size or float(np.mean(interior<interior_limit)) <= .65:
            continue
        # A dark stripe between reflections is not enough: the cube face
        # must continue below the pair. Use a separation-scaled, central
        # patch to reject bright arms, openings and background reflections.
        left=int(x+cw/2+sep*.2); right=int(X+CW/2-sep*.2)
        mid_y=((y+ch/2)+(Y+CH/2))/2
        top=int(mid_y+sep*.2); bottom=int(mid_y+sep*.4)
        sticker_level=min(float(np.mean(gray[y:y+ch,x:x+cw])),
                          float(np.mean(gray[Y:Y+CH,X:X+CW])))
        # A few pixels can fall beyond the sensor's bottom edge due to
        # component rounding. Still require the dark patch in all visible rows.
        if y0+h == frame.shape[0] and h < bottom <= h+8 and h-top >= (bottom-top)*.75:
            bottom = h
        elif y0+h == frame.shape[0] and h < bottom <= h+35 and h-top >= 8:
            upper_top=int(mid_y-sep*.4); upper_bottom=int(mid_y-sep*.2)
            if left<0 or right>w or upper_top<0 or upper_bottom>h or left>=right or upper_top>=upper_bottom:
                continue
            upper=gray[upper_top:upper_bottom,left:right]
            if (not upper.size or float(np.mean(upper<max_face_brightness)) < .8 or
                    float(np.mean(upper)) > sticker_level-35):
                continue
            bottom=h
        if left<0 or right>w or top<0 or bottom>h or left>=right or top>=bottom:
            continue
        under=gray[top:bottom,left:right]
        # A dark face may be lit above the old fixed 90 threshold. Require
        # both absolute darkness and clear contrast with the marker patches.
        if (under.size and float(np.mean(under<max_face_brightness)) >= .8 and
                (max_face_brightness == 90 or float(np.mean(under)) <= sticker_level-35)):
            pairs.append((a,b))
    if len(pairs)!=1:return _unknown('no unique white-sticker pair')
    a,b=pairs[0]
    points=[[x0+p[0]+p[2]/2,y0+p[1]+p[3]/2] for p in (a,b)]
    return {'status':'candidate','sticker_centers_px':points,
            'cube_face_center_px':[(points[0][0]+points[1][0])/2,(points[0][1]+points[1][1])/2],
            'scope':'projected sticker midpoint, not cube 3D center','motion_authorized':False}


def yellow_band(frame, roi=None):
    """Find a unique yellow component in a caller-selected region.

    The caller should crop to the known arm region: box brown/yellow and screens
    are easily confused with the band. Reject fragmented or competing blobs.
    """
    if not _image(frame):return _unknown('missing BGR frame')
    x0,y0,w,h=_rect(roi,frame.shape)
    crop=frame[y0:y0+h,x0:x0+w];hsv=cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(hsv,(18,100,75),(40,255,255))
    mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
    n,_,stats,cents=cv2.connectedComponentsWithStats(mask,8)
    comps=[]
    for idx,(x,y,cw,ch,area) in enumerate(stats[1:n],1):
        if area>=max(80,w*h*.0005) and area<=w*h*.18 and cw>=6 and ch>=6:
            comps.append((int(area),idx,int(x),int(y),int(cw),int(ch)))
    if not comps:return _unknown('yellow band not found')
    comps.sort(reverse=True)
    if len(comps)>1 and comps[1][0]>.55*comps[0][0]:return _unknown('multiple yellow candidates')
    area,i,x,y,cw,ch=comps[0];cent=cents[i]
    if x<=0 or y<=0 or x+cw>=w or y+ch>=h:return _unknown('yellow component clipped')
    return {'status':'candidate','center_px':[x0+float(cent[0]),y0+float(cent[1])],
            'bbox_px':[x0+x,y0+y,cw,ch], 'area_px':area,
            'scope':'color blob center, not pad contact point','motion_authorized':False}


def side_supported_face(frame, roi=None):
    """Propose a horizontal dark-to-light lower-edge interval in side view.

    Works only if a reasonably horizontal dark face edge and bright support are
    both visible within the ROI. This does not identify the object or prove
    support/contact. It rejects clipped or competing candidate edges.
    """
    if not _image(frame):return _unknown('missing BGR frame')
    x0,y0,w,h=_rect(roi,frame.shape)
    if w<200 or h<100:return _unknown('ROI too small')
    gray=cv2.cvtColor(frame[y0:y0+h,x0:x0+w],cv2.COLOR_BGR2GRAY)
    factor=frame.shape[1]/1280.0
    minw=max(35,int(100*factor));maxw=int(430*factor);close=max(3,int(25*factor))
    choices=[]
    for y in range(max(25,int(h*.45)),h-21):
        above=np.mean(gray[y-25:y-4,:],axis=0);below=np.mean(gray[y+5:y+20,:],axis=0)
        raw=((above<65)&(below>85)).astype(np.uint8)
        row=cv2.morphologyEx(raw[None,:],cv2.MORPH_CLOSE,np.ones((1,close),np.uint8))[0]
        n,_,stats,_=cv2.connectedComponentsWithStats(row[None,:],8)
        for x,_,cw,_,area in stats[1:n]:
            if minw<=cw<=maxw and x>0 and x+cw<w-1:
                ratio=float(np.mean(raw[x:x+cw]))
                if ratio>=.70:
                    # A stickered black cube has a substantial dark face above
                    # its lower edge, not just a printed black line on the box.
                    top=max(0,y-int(cw*.45)); region=gray[top:y-25,x:x+cw]
                    dark=float(np.mean(region<85)) if region.size else 0
                    if dark>.55:choices.append((ratio*cw,y,int(x),int(cw),dark))
    if not choices:return _unknown('no visible supported dark face edge')
    choices.sort(reverse=True);best=choices[0]
    for candidate in choices[1:]:
        overlap=max(0,min(best[2]+best[3],candidate[2]+candidate[3])-max(best[2],candidate[2]))
        if candidate[0]>.8*best[0] and overlap<.5*min(best[3],candidate[3]):
            return _unknown('multiple possible dark face edges')
    _,y,x,cw,dark=best
    return {'status':'candidate','bottom_edge_px':[[x0+x,y0+y],[x0+x+cw,y0+y]],
            'face_horizontal_center_px':x0+x+cw/2,'dark_fraction':dark,
            'scope':'dark-to-light image edge; physical support and object identity unverified',
            'motion_authorized':False}




def red_band(frame, roi=None):
    """Find a unique red component in a caller-selected known arm region."""
    if not _image(frame):return _unknown('missing BGR frame')
    x0,y0,w,h=_rect(roi,frame.shape)
    hsv=cv2.cvtColor(frame[y0:y0+h,x0:x0+w],cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(hsv,(0,65,45),(12,255,255)) | cv2.inRange(hsv,(170,65,45),(180,255,255))
    mask=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8))
    n,_,stats,cents=cv2.connectedComponentsWithStats(mask,8);comps=[]
    for idx,(x,y,cw,ch,area) in enumerate(stats[1:n],1):
        if area>=max(80,w*h*.0005) and area<=w*h*.5 and cw>=6 and ch>=6:
            comps.append((int(area),idx,int(x),int(y),int(cw),int(ch)))
    if not comps:return _unknown('red band not found')
    comps.sort(reverse=True)
    if len(comps)>1 and comps[1][0]>.55*comps[0][0]:return _unknown('multiple red candidates')
    area,i,x,y,cw,ch=comps[0];cent=cents[i]
    if x<=0 or y<=0 or x+cw>=w or y+ch>=h:return _unknown('red component clipped')
    return {'status':'candidate','center_px':[x0+float(cent[0]),y0+float(cent[1])],
            'bbox_px':[x0+x,y0+y,cw,ch],'area_px':area,
            'scope':'color blob center, not pad contact point','motion_authorized':False}


def front_image_alignment(frame, red_roi, yellow_roi, cube_roi=None):
    """Propose a horizontal discrepancy between markings in a single frame."""
    cube=front_sticker_pair(frame,cube_roi)
    red=red_band(frame,red_roi);yellow=yellow_band(frame,yellow_roi)
    if any(item['status']!='candidate' for item in (cube,red,yellow)):
        return {'status':'unknown','reason':'at least one marking unavailable',
                'cube':cube,'red':red,'yellow':yellow,'motion_authorized':False}
    midpoint=[(red['center_px'][j]+yellow['center_px'][j])/2 for j in (0,1)]
    return {'status':'candidate','cube':cube,'red':red,'yellow':yellow,
            'projected_band_midpoint_px':midpoint,
            'horizontal_delta_px':cube['cube_face_center_px'][0]-midpoint[0],
            'scope':'2D marking offset only; physical centering and identities unverified',
            'motion_authorized':False}



class YellowBandTracker:
    """Track a previously visually identified yellow component in bounded ROIs.

    The seed ROI is supplied by the caller and does not prove identity. Loss or
    ambiguity is latched; create a new tracker after a fresh observation. Frame
    arrival times and pixel similarity do not establish exposure freshness.
    """
    def __init__(self, seed_roi, half_width, half_height, max_step_px):
        if (type(half_width) is not int or type(half_height) is not int or
                not 8<=half_width<=500 or not 8<=half_height<=500 or
                isinstance(max_step_px,bool) or not isinstance(max_step_px,(int,float)) or
                not math.isfinite(max_step_px) or not 0<max_step_px<=min(half_width,half_height)):
            raise ValueError('invalid bounded tracker limits')
        self.seed_roi=seed_roi;self.half_width=half_width;self.half_height=half_height
        self.max_step_px=float(max_step_px);self.center=None;self.initial_area=None;self.state='new'
    def _lost(self, reason):
        self.state='lost'
        return {'status':'lost','reason':reason,'motion_authorized':False}
    def initialize(self, frame):
        if self.state!='new':return self._lost('tracker already initialized')
        try: result=yellow_band(frame,self.seed_roi)
        except ValueError as exc:return self._lost(str(exc))
        if result['status']!='candidate':return self._lost(result['reason'])
        self.center=result['center_px'];self.initial_area=result['area_px'];self.state='tracking'
        return dict(result,status='tracking',exposure_freshness='unknown')
    def step(self, frame):
        if self.state!='tracking':return {'status':'lost','reason':'tracker is not active','motion_authorized':False}
        if not _image(frame):return self._lost('missing BGR frame')
        x=int(round(self.center[0]))-self.half_width;y=int(round(self.center[1]))-self.half_height
        roi=(x,y,2*self.half_width,2*self.half_height)
        try:result=yellow_band(frame,roi)
        except ValueError as exc:return self._lost(str(exc))
        if result['status']!='candidate':return self._lost(result['reason'])
        center=result['center_px']
        if math.hypot(center[0]-self.center[0],center[1]-self.center[1])>self.max_step_px:
            return self._lost('yellow component exceeded displacement limit')
        if not .35<=result['area_px']/self.initial_area<=2.8:
            return self._lost('yellow component area changed excessively')
        self.center=center
        return dict(result,status='tracking',exposure_freshness='unknown')
