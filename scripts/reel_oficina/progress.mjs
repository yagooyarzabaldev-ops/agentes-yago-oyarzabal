// Optional phase metadata for the real command wrapped by marketing.telemetry.
// No simulated activity, prompts, command lines or environment values are logged.
import fs from 'node:fs';

export function briefProgressTask(task){
  if(typeof task!=='string')return '';
  return task.split(/\r?\n/,1)[0]
    .replace(/(?:sk-[\w-]+|bearer\s+\S+|(?:api[_-]?key|token|secret|password)\s*[:=]\s*\S+)/gi,'[dato omitido]')
    .replace(/\b[A-Za-z0-9_+/=-]{48,}\b/g,'[dato omitido]')
    .replace(/[\x00-\x1f]/g,'').trim().slice(0,160);
}
export function reportProgress(task){
  const destination=process.env.MARKETING_PROGRESS_FILE,brief=briefProgressTask(task);
  if(!destination)return false;
  if(!brief)return false;
  const temporary=destination+'.'+process.pid+'.tmp';
  try{
    fs.writeFileSync(temporary,JSON.stringify({task:brief})+'\n',{encoding:'utf8',mode:0o600});
    fs.renameSync(temporary,destination);
    return true;
  }catch{return false;}
  finally{try{fs.unlinkSync(temporary);}catch{}}
}
