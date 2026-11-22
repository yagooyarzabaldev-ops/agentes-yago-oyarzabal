"""Documentary image compositor. Media and timing are supplied by a private plan.

Adapted from the locally authored V16 compositor. No audio processing, external
services, generated faces, or embedded personal-media paths. Archive layouts use
the photograph as a single plane: camera motion never animates a person's face.
"""
from pathlib import Path
import bisect,json,math,sys
import cv2
import numpy as np
from PIL import Image,ImageDraw,ImageFont

BASE=Path(__file__).resolve().parent
FPS=30
FONT='C:/Windows/Fonts/BOD_B.TTF'
SERIF='C:/Windows/Fonts/BOD_B.TTF'
BODY='C:/Windows/Fonts/GOTHICB.TTF'
CREAM=(242,233,214)
AMBER=(219,174,94)

def read(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def ease(x):
    x=float(np.clip(x,0,1));return x*x*(3-2*x)

class Video:
    def __init__(self,path):
        self.cap=cv2.VideoCapture(str(path),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
        self.fps=self.cap.get(cv2.CAP_PROP_FPS)
        self.count=int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT));self.last=-2;self.image=None
        if self.count<1:raise RuntimeError('Video unavailable: '+str(path))
    def get(self,t):
        frame=max(0,min(self.count-1,int(t*self.fps+1e-4)))
        if frame==self.last:return self.image.copy()
        if frame!=self.last+1:self.cap.set(cv2.CAP_PROP_POS_FRAMES,frame)
        ok,image=self.cap.read()
        if not ok:raise RuntimeError('Unable to decode source frame '+str(frame))
        self.last=frame;self.image=image
        return image.copy()
    def close(self):self.cap.release()

