"""Extract source-linked scene, subtitle and transition samples from a real MP4.

Sampling is evidence for a visual review, not a claim to have watched or listened
to the entire film. Run after render, then inspect the generated contact sheets.
"""
import argparse
import hashlib
import json
from pathlib import Path
import cv2
from PIL import Image, ImageDraw, ImageFont


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan',type=Path,required=True)
    p.add_argument('--video',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    plan=json.loads(args.plan.read_text(encoding='utf-8-sig'))
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
    samples=[]
    for i,s in enumerate(plan['shots']):
        samples.append(dict(kind='scene',index=i,time=s['start']+s['duration']*.5,
                            asset=s.get('asset'),source=s.get('source'),layout=s['layout']))
        td=s.get('transition_duration',0)
        if i and td and s.get('transition')!='cut':
            for j,q in enumerate((.15,.5,.85)):
                samples.append(dict(kind='transition',index=i*3+j,
                                    time=s['start']+(q-.5)*td,transition=s['transition']))
        for j,q in enumerate((.2,.8)):
            samples.append(dict(kind='motion',index=i*2+j,time=s['start']+s['duration']*q))
    for t in range(int(plan['duration'])+1):
        samples.append(dict(kind='coverage',index=t,time=float(t)))
    cv2.setNumThreads(1)
    cap=cv2.VideoCapture(str(args.video),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    fps=cap.get(cv2.CAP_PROP_FPS);count=int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or fps<=0 or count!=plan['total_frames']:
        cap.release()
        raise ValueError('Expected the complete, readable final export with all planned frames')
    if abs(fps-plan['fps'])>.0001:
        cap.release()
        raise ValueError('Export fps differs from the source plan')
    targets={}
    for sample in samples:
        sample['frame']=min(count-1,round(sample['time']*fps))
        sample['time']=sample['frame']/fps
        targets.setdefault(sample['frame'],[]).append(sample)
    for n in range(count):
        ok=cap.grab()
        if not ok:raise RuntimeError(f'Decode ended at {n} of {count}')
        if n not in targets:continue
        ok,frame=cap.retrieve()
        if not ok:raise RuntimeError(f'Could not retrieve {n}')
        for sample in targets[n]:
            path=out/f"{sample['kind']}_{sample['index']:03}.jpg"
            if not cv2.imwrite(str(path),frame,[cv2.IMWRITE_JPEG_QUALITY,92]):
                raise OSError(f'Could not write {path}')
            sample['file']=path.name
    cap.release()
    font=ImageFont.truetype('C:/Windows/Fonts/segoeui.ttf',17)
    sheets=[]
    for kind in ('scene','transition','coverage'):
        selected=[s for s in samples if s['kind']==kind]
        for offset in range(0,len(selected),12):
            page=selected[offset:offset+12]
            sheet=Image.new('RGB',(1080,510*((len(page)+3)//4)),(15,15,17))
            draw=ImageDraw.Draw(sheet)
            for j,s in enumerate(page):
                im=Image.open(out/s['file']);im.thumbnail((270,480))
                x=j%4*270;y=j//4*510
                sheet.paste(im,(x,y))
                label=f"{s['index']:02} | {s['time']:.2f}s | {s.get('asset') or s.get('transition') or ''}"
                draw.text((x+5,y+484),label,fill='white',font=font)
            path=out/f'{kind}_contact_{offset//12+1}.jpg'
            sheet.save(path,quality=92);sheets.append(path.name)
    assets={a['asset_id']:a for a in plan['assets']}
    images=[]
    for s in plan['shots']:
        if not s.get('asset'):continue
        a=assets[s['asset']]
        digest=hashlib.sha256(Path(a['prepared_path']).read_bytes()).hexdigest()
        if digest!=a['prepared_sha256']:
            raise ValueError(f'Prepared asset changed: {s["asset"]}')
        images.append(dict(asset_id=s['asset'],source_sha256=a['source_sha256'],
                           rendered_asset_sha256=digest,file=a['prepared_path'],
                           start=s['start'],end=s['start']+s['duration'],
                           exported_sample=f"scene_{s['index']:03}.jpg"))
    motion=[]
    for i in range(len(plan['shots'])):
        a=cv2.imread(str(out/f'motion_{i*2:03}.jpg'))
        b=cv2.imread(str(out/f'motion_{i*2+1:03}.jpg'))
        diff=cv2.absdiff(a,b)
        motion.append(dict(shot=i,mean_absolute_pixel_difference=float(diff.mean()),
                           changed_pixel_fraction=float((diff.max(axis=2)>4).mean())))
    report=dict(video=str(args.video.resolve()),decoded_frames=count,fps=fps,
                samples=samples,contact_sheets=sheets,images=images,
                distinct_source_images=len({a['source_sha256'] for a in images}),
                motion_samples=motion,perceptual_review='pending',
                full_visual_playback=False,audio_listening=False)
    (out/'manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'frames':count,'samples':len(samples),'source_images':report['distinct_source_images'],'output':str(out)}))


if __name__=='__main__':main()
