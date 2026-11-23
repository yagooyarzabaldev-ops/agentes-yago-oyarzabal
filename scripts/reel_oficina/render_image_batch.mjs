// Opaque image inserts in one reusable browser/page; local files only.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import {fileURLToPath,pathToFileURL} from 'node:url';
import {createRequire} from 'node:module';
import {spawn,spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {reportProgress} from './progress.mjs';

const argv=process.argv.slice(2),arg=(name,fallback)=>{const i=argv.indexOf('--'+name);return i<0?fallback:argv[i+1];};
if(argv.includes('--help')){
  console.log('node render_image_batch.mjs --config JSON --output DIR --playwright-module PACKAGE_JSON --browser EXE [--stills] [--sample-count 1|3] [--ffmpeg EXE] [--ffprobe EXE]');
  process.exit(0);
}
for(const name of ['config','output','playwright-module','browser'])if(!arg(name))throw Error('Missing --'+name);
const configPath=path.resolve(arg('config')),out=path.resolve(arg('output')),stills=argv.includes('--stills');
const config=JSON.parse(fs.readFileSync(configPath,'utf8').replace(/^\uFEFF/,''));
const fps=Number(config.fps??30),sampleCount=Number(arg('sample-count',1));
if(!Number.isInteger(fps)||fps<1||fps>120)throw Error('Use an integer fps from 1 to 120');
if(![1,3].includes(sampleCount))throw Error('--sample-count must be 1 or 3');
if(!Array.isArray(config.assets)||!config.assets.length)throw Error('No configured assets');
const template=path.join(path.dirname(fileURLToPath(import.meta.url)),'image_action.html');
const hash=file=>crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const manifest=path.join(out,stills?'preflight.json':'inserts.json');
if(fs.existsSync(manifest))throw Error('Manifest exists; use a new output directory');
const ids=new Set();
const assets=config.assets.map(item=>{
  if(typeof item.id!=='string'||!/^[a-zA-Z0-9_-]+$/.test(item.id)||ids.has(item.id))throw Error('Asset IDs must be unique and safe');
  ids.add(item.id);
  const file=path.resolve(path.dirname(configPath),item.file),duration=Number(item.duration??1.6),frames=Math.round(duration*fps);
  if(!fs.statSync(file).isFile())throw Error('Missing image: '+file);
  if(!Number.isFinite(duration)||frames<2||Math.abs(duration*fps-frames)>1e-6)throw Error('Duration must be an exact positive frame count');
  const label=item.label??item.title??'',detail=item.detail??'';
  if(typeof label!=='string'||typeof detail!=='string'||(label+' '+detail).trim().split(/\s+/).filter(Boolean).length>8)throw Error('Use at most eight words across string label/detail');
  const dest=path.join(out,item.id+'.mp4'),paramsFile=path.join(out,item.id+'.json');
  if(fs.existsSync(dest)||fs.existsSync(paramsFile))throw Error('Asset output exists; use a new output directory: '+item.id);
  return {item,file,duration,frames,dest,paramsFile,params:{image_url:pathToFileURL(file).href,duration,camera:item.camera,action:item.action,accent:item.accent??'#91e2c0',label,detail}};
});
fs.mkdirSync(out,{recursive:true});
const {chromium}=createRequire(path.resolve(arg('playwright-module')))('playwright-core');
const started=performance.now(),records=[],errors=[];
const browser=await chromium.launch({headless:true,executablePath:arg('browser'),args:['--hide-scrollbars','--disable-background-timer-throttling','--disable-renderer-backgrounding','--force-color-profile=srgb']});
let page;
function probe(file){
  const result=spawnSync(arg('ffprobe','ffprobe'),['-v','error','-count_frames','-select_streams','v:0','-show_entries','stream=width,height,avg_frame_rate,nb_read_frames,nb_frames,duration','-of','json',file],{encoding:'utf8',windowsHide:true,maxBuffer:1024*1024});
  if(result.error||result.status!==0)throw Error(result.error?.message||result.stderr);
  return JSON.parse(result.stdout).streams[0];
}
try{
  page=await browser.newPage({viewport:{width:1080,height:1920},deviceScaleFactor:1});
  page.on('pageerror',error=>errors.push(error.message));
  await page.route(/^https?:\/\//,route=>route.abort());
  const cdp=await page.context().newCDPSession(page);
  for(const asset of assets){
    const {item,file,duration,frames,dest,paramsFile,params}=asset,assetStarted=performance.now();
    const label=String(item.label||item.title||item.id.replace(/^\d+-/,'').replaceAll('-',' '));
    const ordinal=records.length+1;
    reportProgress(`${stills?'Preparando vista de':'Animando'} ${label} · imagen ${ordinal}/${assets.length}`);
    fs.writeFileSync(paramsFile,JSON.stringify(params,null,2)+'\n',{flag:'wx'});
    const errorsBefore=errors.length;
    // Distinct query forces the same page to reload the template between assets.
    await page.goto(pathToFileURL(template).href+'?asset='+encodeURIComponent(item.id)+'#p='+encodeURIComponent(JSON.stringify(params)),{waitUntil:'load'});
    await page.waitForFunction(()=>window.__mgReady||window.__mgError,null,{timeout:45000});
    const templateError=await page.evaluate(()=>window.__mgError||null);if(templateError)throw Error(item.id+': '+templateError);
    const review=[];
    const sampleFrames=new Set(sampleCount===1?[Math.floor(frames/2)]:[Math.min(frames-1,Math.round(.1*fps)),Math.floor(frames/2),frames-1]);
    const encoder=stills?null:spawn(arg('ffmpeg','ffmpeg'),['-hide_banner','-loglevel','error','-f','image2pipe','-vcodec','mjpeg','-framerate',String(fps),'-i','pipe:0','-an','-c:v','libx264','-threads','2','-preset','veryfast','-crf','18','-pix_fmt','yuv420p','-movflags','+faststart','-n',dest],{windowsHide:true,stdio:['pipe','ignore','pipe']});
    let encoderError='';encoder?.stderr.on('data',data=>encoderError+=data.toString());
    const completion=encoder?once(encoder,'close'):null;
    let seekMs=0,screenshotMs=0;
    try{
      const indices=stills?[...sampleFrames]:Array.from({length:frames},(_,i)=>i);
      for(const frame of indices){
        const t=performance.now();
        const current=await page.evaluate(time=>{window.MG.seek(time);return window.__imageActionReview;},frame/fps);
        const s=performance.now();seekMs+=s-t;
        const capture=await cdp.send('Page.captureScreenshot',{format:'jpeg',quality:95,fromSurface:true,optimizeForSpeed:true});
        const buffer=Buffer.from(capture.data,'base64');screenshotMs+=performance.now()-s;
        if(sampleFrames.has(frame)){const name=`${item.id}-${String(frame).padStart(4,'0')}.jpg`;fs.writeFileSync(path.join(out,name),buffer,{flag:'wx'});review.push({frame,time:frame/fps,file:name,...current});}
        if(encoder&&!encoder.stdin.write(buffer))await once(encoder.stdin,'drain');
      }
      if(encoder){encoder.stdin.end();const[code]=await completion;if(code!==0)throw Error(encoderError||'FFmpeg failed');}
    }catch(error){encoder?.kill();throw error;}
    if(errors.length>errorsBefore)throw Error(errors.slice(errorsBefore).join('\n'));
    reportProgress(stills?`Verificando rótulos de ${label}`:`Verificando ${frames} fotogramas de ${label}`);
    const video=stills?null:probe(dest);
    if(video&&(Number(video.nb_read_frames)!==frames||video.width!==1080||video.height!==1920||video.avg_frame_rate!==`${fps}/1`))throw Error('Unexpected output format or frame count: '+item.id);
    const record={id:item.id,file,source_sha256:hash(file),frames,fps,duration:frames/fps,camera:{type:item.camera,range:[0,duration]},context_action:{parameters:item.action,range:[.1,duration-1/fps]},independent_actions:2,unobscured_by_transitions:true,interpretation:'Illustration, not execution evidence',informative_label:{label:params.label,detail:params.detail},insert:stills?null:dest,insert_sha256:stills?null:hash(dest),video,review,render_method:'One browser/page; deterministic MG.seek; opaque JPEG95 to H264',performance:{wall_seconds:(performance.now()-assetStarted)/1000,seek_seconds:seekMs/1000,screenshot_seconds:screenshotMs/1000}};
    records.push(record);fs.writeFileSync(manifest,JSON.stringify(records,null,2)+'\n');
    reportProgress(`Imagen ${ordinal}/${assets.length} verificada: ${label}`);
    console.log(`${item.id}: ${stills?review.length+' stills':frames+' frames'} / ${record.performance.wall_seconds.toFixed(1)} s`);
  }
}finally{
  if(page&&!page.isClosed())await page.close({runBeforeUnload:false});
  await browser.close();
  console.log(`Batch closed; ${records.length}/${assets.length} assets; total ${((performance.now()-started)/1000).toFixed(1)} s`);
}
