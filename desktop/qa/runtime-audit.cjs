'use strict';
// Read-only local application checks. Never print credentials or business rows.
const fs=require('node:fs'),path=require('node:path'),{createHash}=require('node:crypto');
const directory=path.resolve(__dirname,'../dist/acceptance-20261112');fs.mkdirSync(directory,{recursive:true});
async function main(){
  const root=path.join(process.env.LOCALAPPDATA,'OfferDesktop');
  const settingsBytes=fs.readFileSync(path.join(root,'settings.json'));
  const settings=JSON.parse(settingsBytes),runtime=JSON.parse(fs.readFileSync(path.join(root,'runtime.json')));
  const base=`http://127.0.0.1:${runtime.server_port}`;
  const login=await fetch(base+'/api/login',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:'admin',password:settings.admin_password}),signal:AbortSignal.timeout(10000)});
  if(!login.ok)throw Error('Local authentication failed');const {token}=await login.json();
  const endpoints=['/api/health','/api/collect/nodes','/api/collect/tasks?page=1&page_size=1',
    '/api/candidates?page=1&page_size=1','/api/resume/persons?page=1&page_size=1',
    '/api/resume/inbox?page=1&page_size=1','/api/resume/ocr/queue','/api/company/brands',
    '/api/company/schedule/config','/api/search/schedule/config','/api/desktop/settings','/api/desktop/media/sources'];
  const results=[];
  // Serial local reads avoid a burst on the application backend.
  for(const endpoint of endpoints){
    const response=await fetch(base+endpoint,{headers:{Authorization:`Bearer ${token}`},signal:AbortSignal.timeout(10000)});
    const data=await response.json();
    results.push({endpoint,status:response.status,keys:Object.keys(data),
      ...(Array.isArray(data.items)?{returned_items:data.items.length}:{}),
      ...(typeof data.total==='number'?{total:data.total}:{}),
      ...(endpoint==='/api/collect/nodes'?{nodes:(data.items||[]).map(x=>({node_id:x.node_id,online:x.online,caps:x.caps}))}:{}),
      ...(endpoint==='/api/desktop/settings'?{configured:data.configured,ocr_configured:!!data.values?.ocr_service_url}:{}),
      ...(endpoint==='/api/desktop/media/sources'?{sources:data.items}:{}),
      ...(endpoint.endsWith('/config')?{enabled:data.enabled??data.config?.enabled}:{}),
    });
  }
  const unauthorized=await fetch(base+'/api/desktop/settings');
  const pages=[];for(const route of ['/boss/data','/collect','/company/watch','/company/jobs','/company/docs','/resume/people','/resume/inbox','/media/douyin','/media/weibo','/media/toutiao','/media/baidu','/settings']){
    const response=await fetch(base+route);const html=await response.text();
    pages.push({route,status:response.status,desktop_bootstrap:html.includes('window.__offerDesktop=true')});
  }
  const report={at:new Date().toISOString(),read_only:true,checks:results,pages,unauthorized_settings_status:unauthorized.status,
    settings_sha256:createHash('sha256').update(settingsBytes).digest('hex').toUpperCase()};
  fs.writeFileSync(path.join(directory,'runtime-audit.json'),JSON.stringify(report,null,2));
  console.log(JSON.stringify(report));
}
main().catch(error=>{console.error(error.message);process.exitCode=1;});
