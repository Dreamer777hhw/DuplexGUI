"""Observe GIMP's open images, including unsaved layers, through its native PDB.

Pixel exports use an undisplayed duplicate. The original image, layer IDs,
filename and dirty flag are checked before/after, and never saved or modified.
Pixels are losslessly encoded observations, not hashes or screenshot guesses.
"""
import json
import re

from .l2_desktop_settings import guest_json


def read_sexp(text):
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|#\(|[()]|[^\s()]+', text)
    position = 0

    def item():
        nonlocal position
        if position >= len(tokens):
            raise ValueError('incomplete native GIMP observation')
        token = tokens[position]
        position += 1
        if token in {'(', '#('}:
            result = []
            while position < len(tokens) and tokens[position] != ')':
                result.append(item())
            if position >= len(tokens):
                raise ValueError('unterminated native GIMP observation')
            position += 1
            return result
        if token == ')':
            raise ValueError('unexpected native GIMP delimiter')
        if token.startswith('"'):
            return json.loads(token)
        if token in {'#t', '#f'}:
            return token == '#t'
        try:
            return int(token)
        except ValueError:
            try:
                return float(token)
            except ValueError:
                return token

    value = item()
    if position != len(tokens):
        raise ValueError('multiple native GIMP observations')
    return value


GUEST_OBSERVER = r'''
import subprocess,tempfile,pathlib,time,json,base64,zlib
from PIL import Image
root=pathlib.Path(tempfile.mkdtemp(prefix='duplex-gimp-observe-'))
q=lambda s:json.dumps(str(s),ensure_ascii=False)
# These are observation-only properties of the original images and layers.
metadata=''' + '"""' + r'''
(define (layer-state layer)
 (list layer (gimp-item-get-tattoo layer) (gimp-item-get-name layer)
  (gimp-drawable-width layer) (gimp-drawable-height layer)
  (gimp-drawable-offsets layer) (gimp-item-get-visible layer)
  (gimp-layer-get-opacity layer) (gimp-layer-get-mode layer)))
(define (image-state image)
 (list image (gimp-image-get-filename image) (gimp-image-base-type image)
  (gimp-image-width image) (gimp-image-height image)
  (gimp-image-is-dirty image)
  (map layer-state (vector->list (cadr (gimp-image-get-layers image))))))
''' + '"""' + r'''
images='(vector->list (cadr (gimp-image-list)))'
body=metadata+'(let* ((before (map image-state '+images+'))) '
body+='(for-each (lambda (image) (let* ((copy (car (gimp-image-duplicate image))) (layers (vector->list (cadr (gimp-image-get-layers copy))))) '
body+='(let loop ((ls layers) (index 0)) (if (not (null? ls)) (begin '
body+='(file-png-save-defaults RUN-NONINTERACTIVE copy (car ls) (string-append '+q(root/'image-')+' (number->string image) "-layer-" (number->string index) ".png") (string-append '+q(root/'image-')+' (number->string image) "-layer-" (number->string index) ".png")) '
body+='(loop (cdr ls) (+ index 1))))) '
body+='(let ((merged (car (gimp-image-merge-visible-layers copy CLIP-TO-IMAGE)))) '
body+='(file-png-save-defaults RUN-NONINTERACTIVE copy merged (string-append '+q(root/'image-')+' (number->string image) "-composite.png") (string-append '+q(root/'image-')+' (number->string image) "-composite.png"))) '
body+='(gimp-image-delete copy))) '+images+') '
body+='(call-with-output-file '+q(root/'state.sexp')+' (lambda (p) (write (list before (map image-state '+images+') (gimp-gimprc-query "theme")) p)))) '
body+='(call-with-output-file '+q(root/'ready')+' (lambda (p) (display "ready" p)))'
result=subprocess.run(['gimp','--no-splash','-b',body],capture_output=True,text=True,timeout=15)
deadline=time.monotonic()+30
while not (root/'ready').exists() and time.monotonic()<deadline:time.sleep(.05)
if not (root/'ready').exists():raise ValueError('GIMP native observation timed out: '+result.stderr[-500:])
pixels={}
for path in sorted(root.glob('*.png')):
 with Image.open(path) as image:
  rgba=image.convert('RGBA');pixels[path.stem]={'size':list(rgba.size),'rgba_zlib_base64':base64.b64encode(zlib.compress(rgba.tobytes())).decode('ascii'),'alpha_bbox':rgba.getchannel('A').getbbox()}
installed=sorted(p.name for rootpath in ['/usr/share/gimp/2.0/themes','/home/user/.config/GIMP/2.10/themes'] if pathlib.Path(rootpath).exists() for p in pathlib.Path(rootpath).iterdir() if p.is_dir())
output={'state':(root/'state.sexp').read_text(),'pixels':pixels,'installed_themes':installed}
import shutil
shutil.rmtree(root)
print(json.dumps(output))
'''


def read_gimp(env):
    raw = guest_json(env, GUEST_OBSERVER)
    before, after, theme = read_sexp(raw.pop('state'))
    if before != after:
        raise ValueError('GIMP observer changed original image state')
    images = []
    for value in before:
        identifier, filename, mode, width, height, dirty, layers = value
        images.append({
            'id': identifier, 'filename': filename[0], 'mode': mode[0],
            'width': width[0], 'height': height[0], 'dirty': dirty[0],
            'layers': [dict(zip(
                ['id', 'tattoo', 'name', 'width', 'height', 'offset', 'visible', 'opacity', 'mode'],
                [layer[0], layer[1][0], layer[2][0], layer[3][0], layer[4][0], layer[5], layer[6][0], layer[7][0], layer[8][0]],
            )) for layer in layers],
        })
    return {'images': images, 'theme': theme[0], **raw}
