// Wall-clock recording of the project's own live office; isolated browser only.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';

const argv=process.argv.slice(2),arg=(name,fallback)=>{const i=argv.indexOf('--'+name);return i<0?fallback:argv[i+1];};
if(argv.includes('--help')){
  console.log('node record_office_live.mjs --output DIR --playwright-module PACKAGE_JSON --browser EXE [--ffmpeg EXISTING_EXE] [--endpoint http://127.0.0.1:4178] [--agent 08-publicador] [--stop-file PATH]');
  process.exit(0);
}
for(const name of ['output','playwright-module','browser'])if(!arg(name))throw Error('Missing --'+name);
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const out=path.resolve(arg('output')),stopFile=path.resolve(arg('stop-file',path.join(out,'STOP')));
const endpoint=new URL(arg('endpoint','http://127.0.0.1:4178')),preferred=arg('agent','08-publicador');
if(!['127.0.0.1','localhost'].includes(endpoint.hostname))throw Error('Use the local office endpoint');
if(!/^[a-zA-Z0-9_-]+$/.test(preferred))throw Error('Invalid preferred agent');
const manifest=path.join(out,'time-provenance.json'),evidenceFile=path.join(out,'live-events.jsonl');
if(fs.existsSync(manifest)||fs.existsSync(stopFile))throw Error('Use a new output directory and absent STOP file');
fs.mkdirSync(path.join(out,'raw'),{recursive:true});
const requireFrom=createRequire(path.resolve(arg('playwright-module'))),{chromium}=requireFrom('playwright-core');
if(arg('ffmpeg')){
  const executable=path.resolve(arg('ffmpeg'));if(!fs.statSync(executable).isFile())throw Error('Existing FFmpeg executable required');
  // Playwright's recorder resolves this executable internally. Override only its
  // in-memory registry entry for this isolated process; no library files change.
  const pwRoot=path.dirname(requireFrom.resolve('playwright-core/package.json'));
  const {registry}=requireFrom(path.join(pwRoot,'lib/server/registry/index.js'));
  const encoder=registry.findExecutable('ffmpeg');if(!encoder)throw Error('This Playwright version has no video encoder registry');
  encoder.executablePathOrDie=()=>executable;
}
const evidence={method:'Playwright BrowserContext.recordVideo of the local live office, driven by performance.now in real time',clock:'wall clock; no frame resampling, replay, historical snapshots or fabricated tasks',viewport:{width:1080,height:1920},start_utc:new Date().toISOString(),ready_utc:null,end_utc:null,recording:true,preferred_agent:preferred,stop_file:stopFile,video:null,errors:[]};
const save=()=>fs.writeFileSync(manifest,JSON.stringify(evidence,null,2)+'\n');save();
let stopping=false;process.on('SIGINT',()=>stopping=true);process.on('SIGTERM',()=>stopping=true);
const browser=await chromium.launch({headless:true,executablePath:arg('browser'),args:['--hide-scrollbars','--disable-background-timer-throttling','--disable-renderer-backgrounding','--force-color-profile=srgb']});
let context,page,video,failure=null,lastSignature='';
try{
  context=await browser.newContext({viewport:{width:1080,height:1920},deviceScaleFactor:1,recordVideo:{dir:path.join(out,'raw'),size:{width:1080,height:1920}}});
  page=await context.newPage();video=page.video();
  page.on('pageerror',error=>{evidence.errors.push({at:new Date().toISOString(),message:error.message});save();});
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
  await page.waitForFunction(()=>window.OfficeCapture?.ready||window.OfficeCapture?.error,null,{timeout:45000});
  const error=await page.evaluate(()=>window.OfficeCapture.error||null);if(error)throw Error(error);
  await page.evaluate(preferredAgent=>{
    const priority=[preferredAgent,'08-publicador','11-control-calidad','09-montaje','13-motion','10-musica','04-director-visual','12-referencias','02-guionista','01-trend-hunter','00-orquestador'];
    let selected=null,shotStarted=0,lastCamera=null,turn=0,frame=null,running=true,lastRender=0;
    window.__liveRecord={startedAt:new Date().toISOString(),selected:null,status:'live',lastError:null};
    function choose(now){
      const active=window.OfficeCapture.agents.filter(a=>a.status==='active'&&!/^Grabando oficina en tiempo real/i.test(a.task||''));
      active.sort((a,b)=>{const ai=priority.indexOf(a.id),bi=priority.indexOf(b.id);return (ai<0?99:ai)-(bi<0?99:bi);});
      if(active.some(a=>a.id===preferredAgent))return preferredAgent;
      if(now-shotStarted<8000&&active.some(a=>a.id===selected))return selected;
      if(!active.length)return null;
      if(now-shotStarted>=8000&&selected){const index=active.findIndex(a=>a.id===selected);return active[(index+1)%active.length].id;}
      return active[0].id;
    }
    function draw(now){
      if(!running)return;
      // Capture follows elapsed real time; display rendering may drop frames under load.
      if(now-lastRender<1000/24){frame=requestAnimationFrame(draw);return;}lastRender=now;
      try{
        const signal=window.OfficeCapture.evidence();
        if(!signal.connected||signal.last_signal_age_ms>6500){window.__liveRecord.status='signal-lost';frame=requestAnimationFrame(draw);return;}
        const next=choose(now);
        if(!shotStarted||next!==selected||now-shotStarted>=8000){
          selected=next;shotStarted=now;turn++;
          const from=lastCamera||{azimuth:29,elevation:38,zoom:1.15};
          window.OfficeCapture.shot({agentId:selected,duration:8,from,to:{azimuth:turn%2?42:29,elevation:36,zoom:selected?2.95:1.18},arrival:.3,holdDrift:2});
        }
        const rendered=window.OfficeCapture.seek((now-shotStarted)/1000);lastCamera=rendered.camera;
        window.__liveRecord={...window.__liveRecord,selected,status:'live',elapsedShotSeconds:(now-shotStarted)/1000,lastError:null};
      }catch(error){window.__liveRecord.status='signal-lost';window.__liveRecord.lastError=error.message;}
      frame=requestAnimationFrame(draw);
    }
    window.__stopLiveRecording=()=>{running=false;if(frame!==null)cancelAnimationFrame(frame);};
    frame=requestAnimationFrame(draw);
  },preferred);
  evidence.ready_utc=new Date().toISOString();save();
  console.log(JSON.stringify({recording:true,start_utc:evidence.start_utc,ready_utc:evidence.ready_utc,stop_file:stopFile,output:out}));
  while(!stopping&&!fs.existsSync(stopFile)){
    const snapshot=await page.evaluate(()=>{const e=window.OfficeCapture.evidence();return {at:new Date().toISOString(),live:window.__liveRecord,connected:e.connected,last_signal_age_ms:e.last_signal_age_ms,card:e.card,observed_run_id:window.OfficeCapture.observedRunId,latest_observation:e.history.at(-1)||null};});
    const signature=JSON.stringify({live:snapshot.live.selected,status:snapshot.live.status,card:snapshot.card,run:snapshot.observed_run_id,agents:snapshot.latest_observation?.agents.map(a=>({id:a.id,status:a.live_status,task:a.current_task,skill:a.current_skill}))});
    if(signature!==lastSignature){fs.appendFileSync(evidenceFile,JSON.stringify(snapshot)+'\n');lastSignature=signature;}
    await new Promise(resolve=>setTimeout(resolve,1000));
  }
}catch(error){failure=error;evidence.errors.push({at:new Date().toISOString(),message:error.message});}
finally{
  evidence.end_utc=new Date().toISOString();evidence.recording=false;
  if(page&&!page.isClosed()){try{await page.evaluate(()=>{window.__stopLiveRecording?.();window.OfficeCapture?.dispose();});}catch{}await page.close({runBeforeUnload:false});}
  if(context)await context.close();
  if(video){const destination=path.join(out,'Oficina_proceso_en_vivo.webm');await video.saveAs(destination);evidence.video=destination;await video.delete();}
  await browser.close();save();
  console.log(JSON.stringify({recording:false,video:evidence.video,end_utc:evidence.end_utc,errors:evidence.errors.length}));
}
if(failure)throw failure;
