'use strict';
const {app,BrowserWindow,WebContentsView,session}=require('electron');
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const {NativeBrowser}=require('../electron/native-browser.cjs');
const {BaiduNative}=require('../electron/baidu-native.cjs');
const {MediaGuards}=require('../electron/media-guard.cjs');
const {CommandChannel}=require('../electron/command-channel.cjs');
const {Views}=require('../electron/views.cjs');
const output=path.resolve(__dirname,'../dist/media-workflow-qa');
fs.mkdirSync(path.join(output,'profiles'),{recursive:true});
const profile=fs.mkdtempSync(path.join(output,'profiles/run-'));
app.setPath('userData',profile);app.enableSandbox();
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
app.commandLine.appendSwitch('disable-background-networking');
const productionPacing=process.argv.includes('--production-pacing');
const baiduOnly=process.argv.includes('--baidu-only');
const report={profile,local_only:true,production_pacing:productionPacing,baidu_only:baiduOnly,fulfilled:[],denied:[]};
let window,channel,guards;const pages=new Map(),browsers=new Map();let clock=Date.now();

function card(role,index){
  const id=String(9000000000000000000n+BigInt(index));
  if(role==='toutiao')return `<article class="cs-card"><div class="cs-card-content"><div class="cs-header"><div class="text-xl"><a href="https://www.toutiao.com/article/${id}/">本地测试 ${index}</a></div></div><div>测试摘要 ${index}<span class="text-ellipsis">本地来源</span><span class="text-ellipsis">今天</span></div></div></article>`;
  if(role==='douyin')return `<div id="waterfall_item_${id}"><div class="search-result-card"><span class="TtoFOFHo">${index%2?'图文':'视频'}</span><div class="d1M9CJkV">本地测试 ${index}</div><span class="ZZUGohYq">本地作者</span><span class="Dp8LSWfW">1天前</span></div></div>`;
  if(role==='baidu')return `<div class="result"><h3><a href="https://source.example/local/${index}">本地测试 ${index}</a></h3><div class="c-abstract">测试摘要 ${index}</div></div>`;
  return `<div class="card9">本地测试 ${index}</div>`;
}
function fixture(role,url){
  if(role==='baidu'&&url.searchParams.get('wd')==='本地限速'&&url.searchParams.get('pn')==='10'){
    return {html:'<!doctype html><meta charset="utf-8"><body>访问过于频繁，请稍后再试</body>',status:429,headers:{'Retry-After':'7200'}};
  }
  if(role==='weibo'&&url.pathname==='/api/container/getIndex'){
    const offset=Number(url.searchParams.get('offset')||0);
    return {json:{ok:1,data:{cards:Array.from({length:url.searchParams.get('short')==='1'?1:5},(_,i)=>({mblog:{id:String(910000+offset+i),text:`本地测试 ${offset+i}`,user:{screen_name:'本地作者'}}}))}}};
  }
  const page=Number(url.searchParams.get('page_num')||url.searchParams.get('pn')||0);
  const start=page?11:1;
  const short=role==='weibo'&&(url.searchParams.get('containerid')||'').includes('本地末尾');
  const ended=role==='douyin'&&decodeURIComponent(url.pathname).includes('本地结束');
  const empty=ended&&decodeURIComponent(url.pathname).includes('空');
  const list=Array.from({length:empty?0:short||ended?1:5},(_,i)=>card(role,start+i)).join('');
  const next=new URL(url);next.searchParams.set(role==='baidu'?'pn':'page_num',String(role==='baidu'?10:1));
  const challenge=role==='toutiao'&&url.searchParams.get('keyword')==='本地验证';
  const link=['toutiao','baidu'].includes(role)&&!challenge?`<div id="page"><a class="n" href="${next.href.replaceAll('&','&amp;')}">下一页</a></div>`:'';
  const script=challenge?`let challenged=false;addEventListener('scroll',()=>{if(!challenged&&scrollY>100){challenged=true;document.body.insertAdjacentHTML('beforeend','<div id="captcha_container" style="position:fixed;inset:0;background:white">请完成安全验证</div>');}},{passive:true});`:
    role==='weibo'?`fetch('/api/container/getIndex?offset=0${short?'&short=1':''}');let loaded=false;addEventListener('scroll',()=>{if(!loaded&&scrollY>100){loaded=true;fetch('/api/container/getIndex?offset=10');document.querySelector('#list').insertAdjacentHTML('beforeend',${JSON.stringify(Array.from({length:5},(_,i)=>card(role,11+i)).join(''))});}},{passive:true});`:
    role==='douyin'?`let loaded=false;addEventListener('scroll',()=>{if(!loaded&&scrollY>100){loaded=true;document.querySelector('#list').insertAdjacentHTML('beforeend',${JSON.stringify(Array.from({length:5},(_,i)=>card(role,11+i)).join(''))});if(window.qaKind)document.querySelectorAll('.TtoFOFHo').forEach(n=>n.textContent=window.qaKind);}},{passive:true});`:'';
  const groups={sort:['综合排序','最新发布','最多点赞'],time:['不限','一天内','一周内','半年内'],duration:['不限','1分钟以下','1-5分钟','5分钟以上'],scope:['不限','关注的人','最近看过','还未看过'],type:['不限','视频','图文']};
  const filters=role==='douyin'?`<button class="jjU9T0dQ" id="filter" style="position:fixed;left:450px;top:0;z-index:3">筛选</button><section id="filters" hidden style="position:fixed;right:20px;top:40px;z-index:4;background:white;width:260px">${Object.entries(groups).map(([key,labels])=>`<div>${labels.map((label,i)=>`<button data-group="${key}" class="eXMmo3JR ${i===0?'sDNqBVWH':''}" style="min-height:34px">${label}</button>`).join('')}</div>`).join('')}</section>`:'';
  const filterScript=role==='douyin'?`document.querySelector('#filter').onmouseenter=()=>document.querySelector('#filters').hidden=false;document.querySelectorAll('.eXMmo3JR').forEach(button=>button.onclick=()=>{document.querySelectorAll('[data-group="'+button.dataset.group+'"]').forEach(n=>n.classList.remove('sDNqBVWH'));button.classList.add('sDNqBVWH');if(button.dataset.group==='type'){window.qaKind=button.textContent==='不限'?'':button.textContent;if(window.qaKind)document.querySelectorAll('.TtoFOFHo').forEach(n=>n.textContent=window.qaKind);}});`:'';
  const searchForm = role === 'douyin' ? '<form onsubmit="event.preventDefault(); location.href=&quot;/search/&quot;+encodeURIComponent(this.elements.q.value)+&quot;?type=general&quot;"><input name="q" type="search"><button>搜索</button></form>' : '';
  return {html:`<!doctype html><meta charset="utf-8"><title>本地采集流程测试</title><style>body{margin:20px}article,.result,[id^=waterfall_item_],.card9{height:150px}#spacer{height:${short||ended?0:500}px}a{display:inline-block;min-height:30px}#page{margin-top:30px}</style>${searchForm}${filters}<main id="content_left"><div id="list">${list}</div>${ended?'<div class="nU717OFZ" style="height:60px">暂时没有更多了</div>':''}${link}<div id="spacer"></div></main><script>history.scrollRestoration='manual';scrollTo(0,0);${script}${filterScript}</script>`};
}

