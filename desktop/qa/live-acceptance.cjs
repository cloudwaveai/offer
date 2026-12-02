'use strict';
// One bounded task per allowed platform. Local API + read-only SQLite observation.
// Never unblocks a platform, retries an uncertain action, logs in or handles captcha.
const fs=require('node:fs'),path=require('node:path'),{spawnSync}=require('node:child_process');
const {DatabaseSync}=require('node:sqlite');
const output=path.resolve(__dirname,'../dist/acceptance-20261112');fs.mkdirSync(output,{recursive:true});
const root=path.join(process.env.LOCALAPPDATA,'OfferDesktop');
const configuration=JSON.parse(fs.readFileSync(path.join(root,'settings.json')));
const runtime=JSON.parse(fs.readFileSync(path.join(root,'runtime.json')));
const base=`http://127.0.0.1:${runtime.server_port}`;let token;
const report={started_at:new Date().toISOString(),keyword:'海力保险',results:[],current_task:null};
const db=new DatabaseSync(path.join(root,'media.sqlite3'),{readOnly:true});
function save(){fs.writeFileSync(path.join(output,'live-run.json'),JSON.stringify(report,null,2));}
async function request(url,body){
  const response=await fetch(base+url,{method:body===undefined?'GET':'POST',signal:AbortSignal.timeout(15000),
    headers:{'Content-Type':'application/json',...(token?{Authorization:`Bearer ${token}`}:{})},
    ...(body===undefined?{}:{body:JSON.stringify(body)})});
  if(!response.ok)throw Error(`Local API ${response.status} for ${url}`);
  return response.json();
}
async function run(platform){
  const source=(await request('/api/desktop/media/sources')).items.find(s=>s.platform===platform);
  if(!source?.worker_online||source.blocked||source.safety.next_task_at>Date.now()/1000||source.safety.hour_remaining<4){
    report.results.push({platform,status:'skipped',reason:'source_not_ready_or_protected'});save();return;
  }
  const options={strict_entity:false,sort:0,publish_time:0,max_items:12,max_scrolls:1};
  if(platform==='douyin')Object.assign(options,{sort:2,publish_time:7,max_items:10,max_scrolls:1});
  if(platform==='weibo')Object.assign(options,{max_items:20,max_scrolls:8});
  const task=await request('/api/desktop/media/tasks',{platform,keyword:report.keyword,options});
  report.current_task={id:task.id,platform};save();console.log(JSON.stringify({platform,task:task.id,status:'created'}));
  const deadline=Date.now()+26*60*1000;let previous='',pauseSent=false;
  while(true){
    db.exec('BEGIN');
    const current=db.prepare('SELECT * FROM tasks WHERE id=?').get(task.id);
    const rows=db.prepare('SELECT p.* FROM task_posts t JOIN posts p ON p.id=t.post_id WHERE t.task_id=? ORDER BY p.id')
      .all(task.id).map(row=>({...row,data:JSON.parse(row.data)}));
    db.exec('COMMIT');
    const progress=JSON.stringify({platform,task:task.id,status:current.status,collected:current.collected,reason:current.reason});
    if(progress!==previous){console.log(progress);previous=progress;}
    const later=rows.some(row=>Number(row.data.search_step||row.data.search_offset||0)>0);
    if(current.status==='running'&&!pauseSent&&(later||Date.now()>deadline)){
      pauseSent=true;await request(`/api/desktop/media/tasks/${task.id}/pause`,{});
    }
    if(!['pending','running'].includes(current.status)){
      fs.writeFileSync(path.join(output,`task-${task.id}.json`),JSON.stringify({...current,options:JSON.parse(current.options)},null,2));
      fs.writeFileSync(path.join(output,`posts-${task.id}.json`),JSON.stringify(rows,null,2));
      const response=await fetch(`${base}/api/desktop/media/export?platform=${platform}&task_id=${task.id}&include_duplicates=true`,{headers:{Authorization:`Bearer ${token}`},signal:AbortSignal.timeout(15000)});
      if(!response.ok)throw Error('Export failed');const file=path.join(output,`${platform}-${task.id}.csv`);
      fs.writeFileSync(file,Buffer.from(await response.arrayBuffer()));
      const checked=spawnSync('py',['-3.13','-X','utf8','-c',
        'import csv,json,sys; rows=list(csv.DictReader(open(sys.argv[1],encoding="utf-8-sig",newline=""))); print(json.dumps({"rows":len(rows),"links":len({r["原始链接"] for r in rows}),"all_have_content_link":all(r["内容"] and r["原始链接"] for r in rows)}))',file],{windowsHide:true,encoding:'utf8'});
      if(checked.status!==0)throw Error('CSV verification failed');const csv=JSON.parse(checked.stdout);
      const actions=db.prepare('SELECT kind,outcome,started_at,finished_at FROM safety_actions WHERE task_id=? ORDER BY id').all(task.id);
      if(csv.rows!==rows.length)throw Error('Export count mismatch');
      const result={platform,task_id:task.id,status:current.status,reason:current.reason,records:rows.length,
        new_records:current.saved,existing_records:current.duplicates,unique_ids:new Set(rows.map(r=>r.platform_id)).size,
        steps:[...new Set(rows.map(r=>r.data.search_step??r.data.search_offset))],pagination_passed:later,
        filters:options,actions,csv,paused_after_evidence:pauseSent};
      report.results.push(result);report.current_task=null;save();console.log(JSON.stringify(result));return;
    }
    await new Promise(resolve=>setTimeout(resolve,5000));
  }
}
async function main(){
  token=(await request('/api/login',{username:'admin',password:configuration.admin_password})).token;
  if(db.prepare('SELECT COUNT(*) AS n FROM tasks WHERE status IN (?,?)').get('pending','running').n)throw Error('Another media task is active; no new tasks were created');
  for(const platform of ['douyin','weibo','baidu'])await run(platform);
  report.finished_at=new Date().toISOString();save();
}
main().catch(error=>{report.error=error.message;save();console.error(error.message);process.exitCode=1;}).finally(()=>db.close());
