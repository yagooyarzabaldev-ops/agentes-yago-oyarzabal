// Capture the local live office with reviewed camera paths. No external services.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {spawn,spawnSync} from 'node:child_process';
import {once} from 'node:events';
import {reportProgress,briefProgressTask} from './progress.mjs';

const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const argv=process.argv.slice(2);
const arg=(name,def)=>{const i=argv.indexOf('--'+name);return i<0?def:argv[i+1];};
const planPath=arg('plan'), output=arg('output');
if(!planPath||!output||!arg('playwright-module')||!arg('browser'))throw Error('Required: --plan JSON --output DIR --playwright-module PACKAGE_JSON --browser EXE');
const plan=JSON.parse(fs.readFileSync(planPath,'utf8').replace(/^\uFEFF/,''));
const fps=plan.fps||30, out=path.resolve(output), stills=argv.includes('--stills');
const endpoint=new URL(arg('endpoint','http://127.0.0.1:4178'));
if(!['127.0.0.1','localhost'].includes(endpoint.hostname))throw Error('Capture accepts loopback only');
if(!Array.isArray(plan.shots)||!plan.shots.length)throw Error('No shots');
const {chromium}=createRequire(path.resolve(arg('playwright-module')))('playwright-core');
fs.mkdirSync(out,{recursive:true});
const browser=await chromium.launch({headless:true,executablePath:arg('browser'),args:['--hide-scrollbars','--disable-background-timer-throttling']});
const errors=[],records=[];let page;const captureStarted=performance.now();
try{
  page=await browser.newPage({viewport:{width:1080,height:1920},deviceScaleFactor:1});
  page.on('pageerror',err=>errors.push(String(err)));
  // Serve only the production capture template and its public Three.js assets.
  // The backend remains the existing read-only office API; never serve the repo.
  await page.route('**/*',async route=>{
    const url=new URL(route.request().url());
    if(url.origin!==endpoint.origin)return route.abort();
    if(url.pathname.startsWith('/api/'))return route.continue();
    let local;
    if(url.pathname==='/scripts/reel_oficina/office_capture.html')local=path.join(root,url.pathname);
    else if(url.pathname.startsWith('/sites/oficina-agentes/dist/')){
      const asset=url.pathname.slice('/sites/oficina-agentes/dist/'.length);
      if(asset==='office-scene.js'||/^vendor\/[a-zA-Z0-9_.-]+\.js$/.test(asset))local=path.join(root,'sites/oficina-agentes/dist',asset);
    }
    if(!local)return route.abort();
    return route.fulfill({path:local,contentType:local.endsWith('.html')?'text/html':'text/javascript'});
  });
  await page.goto(endpoint.origin+'/scripts/reel_oficina/office_capture.html',{waitUntil:'domcontentloaded'});
  await page.waitForFunction(()=>window.OfficeCapture?.ready===true,{},{timeout:45000});
  const gpu=await page.evaluate(()=>{const gl=document.querySelector('canvas').getContext('webgl2');const ext=gl?.getExtension('WEBGL_debug_renderer_info');return ext?{vendor:gl.getParameter(ext.UNMASKED_VENDOR_WEBGL),renderer:gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)}:{renderer:'unavailable'};});
  console.log(JSON.stringify({startup_seconds:(performance.now()-captureStarted)/1000,gpu}));
  for(const shot of plan.shots){
    const shotStarted=performance.now();let cameraMs=0,screenshotMs=0;
    const names=await page.evaluate(()=>window.OfficeCapture.agents);
    const subject=names.find(agent=>agent.id===shot.agentId)?.name||'la oficina';
    const ordinal=records.length+1;
    const phase=briefProgressTask(shot.task||`${shot.agentId?'Acercando cámara a':'Recorriendo'} ${subject} · plano ${ordinal}/${plan.shots.length}`);
    const phasePublished=reportProgress(phase);
    if(!/^[a-zA-Z0-9_-]+$/.test(shot.id))throw Error('Unsafe shot id');
    const frames=Math.round(shot.duration*fps);
    if(frames<2||Math.abs(frames/fps-shot.duration)>1e-5)throw Error('Shot duration must match fps');
    const dest=path.join(out,shot.id+'.mp4');
    if(!stills&&fs.existsSync(dest))throw Error('Use a new output directory; file exists: '+dest);
    await page.evaluate(s=>window.OfficeCapture.shot(s),shot);
    if(phasePublished&&shot.agentId===process.env.MARKETING_PROGRESS_AGENT_ID){
      await page.waitForFunction(({task,runId})=>window.OfficeCapture.observedTask===task&&window.OfficeCapture.observedRunId===runId,
        {task:phase,runId:process.env.MARKETING_PROGRESS_RUN_ID},{timeout:6500});
    }
    const before=await page.evaluate(()=>window.OfficeCapture.evidence());
    const saved={id:shot.id,shot,frames,fps,before,samples:[]};
    const ffargs=['-hide_banner','-loglevel','error','-f','image2pipe','-vcodec','mjpeg','-framerate',String(fps),'-i','pipe:0','-an','-c:v','libx264','-threads','2','-preset','veryfast','-crf','17','-pix_fmt','yuv420p','-movflags','+faststart','-y',dest];
    const encoder=stills?null:spawn(arg('ffmpeg','ffmpeg'),ffargs,{windowsHide:true,stdio:['pipe','ignore','pipe']});
    let encodeError='';encoder?.stderr.on('data',d=>encodeError+=d.toString());
    const completion=encoder?once(encoder,'close'):null;
    const sampleFrames=new Set([0,Math.floor(frames/2),frames-1]);
    const indices=stills?[...sampleFrames]:Array.from({length:frames},(_,i)=>i);
    try{
      for(const frame of indices){
        const frameStarted=performance.now();
        await page.evaluate(t=>window.OfficeCapture.seek(t),frame/fps);
        const cameraFinished=performance.now();cameraMs+=cameraFinished-frameStarted;
        const buffer=await page.screenshot({type:'jpeg',quality:94});
        screenshotMs+=performance.now()-cameraFinished;
        if(sampleFrames.has(frame)){
          fs.writeFileSync(path.join(out,`${shot.id}-${String(frame).padStart(4,'0')}.jpg`),buffer);
          saved.samples.push({frame,evidence:await page.evaluate(()=>window.OfficeCapture.evidence())});
        }
        if(encoder&&!encoder.stdin.write(buffer))await once(encoder.stdin,'drain');
      }
      if(encoder){encoder.stdin.end();const [code]=await completion;if(code!==0)throw Error(encodeError);}
    }catch(err){encoder?.kill();throw err;}
    reportProgress(`${stills?'Verificando muestras de':`Verificando ${frames} fotogramas de`} ${subject} · plano ${ordinal}/${plan.shots.length}`);
    if(!stills){
      const result=spawnSync(arg('ffprobe','ffprobe'),['-v','error','-count_frames','-select_streams','v:0','-show_entries','stream=width,height,avg_frame_rate,nb_read_frames','-of','json',dest],{encoding:'utf8',windowsHide:true,maxBuffer:1024*1024});
      if(result.error||result.status!==0)throw Error(result.error?.message||result.stderr);
      saved.video=JSON.parse(result.stdout).streams[0];
      if(Number(saved.video.nb_read_frames)!==frames||saved.video.width!==1080||saved.video.height!==1920||saved.video.avg_frame_rate!==`${fps}/1`)throw Error('Unexpected captured video format or frame count');
    }
    saved.after=await page.evaluate(()=>window.OfficeCapture.evidence());
    if(!saved.after.connected)throw Error('Lost live signal before capture validation');
    saved.performance={wall_seconds:(performance.now()-shotStarted)/1000,camera_seconds:cameraMs/1000,screenshot_seconds:screenshotMs/1000,gpu};
    records.push(saved);
    fs.writeFileSync(path.join(out,'capture-evidence.json'),JSON.stringify({method:'Direct screenshots of the live local 3D office, frame sampled with a reviewed camera path; not wall-clock screen recording',plan:planPath,stills,records,errors},null,2));
    reportProgress(`Plano ${ordinal}/${plan.shots.length} guardado: ${subject}`);
    console.log(`${shot.id}: ${stills?'3 stills':frames+' frames'} complete (${saved.performance.wall_seconds.toFixed(1)} s)`);
  }
  if(errors.length)throw Error(errors.join('\n'));
}finally{
  const closeStarted=performance.now();
  // Release the long-lived event stream and WebGL objects before closing Chrome.
  if(page&&!page.isClosed()){try{await page.evaluate(()=>window.OfficeCapture?.dispose());}catch{}await page.close({runBeforeUnload:false});}
  await browser.close();
  console.log(`Browser closed in ${((performance.now()-closeStarted)/1000).toFixed(1)} s; total ${((performance.now()-captureStarted)/1000).toFixed(1)} s`);
}