async function main(){
  window=new BrowserWindow({width:1100,height:800,show:false,skipTaskbar:true,title:'采集工作台 本地流程测试',webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}});window.showInactive();
  guards=new MediaGuards(profile);
  for(const role of ['weibo','douyin','toutiao','baidu']){
    const own=session.fromPartition('fixture-'+role+'-'+Date.now());
    own.protocol.handle('https',request=>{
      const u=new URL(request.url);report.fulfilled.push({role,path:u.pathname});
      const data=fixture(role,u);
      return new Response(data.json?JSON.stringify(data.json):data.html,{status:data.status||200,headers:{'content-type':data.json?'application/json':'text/html; charset=utf-8',...data.headers}});
    });
    own.webRequest.onBeforeRequest((details,done)=>{
      const permitted=details.url.startsWith('https:')||details.url==='about:blank';
      if(!permitted)report.denied.push(details.url.split('?')[0]);done({cancel:!permitted});
    });
    own.setPermissionRequestHandler((_w,_p,cb)=>cb(false));
    const view=new WebContentsView({webPreferences:{session:own,sandbox:true,nodeIntegration:false,contextIsolation:true,backgroundThrottling:false}});
    window.contentView.addChildView(view);view.setBounds({x:0,y:0,width:1080,height:740});view.setVisible(false);pages.set(role,view);
    const guard=guards.bind(role,view.webContents);
    const browser=role==='baidu'?new BaiduNative(view.webContents,{now:()=>productionPacing?Date.now():clock}):new NativeBrowser(view.webContents,role,{guard,isWindowFocused:()=>window.isFocused()});
    browsers.set(role,browser);
  }
  const views=new Views(window);views.items=pages;
  function select(role){
    views.select(role,false);
    if(window.contentView.children.length!==1)throw Error('inactive native views remained attached');
    (report.tab_selections??=[]).push({role,native_children:window.contentView.children.length,windowFocused:window.isFocused()});
  }
  channel=new CommandChannel(async(action,payload)=>{
    const role=action.startsWith('baidu-')?'baidu':payload.role;
    const browser=browsers.get(role);if(!browser)throw Error('unexpected role');
    if(action==='media-status')return guards.status(role);
    if(action==='media-clear')return guards.clear(role);
    if(action==='browser-open'||action==='baidu-start')select(role);
    if(action.startsWith('baidu-')){if(action==='baidu-next')clock+=60001;return browser[action.slice(6)](payload);}
    if(['browser-open','browser-command','browser-poll','browser-release','browser-info'].includes(action))return browser[action.slice(8)](payload);
    throw Error('unexpected action');
  },(action,error)=>{(report.command_errors??=[]).push({action,message:error.message,stack:error.stack});});
  const environment=await channel.listen();
  await new Promise((resolve,reject)=>{
    const child=spawn('py',['-3.13',path.join(__dirname,'media_workflow.py')],{windowsHide:true,env:{...process.env,...environment,OFFER_QA_DIRECTORY:profile,OFFER_QA_PRODUCTION_PACING:productionPacing?'1':'0',OFFER_QA_BAIDU_ONLY:baiduOnly?'1':'0',PYTHONIOENCODING:'utf-8'},stdio:['ignore','pipe','pipe']});
    let stdout='',stderr='';child.stdout.on('data',b=>stdout+=b);child.stderr.on('data',b=>stderr+=b);
    child.on('error',reject);child.on('exit',code=>{report.child_code=code;report.stdout=stdout;report.stderr=stderr;code===0?resolve():reject(Error('workflow child failed'));});
  });
  if(!productionPacing&&!baiduOnly){
    try { await guards.check('toutiao');throw Error('fixture verification was not blocked'); }
    catch(error){if(error.code!=='MEDIA_VERIFICATION')throw error;}
    if(!guards.status('toutiao').blocked)throw Error('verification latch was not persisted');
    report.verification_latched=true;
  }
  report.windowFocused=window.isFocused();if(report.windowFocused)throw Error('fixture activated native window');
  report.ok=true;
}
app.whenReady().then(main).catch(error=>{report.error=error.stack;process.exitCode=1;}).finally(async()=>{
  fs.writeFileSync(path.join(output,productionPacing?(baiduOnly?'result-production-pacing-baidu.json':'result-production-pacing.json'):'result.json'),JSON.stringify(report,null,2));
  await channel?.close();for(const browser of browsers.values())browser.close();guards?.close();for(const view of pages.values())view.webContents.close();window?.destroy();app.exit(process.exitCode||0);
});
