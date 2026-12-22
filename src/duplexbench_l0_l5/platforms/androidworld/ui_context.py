"""Workspace evidence from visible UI ownership and geometric coverage."""

def system_panel_visible(elements, screen_size):
    width, height = screen_size
    if width <= 0 or height <= 0:
        return False
    rectangles = []
    visible_packages = set()
    central_control = False
    for element in elements:
        get = element.get if isinstance(element, dict) else lambda k, default=None:getattr(element,k,default)
        if get('is_visible', True) is False:
            continue
        if get('package_name'):
            visible_packages.add(get('package_name'))
        if get('package_name') != 'com.android.systemui':
            continue
        box = get('bbox_pixels')
        if box is None:
            continue
        value = box.get if isinstance(box, dict) else lambda k:getattr(box,k)
        x1,x2=max(0,value('x_min')),min(width,value('x_max'))
        y1,y2=max(0,value('y_min')),min(height,value('y_max'))
        if get('is_clickable', False) and y2>height*0.25 and y1<height*0.75:
            central_control = True
        if x2>x1 and y2>y1:
            rectangles.append((x1,x2,y1,y2))
    # Union area prevents nested accessibility nodes from inflating coverage.
    xs=sorted({x for rect in rectangles for x in rect[:2]})
    area=0
    for left,right in zip(xs,xs[1:]):
        spans=sorted((y1,y2) for x1,x2,y1,y2 in rectangles if x1<right and x2>left)
        end=0;length=0
        for y1,y2 in spans:
            length+=max(0,y2-max(y1,end));end=max(end,y2)
        area+=(right-left)*length
    # Ordinary status/navigation bars occupy much less than this fraction.
    return area/(width*height)>=0.15 or (visible_packages == {'com.android.systemui'} and central_control)
