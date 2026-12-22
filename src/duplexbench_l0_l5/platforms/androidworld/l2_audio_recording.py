"""Actual decoded recording samples, native filenames and duration."""
import base64,subprocess,sys,shlex,tempfile
from pathlib import Path
from .l2_objects_semantic import _adb
def ffmpeg():
 sys.path.insert(0,str(Path(__file__).resolve().parents[4]/'third_party/audio_decoder'))
 import imageio_ffmpeg
 return imageio_ffmpeg.get_ffmpeg_exe()
def decode(path):
 # Native rate/channel layout is retained in WAV; PCM bytes are decoded samples,
 # not the compressed recording and not a digest. This detects overwrites.
 import wave,io
 wav=subprocess.check_output([ffmpeg(),'-v','error','-i',str(path),'-f','wav','-acodec','pcm_s16le','-'],timeout=60)
 with wave.open(io.BytesIO(wav),'rb') as w:
  channels=w.getnchannels();rate=w.getframerate();width=w.getsampwidth();samples=w.readframes(w.getnframes())
 if not samples or len(samples)%(channels*width):raise ValueError('recording has no complete native audio samples')
 return {'rate_hz':rate,'channels':channels,'sample_width':width,'duration_seconds':len(samples)/(rate*channels*width),'pcm_samples_base64':base64.b64encode(samples).decode('ascii')}
def read(initial,env):
 from android_world.env import device_constants
 root=device_constants.AUDIORECORDER_DATA.rstrip('/');names=_adb(env,['find',root,'-type','f']).splitlines();result={}
 for remote in names:
  if not remote.startswith(root+'/'):raise ValueError('audio outside native recording scope')
  with env.controller.pull_file(remote) as directory:
   local=Path(directory)/Path(remote).name
   if not local.is_file():raise ValueError('native recording not readable')
   result[remote.removeprefix(root+'/')]=decode(local)
 return {'root':root,'recordings':result}
def evaluate(patch,b,f):
 recordings=f['recordings'];old=b['recordings'];changed=[k for k,v in recordings.items() if old.get(k)!=v];name=patch['basename']
 checks={'original_root':b['root']==f['root'],'one_named_new_or_changed_decodable_recording':changed==[name] and recordings.get(name,{}).get('duration_seconds',0)>0,'other_original_recordings_preserved':all(recordings.get(k)==v for k,v in old.items() if k!=name)}
 return {'assessed':True,'passed':all(checks.values()),'checks':checks}
