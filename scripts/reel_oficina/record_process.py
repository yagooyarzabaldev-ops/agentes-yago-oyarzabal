"""Record the real desktop while production runs; a STOP file ends gracefully."""
import argparse
import datetime
import json
from pathlib import Path
import subprocess
import time

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--output',required=True)
p.add_argument('--fps',type=int,default=15)
a=p.parse_args()
out=Path(a.output).resolve();out.mkdir(parents=True,exist_ok=True)
stop=out/'STOP'
if stop.exists() or list(out.glob('pantalla-*.mkv')):
    raise SystemExit('Use an empty recording directory')
log=(out/'recording.log').open('wb')
command=['ffmpeg','-hide_banner','-loglevel','warning','-f','gdigrab','-framerate',str(a.fps),'-draw_mouse','1','-i','desktop','-an','-c:v','libx264','-threads','2','-preset','ultrafast','-crf','22','-pix_fmt','yuv420p','-f','segment','-segment_time','300','-reset_timestamps','1',str(out/'pantalla-%03d.mkv')]
start=datetime.datetime.now(datetime.timezone.utc).isoformat()
proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=log)
record={'method':'FFmpeg gdigrab desktop recording in real elapsed time','started_at':start,'pid':proc.pid,'fps':a.fps,'audio':False,'segmented':True,'capture_scope':'User-requested production screen; no reconstruction'}
report=out/'recording.json';report.write_text(json.dumps(record,indent=2),encoding='utf-8')
print('Desktop recording started',flush=True)
try:
    while proc.poll() is None and not stop.exists():time.sleep(.5)
finally:
    if proc.poll() is None:
        proc.stdin.write(b'q\n');proc.stdin.flush()
    proc.wait(timeout=30);log.close()
    record.update(finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),exit_code=proc.returncode)
    report.write_text(json.dumps(record,indent=2),encoding='utf-8')
if proc.returncode:raise SystemExit(proc.returncode)
