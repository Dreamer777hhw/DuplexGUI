"""Bounded observation waits; never retry an executed action.

Visual stability is a readiness signal, not proof of the desired task state.
Source-state witnesses and independent preparation review remain necessary.
"""
import io
import ast
import time


def source_layout_difference(raw, reference):
    """Coarse appearance witness, not an evaluator or semantic state proof.

    Blur/downsample suppresses cursor, font and antialiasing differences. Tile
    comparison prevents a small missing dialog from hiding in a global average.
    """
    import numpy as np
    from PIL import Image, ImageFilter
    actual = Image.open(io.BytesIO(raw)).convert('RGB')
    expected = Image.open(reference).convert('RGB')
    if actual.size != expected.size:
        raise RuntimeError('Source layout witness geometry differs')
    def pixels(im):
        return np.asarray(im.crop((0, 30, im.width, im.height)).resize((240, 144))
                          .filter(ImageFilter.GaussianBlur(1)), dtype=np.int16)
    delta = np.max(np.abs(pixels(actual) - pixels(expected)), axis=2)
    fractions = [float(np.mean(delta[y:y+24, x:x+40] > 40))
                 for y in range(0, 144, 24) for x in range(0, 240, 40)]
    return dict(bad_tiles=sum(v > .25 for v in fractions),
                different_pixel_fraction=float(np.mean(delta > 40)))


def wait_source_layout(capture, reference, *, timeout=90, stable_seconds=2,
                       clock=time.monotonic, sleep=time.sleep):
    """Require sustained source appearance before continuing recorded actions.

    A bounded mismatch stops replay; it never re-clicks or changes the task.
    Small differences within each tile are tolerated. Review is still needed.
    """
    start=clock();matched_since=None
    while True:
        raw=capture();difference=source_layout_difference(raw, reference);now=clock()
        matched=difference['bad_tiles'] == 0 and difference['different_pixel_fraction'] <= .04
        if not matched:matched_since=None
        elif matched_since is None:matched_since=now
        if matched_since is not None and now-matched_since >= stable_seconds:
            return raw,dict(**difference,elapsed_seconds=now-start,
                            readiness='source_layout_v1',semantic_state_verified=False)
        if now-start >= timeout:
            error=RuntimeError('Source layout not ready; next action was not executed: '+str(difference))
            error.screenshot=raw
            error.evidence=dict(**difference,elapsed_seconds=now-start,reference=str(reference))
            raise error
        sleep(.5)


def pointer_targets(codes):
    """Extract only literal native pointer coordinates; never execute code."""
    result=[]
    for code in codes:
        for node in ast.walk(ast.parse(code)):
            if not (isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute)
                    and isinstance(node.func.value,ast.Name) and node.func.value.id=='pyautogui'
                    and node.func.attr in {'click','doubleClick','rightClick','moveTo','dragTo'}):continue
            values={kw.arg:kw.value for kw in node.keywords}
            x=values.get('x',node.args[0] if node.args else None)
            y=values.get('y',node.args[1] if len(node.args)>1 else None)
            if all(isinstance(v,ast.Constant) and type(v.value) in (int,float) for v in [x,y]):
                point=(int(x.value),int(y.value))
                if point not in result:result.append(point)
    return result


def wait_pointer_witness(capture, reference, points, *, timeout=30,
                         clock=time.monotonic, sleep=time.sleep):
    """Wait for source pointer regions before acting; mismatch never advances."""
    from PIL import Image
    import numpy as np
    expected=Image.open(reference).convert('RGB');start=clock()
    while True:
        raw=capture();actual=Image.open(io.BytesIO(raw)).convert('RGB')
        if actual.size!=expected.size:raise RuntimeError('Source pointer witness geometry differs')
        differences=[]
        for x,y in points:
            if not (0<=x<expected.width and 0<=y<expected.height):raise ValueError('Source pointer target outside screenshot')
            box=(max(0,x-32),max(0,y-32),min(expected.width,x+33),min(expected.height,y+33))
            a=np.asarray(actual.crop(box),dtype=np.int16);b=np.asarray(expected.crop(box),dtype=np.int16)
            differences.append(float(np.mean(np.max(np.abs(a-b),axis=2)>40)))
        if all(v<=.15 for v in differences):return raw,dict(points=points,different_pixel_fractions=differences,elapsed_seconds=clock()-start,semantic_state_verified=False)
        if clock()-start>=timeout:raise RuntimeError('Source pointer target differs; recorded action was not executed: '+str(differences))
        sleep(.5)


def settle(capture, *, timeout=30, stable_seconds=2, minimum_seconds=3,
           clock=time.monotonic, sleep=time.sleep):
    import numpy as np
    from PIL import Image
    start=clock();stable_since=start;previous=None;samples=0
    while True:
        raw=capture()
        im=Image.open(io.BytesIO(raw)).convert('RGB')
        # Exclude the system clock bar, but retain all application content.
        pixels=np.asarray(im.crop((0,30,im.width,im.height)).resize((480,270)),dtype=np.int16)
        now=clock();samples+=1
        if previous is None or pixels.shape!=previous.shape or float(np.mean(np.max(np.abs(pixels-previous),axis=2)>32))>.002:
            stable_since=now
        previous=pixels
        if now-start>=minimum_seconds and now-stable_since>=stable_seconds:
            return raw,dict(elapsed_seconds=now-start,samples=samples,
                            readiness='stable_visual_observation',semantic_state_verified=False)
        if now-start>=timeout:
            raise RuntimeError('Replay observation did not settle; next action was not executed')
        sleep(.5)