class Film:
    def __init__(self,edit,width=1080):
        self.edit=read(edit) if not isinstance(edit,dict) else edit
        self.shots=self.edit['shots'];self.duration=self.edit['duration']
        assert 0<self.duration<=180 and self.edit['fps']==FPS
        self.w=width;self.h=round(width*16/9);self.scale=width/1080
        self.starts=[s['start'] for s in self.shots]
        self.inv={x['index']:x for x in self.edit['sources']}
        self.prepared={x['asset_id']:x for x in self.edit['assets']}
        self.images={};self.videos={};self.texts={};self.surfaces={}
        x=np.linspace(-1,1,self.w)[None,:];y=np.linspace(-1,1,self.h)[:,None]
        self.vignette=(1-.08*(x*x+y*y))[:,:,None].astype(np.float32)
        self.vignette_mask=cv2.cvtColor(np.uint8(np.clip(self.vignette[:,:,0]*255,0,255)),cv2.COLOR_GRAY2BGR)
        rng=np.random.default_rng(11027)
        self.grains=[rng.normal(0,.40,(self.h,self.w,1)).astype(np.float32) for _ in range(6)]
        self.grain_layers=[np.repeat(np.rint(g).astype(np.int16),3,axis=2) for g in self.grains]
        self.dark=np.zeros((self.h,self.w,3),np.uint8)
        self.dark[:]=[16,18,20]
        self.paper=self.dark.copy();self.paper[:]=[194,218,233]
        self.paper=np.uint8(np.clip(self.paper.astype(np.float32)+rng.normal(0,1.8,(self.h,self.w,1)),0,255))
        self.lut=np.arange(256,dtype=np.float32)/255
        self.lut=np.uint8(np.clip((self.lut**.96*.97+.014)*255,0,255))
        # Fixed, monotonic shadow curve for the genuinely backlit source16.
        # The same curve acts on RGB; highlights are essentially unchanged.
        signal=np.arange(256,dtype=np.float32)/255
        lift=.065*(1-np.exp(-signal/.025))*np.exp(-(signal/.30)**2)
        self.backlight_lut=np.uint8(np.round(np.clip(signal+lift,0,1)*255))
        self.cables=None
        self.blur_cache={}
        for s in self.shots:
            assert s['duration']>0 and s['start']>=0
        assert abs(sum(s['duration'] for s in self.shots)-self.duration)<.001

    def image(self,asset):
        if asset not in self.images:
            path=self.prepared[asset]['prepared_path']
            im=cv2.imread(str(path))
            if im is None:raise RuntimeError('Missing prepared image '+str(path))
            box=self.prepared[asset].get('render_crop')
            if box:
                x0,y0,x1,y1=box
                im=im[y0:y1,x0:x1]
            self.images[asset]=self.grade(im)
        return self.images[asset]

    def source(self,s,local):
        if s.get('asset'):return self.image(s['asset'])
        key=s['source']
        if key not in self.videos:self.videos[key]=Video(self.inv[key]['path'])
        when=s['in']+local
        when=max(s.get('handle_min',0),min(s.get('handle_max',1e9),when))
        im=self.videos[key].get(when)
        exposure=s.get('exposure_gamma')
        if exposure:
            # Exposure correction for the real dark stage recording precedes
            # the same print grade used by all sources.
            curve=np.uint8(np.clip((np.arange(256)/255)**exposure*255,0,255))
            im=cv2.LUT(im,curve)
        if s.get('lift_backlight'):
            im=cv2.LUT(im,self.backlight_lut)
        box=s.get('crop')
        for region in s.get('crops',[]):
            if when>=region['start']:box=region['crop']
        if box:
            x0,y0,x1,y1=box;h,w=im.shape[:2]
            im=im[round(y0*h):round(y1*h),round(x0*w):round(x1*w)]
        return self.grade(im)

    def archive(self,im,q,shot,document=False):
        """Whole archival object over an optical surround with separate motion.

        Slow lateral travel and opposite background drift establish depth while
        preserving the original image, its proportions, faces and paper edges.
        """
        key=shot.get('asset',str(shot['index']))
        if key not in self.blur_cache:
            tiny=cv2.resize(im,(48,64),interpolation=cv2.INTER_AREA)
            tiny=cv2.GaussianBlur(tiny,(0,0),5)
            bg=self.cover(tiny,1.14)
            bg=cv2.addWeighted(bg,.23,self.dark,.77,0)
            self.blur_cache[key]=bg
        p=ease(q);direction=1 if shot['index']%2 else -1
        tx=direction*(p-.5)*self.w*.018
        out=(self.dark.copy() if document else
             cv2.warpAffine(self.blur_cache[key],np.float32([[1,0,-tx],[0,1,0]]),
                            (self.w,self.h),borderMode=cv2.BORDER_REFLECT_101))
        ih,iw=im.shape[:2]
        maxh=self.h*shot.get('archive_height',.70 if document else .68)
        maxw=self.w*shot.get('archive_width',.90)
        scale=min(maxw/iw,maxh/ih)*(1+.025*p)
        rw=max(1,round(iw*scale));rh=max(1,round(ih*scale))
        pic=cv2.resize(im,(rw,rh),interpolation=cv2.INTER_CUBIC)
        x=round((self.w-rw)/2+tx)
        y=round(self.h*shot.get('archive_center',.47)-rh/2+(p-.5)*self.h*.008)
        # A broad soft shadow belongs to the photograph plane, not a white frame.
        # Only the soft shadow is evaluated at quarter resolution. The photograph
        # and every video frame remain at the requested native output raster.
        divisor=4
        mask=np.zeros((max(1,self.h//divisor),max(1,self.w//divisor)),np.uint8)
        cv2.rectangle(mask,((x+round(8*self.scale))//divisor,(y+round(12*self.scale))//divisor),
                      ((x+rw+round(8*self.scale))//divisor,(y+rh+round(12*self.scale))//divisor),150,-1)
        mask=cv2.GaussianBlur(mask,(0,0),max(.5,12*self.scale/divisor))
        mask=cv2.resize(mask,(self.w,self.h),interpolation=cv2.INTER_LINEAR)
        out=cv2.multiply(out,cv2.cvtColor(255-mask,cv2.COLOR_GRAY2BGR),scale=1/255)
        x0=max(0,x);y0=max(0,y);x1=min(self.w,x+rw);y1=min(self.h,y+rh)
        out[y0:y1,x0:x1]=pic[y0-y:y1-y,x0-x:x1-x]
        return out

    def grade(self,im):
        out=cv2.LUT(im,self.lut)
        # One subtle print-like grade; preserve real colored stage lighting.
        out=cv2.addWeighted(out,.94,cv2.cvtColor(cv2.cvtColor(out,cv2.COLOR_BGR2GRAY),cv2.COLOR_GRAY2BGR),.06,0)
        return out

    def cover(self,im,zoom=1,focus=(.5,.5)):
        ih,iw=im.shape[:2]
        scale=max(self.w/iw,self.h/ih)*zoom
        rw=max(self.w,round(iw*scale));rh=max(self.h,round(ih*scale))
        out=cv2.resize(im,(rw,rh),interpolation=cv2.INTER_CUBIC)
        x=round((rw-self.w)*focus[0]);y=round((rh-self.h)*focus[1])
        x=max(0,min(rw-self.w,x));y=max(0,min(rh-self.h,y))
        return out[y:y+self.h,x:x+self.w].copy()

    def contain(self,im,q,paper=False):
        out=self.paper.copy() if paper else self.dark.copy()
        ih,iw=im.shape[:2]
        available_w=self.w*(.98 if paper else 1.)
        available_h=self.h*(.84 if paper else .90)
        scale=min(available_w/iw,available_h/ih)*(1+.018*q)
        rw,rh=round(iw*scale),round(ih*scale)
        picture=cv2.resize(im,(rw,rh),interpolation=cv2.INTER_CUBIC)
        x=(self.w-rw)//2;y=round(self.h*.46-rh/2)
        if not paper:
            # Real imagery provides a subdued optical surround, no artificial scenery.
            tiny=cv2.resize(im,(32,32));blur=cv2.GaussianBlur(tiny,(0,0),5)
            out=np.uint8(cv2.resize(blur,(self.w,self.h))*.30+out*.48)
        shadow=max(2,round(8*self.scale))
        if paper:cv2.rectangle(out,(x+shadow,y+shadow),(x+rw+shadow,y+rh+shadow),(10,10,10),-1)
        if paper:
            border=max(2,round(9*self.scale))
            cv2.rectangle(out,(x-border,y-border),(x+rw+border,y+rh+border),(220,233,243),-1)
        x0=max(0,x);y0=max(0,y);x1=min(self.w,x+rw);y1=min(self.h,y+rh)
        out[y0:y1,x0:x1]=picture[y0-y:y1-y,x0-x:x1-x]
        return out

    def portrait(self,im,q,shot):
        height=round(self.h*shot.get('window_height',.90))
        width=round(self.w*shot.get('window_width',1.0))
        top=round((self.h-height)*.40)
        left=(self.w-width)//2
        ih,iw=im.shape[:2];scale=max(width/iw,height/ih)*(1+shot.get('zoom',.012)*q)
        rw,rh=round(iw*scale),round(ih*scale)
        pic=cv2.resize(im,(rw,rh),interpolation=cv2.INTER_CUBIC)
        first=shot.get('focus',[.5,.4]);last=shot.get('focus_end',first)
        fx,fy=[a+(b-a)*ease(q) for a,b in zip(first,last)]
        x=max(0,min(rw-width,round((rw-width)*fx)))
        y=max(0,min(rh-height,round((rh-height)*fy)))
        tiny=cv2.resize(im,(32,32));blur=cv2.GaussianBlur(tiny,(0,0),5)
        out=np.uint8(cv2.resize(blur,(self.w,self.h))*.25+self.dark*.55)
        out[top:top+height,left:left+width]=pic[y:y+height,x:x+width]
        return out

    def document_pan(self,im,q,shot):
        out=self.paper.copy();ih,iw=im.shape[:2]
        width=round(self.w*shot.get('document_scale',2.25));height=round(ih*width/iw)
        picture=cv2.resize(im,(width,height),interpolation=cv2.INTER_CUBIC)
        progress=shot.get('document_pan_start',0)+(shot.get('document_pan_end',1)-shot.get('document_pan_start',0))*ease(q)
        x=round((width-self.w)*progress);y=round(self.h*.44-height/2)
        y0=max(0,y);y1=min(self.h,y+height)
        out[y0:y1]=picture[y0-y:y1-y,x:x+self.w]
        return out

    def raw_shot(self,index,t):
        s=self.shots[index];local=t-s['start'];q=np.clip(local/s['duration'],0,1)
        im=self.source(s,local)
        if s.get('asset_crop'):
            x0,y0,x1,y1=s['asset_crop'];ih,iw=im.shape[:2]
            im=im[round(y0*ih):round(y1*ih),round(x0*iw):round(x1*iw)]
        layout=s.get('layout','contain')
        if layout=='cover':
            focus=s.get('focus',[.5,.45]);end=s.get('focus_end',focus)
            focus=[a+(b-a)*ease(q) for a,b in zip(focus,end)]
            if s.get('focus_keys'):
                keys=s['focus_keys'];when=s['in']+local
                focus=[float(np.interp(when,[k[0] for k in keys],[k[1] for k in keys])),.5]
            image=self.cover(im,1+s.get('zoom',.035)*q,focus)
        elif layout=='portrait':image=self.portrait(im,q,s)
        elif layout in ('archive','document'):image=self.archive(im,q,s,layout=='document')
        elif layout=='document_pan':image=self.document_pan(im,q,s)
        else:image=self.contain(im,q,paper=layout=='paper')
        if layout not in ('paper','document_pan'):image=cv2.multiply(image,self.vignette_mask,scale=1/255)
        return image

    def transition(self,a,b,q,kind):
        # Avoid a fractional last-frame crop/blur or a nonzero mask at edges.
        if q<=0:return a.copy()
        if q>=1:return b.copy()
        q=ease(q)
        if kind in ('cut','continuity'):return a if q<.5 else b
        if kind=='optical_match':
            # Small real-camera-like reframing of the two source frames only.
            # At most3% scale and1.2% lateral travel; no face deformation.
            def optical(im,zoom,shift):
                matrix=np.float32([[zoom,0,(1-zoom)*self.w*.5+shift],
                                   [0,zoom,(1-zoom)*self.h*.5]])
                return cv2.warpAffine(im,matrix,(self.w,self.h),
                    flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REFLECT_101)
            aa=optical(a,1+.03*q,-.012*self.w*q)
            bb=optical(b,1+.03*(1-q),.012*self.w*(1-q))
            out=cv2.addWeighted(aa,1-q,bb,q,0)
            sigma=.9*self.scale*math.sin(math.pi*q)**2
            if sigma>.12:out=cv2.GaussianBlur(out,(5,5),sigma)
            return out
        if kind=='focus_pull':
            # Defocus the outgoing plane, then bring the incoming photo into focus.
            # A restrained optical transition with no flash, icon or rotation.
            sigma=5*self.scale*math.sin(math.pi*q)
            aa=cv2.GaussianBlur(a,(0,0),max(.1,sigma*q))
            bb=cv2.GaussianBlur(b,(0,0),max(.1,sigma*(1-q)))
            return cv2.addWeighted(aa,1-q,bb,q,0)
        if kind=='luma_reveal':
            # Incoming photographic light guides a soft optical dissolve.
            # Blur the luminance field spatially so no hard shapes or edges
            # are introduced; the image content supplies the entire mask.
            small=cv2.resize(cv2.cvtColor(b,cv2.COLOR_BGR2GRAY),
                (64,max(16,round(64*self.h/self.w))),interpolation=cv2.INTER_AREA)
            light=cv2.GaussianBlur(small.astype(np.float32)/255,(0,0),3)
            light=cv2.resize(light,(self.w,self.h),interpolation=cv2.INTER_LINEAR)
            strength=.8*math.sin(math.pi*q)**2
            alpha=np.clip(q+(light-.5)*strength,0,1)
            return cv2.blendLinear(a,b,1-alpha,alpha)
        if kind=='film_wipe':
            line=(q*1.2-.1)*self.w
            alpha=np.clip((line-np.arange(self.w))/max(1,self.w*.05)+.5,0,1)[None,:,None]
            out=a*(1-alpha)+b*alpha
            glow=np.exp(-((np.arange(self.w)-line)/(self.w*.035))**2)[None,:,None]
            return np.uint8(np.clip(out+glow*np.array([8,18,25]),0,255))
        if kind=='aperture':
            y,x=np.mgrid[0:self.h,0:self.w];dist=np.sqrt((x-self.w*.5)**2+(y-self.h*.43)**2)
            radius=q*self.h*.85
            alpha=np.clip((radius-dist)/(self.w*.035)+.5,0,1)[:,:,None]
            return np.uint8(a*(1-alpha)+b*alpha)
        if kind=='push':
            shift=round((1-q)*self.w*.06)
            moved=cv2.warpAffine(b,np.float32([[1,0,shift],[0,1,0]]),(self.w,self.h),borderMode=cv2.BORDER_REFLECT_101)
            return cv2.addWeighted(a,1-q,moved,q,0)
        out=cv2.addWeighted(a,1-q,b,q,0)
        if kind=='warm_bloom':
            light=math.sin(math.pi*q)**4*.12
            out=np.uint8(np.clip(out.astype(np.float32)*(1+light)+np.array([4,7,10])*light,0,255))
        return out

    def glyph(self,text,size,font,color,max_width=.88,align='center'):
        key=(text,size,font,color,max_width,align)
        if key in self.texts:return self.texts[key]
        px=max(9,round(size*self.scale));f=ImageFont.truetype(font,px)
        scratch=Image.new('RGBA',(self.w,self.h));draw=ImageDraw.Draw(scratch)
        lines=text.split('\n')
        while max(draw.textbbox((0,0),line,font=f)[2] for line in lines)>self.w*max_width:
            px-=1;f=ImageFont.truetype(font,px)
        lineheight=round(px*1.16);height=lineheight*len(lines)+round(12*self.scale)
        tile=Image.new('RGBA',(self.w,height));draw=ImageDraw.Draw(tile)
        for n,line in enumerate(lines):
            box=draw.textbbox((0,0),line,font=f);length=box[2]-box[0]
            x=(self.w-length)//2 if align=='center' else round(self.w*.07)
            y=n*lineheight-box[1]
            draw.text((x+1,y+2),line,font=f,fill=(0,0,0,130),stroke_width=0)
            draw.text((x,y),line,font=f,fill=tuple(color)+(255,))
        rgba=np.array(tile);self.texts[key]=rgba
        return rgba

    def place_text(self,out,text,y,size=52,font=BODY,color=CREAM,alpha=1,align='center'):
        rgba=self.glyph(text,size,font,tuple(color),align=align)
        y=round(y*self.h);h=min(rgba.shape[0],self.h-y)
        if h<1:return
        a=rgba[:h,:,3:4].astype(np.float32)/255*alpha
        out[y:y+h]=np.uint8(out[y:y+h]*(1-a)+rgba[:h,:,:3][:,:,::-1]*a)

    def overlays(self,frame,t):
        for item in self.edit.get('titles',[]):
            local=t-item['start'];duration=item['duration']
            if not 0<=local<duration:continue
            alpha=min(ease(local/.30),ease((duration-local)/.3))
            y=item['y']+.006*(1-ease(local/.6))
            if item.get('motion')=='reveal':
                enter=float(np.clip(item.get('reveal_duration',.55),.25,.9))
                progress=ease(local/enter)
                alpha=min(progress,ease((duration-local)/.3))
                #6–12pixels at1080x1920, scaled consistently for preview.
                travel=float(np.clip(item.get('reveal_px',10),6,12))
                y=item['y']+travel/1920*(1-progress)
            if item.get('gradient'):
                g0,g1,strength=item['gradient']
                y0=max(0,min(self.h,round(self.h*g0)))
                y1=max(y0,min(self.h,round(self.h*g1)))
                if y1>y0:
                    ramp=np.linspace(0,1,y1-y0,dtype=np.float32)
                    edge=np.clip(np.minimum(ramp,1-ramp)/.28,0,1)
                    mask=(edge*edge*(3-2*edge)*float(np.clip(strength,0,1))*alpha)[:,None,None]
                    frame[y0:y1]=np.uint8(frame[y0:y1].astype(np.float32)*(1-mask))
            if item.get('panel'):
                y0=round(self.h*item['panel'][0]);y1=round(self.h*item['panel'][1])
                frame[y0:y1]=np.uint8(frame[y0:y1]*(1-.78*alpha))
            if item.get('shade'):
                y0=round(self.h*(item['y']-.025));y1=round(self.h*min(.97,item['y']+.16))
                frame[y0:y1]=np.uint8(frame[y0:y1]*.65)
            self.place_text(frame,item['text'],y,
                item.get('size',60),{'display':FONT,'serif':SERIF,'body':BODY}[item.get('font','display')],
                tuple(item.get('color',CREAM)),alpha,item.get('align','center'))
        return frame

    def render(self,t):
        index=max(0,min(len(self.shots)-1,bisect.bisect_right(self.starts,t)-1))
        # Each source time advances through the entire centered overlap. No replay.
        edge=None
        for candidate in (index,index+1):
            if 0<candidate<len(self.shots):
                shot=self.shots[candidate];duration=shot.get('transition_duration',.4)
                if shot.get('transition','dissolve') in ('cut','continuity'):duration=0
                if duration and abs(t-shot['start'])<=duration/2:
                    edge=(candidate,duration);break
        if edge:
            nxt,duration=edge;q=(t-self.shots[nxt]['start'])/duration+.5
            a=self.raw_shot(nxt-1,t);b=self.raw_shot(nxt,t)
            frame=self.transition(a,b,q,self.shots[nxt].get('transition','dissolve'))
        else:frame=self.raw_shot(index,t)
        frame=cv2.add(frame,self.grain_layers[round(t*FPS)%6],dtype=cv2.CV_8U)
        frame=self.overlays(frame,t)
        if t<.18:frame=np.uint8(frame*(.3+.7*ease(t/.18)))
        if t>self.duration-.7:frame=np.uint8(frame*ease((self.duration-t)/.7))
        return frame

    def close(self):
        for video in self.videos.values():video.close()
