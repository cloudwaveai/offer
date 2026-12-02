'use strict';
// Explicit real-Electron integration check. HTTPS is fully intercepted in an
// isolated in-memory session; never visits Baidu or opens the business profile.
const {app,BrowserWindow,WebContentsView,session}=require('electron');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
const {BaiduNative}=require('../electron/baidu-native.cjs');
const {MediaGuards}=require('../electron/media-guard.cjs');
const {prepareBaiduWindow}=require('../electron/baidu-window.cjs');
const directory=process.env.OFFER_QA_DIR;
if(!directory)throw new Error('OFFER_QA_DIR must be an isolated test directory');
fs.mkdirSync(directory,{recursive:true});app.setPath('userData',path.join(directory,'browser'));
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');app.enableSandbox();
const keyword='环平保险',requests=[],snapshots=[],states=[];
let window,contents,native,guards,focused=0,clock=1000;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));

function html(offset,home=false) {
  const cards=home?'':Array.from({length:6},(_,index)=>`<article class="result" style="height:260px" mu="https://example.test/article/${offset+index}"><h3><a href="https://example.test/article/${offset+index}">本地测试岗位 ${offset+index}</a></h3><div class="c-abstract">本地搜索摘要 ${offset+index}</div></article>`).join('');
  return `<!doctype html><html><head><meta charset="utf-8"><title>本地采集测试</title></head><body style="margin:20px">
    <form action="/s"><input id="kw" name="wd" value="${home?'':keyword}" style="width:500px;height:30px"><button>搜索</button></form>
    <div id="content_left">${cards}</div><div id="page"><strong><span class="pc">${offset/10+1}</span></strong>
    ${!home&&offset<20?`<a class="n" style="display:inline-block;height:40px;width:120px" href="/s?wd=${encodeURIComponent(keyword)}&pn=${offset+10}">下一页 &gt;</a>`:''}</div></body></html>`;
}

async function readPage(lease) {
  const deadline=Date.now()+15000;
  while(Date.now()<deadline) {
    await guards.check('baidu',{allowLoading:true});
    const result=await native.read({lease});
    if(result.state==='ready')return result;
    assert.equal(result.state,'loading');await pause(50);
  }
  throw new Error('local page never became ready');
}

async function prepare() {
  window.minimize();await pause(100);
  assert.equal(window.isMinimized(),true);
  await prepareBaiduWindow(window);await pause(150);
  states.push({minimized:window.isMinimized(),focused:window.isFocused()});
  assert.equal(window.isMinimized(),false);assert.equal(window.isFocused(),false);
}

app.whenReady().then(async()=>{
  const owned=session.fromPartition('qa-baidu-background');
  await owned.protocol.handle('https',async request=>{
    const url=new URL(request.url);
    assert.equal(url.origin,'https://www.baidu.com');assert.ok(['/','/s'].includes(url.pathname));
    const offset=Number(url.searchParams.get('pn')||0);
    if(url.pathname==='/s')assert.equal(url.searchParams.get('wd'),keyword);
    requests.push({path:url.pathname,offset});
    if(offset)await pause(350); // Old document remains available during navigation.
    return new Response(html(offset,url.pathname==='/'),{headers:{'content-type':'text/html; charset=utf-8'}});
  });
  const preferences={sandbox:true,contextIsolation:true,nodeIntegration:false,session:owned,backgroundThrottling:false};
  window=new BrowserWindow({show:false,width:1088,height:720,webPreferences:preferences});
  window.on('focus',()=>focused++);
  const view=new WebContentsView({webPreferences:preferences});contents=view.webContents;
  window.contentView.addChildView(view);view.setBounds({x:0,y:40,width:1088,height:680});
  await window.loadURL('data:text/html,<title>Local integration</title>');
  window.showInactive();
  guards=new MediaGuards(directory);const guard=guards.bind('baidu',contents);
  native=new BaiduNative(contents,{now:()=>clock,guard,canInput:()=>!window.isMinimized(),isForeground:()=>window.isFocused()});
  await prepare();
  const {lease}=await native.start({keyword,task_id:1});
  for(const offset of [0,10,20]) {
    const page=await readPage(lease);
    assert.equal(page.page,offset);assert.equal(page.displayed_page,offset/10+1);assert.equal(page.rows.length,6);
    assert.equal(page.rows[0].title,`本地测试岗位 ${offset}`);
    snapshots.push({offset,titles:page.rows.map(row=>row.title)});
    if(offset===20) {assert.equal(page.next_url,'');break;}
    await prepare();clock+=60000;native.touch({lease});clock+=60000;native.touch({lease});
    assert.equal((await native.next({lease})).state,'loading');
  }
  assert.equal(focused,0);
  native.release({lease});
  // Reuse the populated search field: Ctrl+A must replace the prior query.
  await prepare();
  const second=await native.start({keyword,task_id:2});
  assert.equal((await readPage(second.lease)).rows[0].title,'本地测试岗位 0');
  assert.deepEqual(requests,[{path:'/',offset:0},{path:'/s',offset:0},{path:'/s',offset:10},{path:'/s',offset:20},{path:'/s',offset:0}]);
  // Local challenge fixture only: production guard must refuse further input.
  await contents.executeJavaScriptInIsolatedWorld(1100,[{code:'document.body.appendChild(Object.assign(document.createElement("p"),{textContent:"请完成安全验证"}))'}]);
  await assert.rejects(guards.check('baidu',{input:true}),error=>error.code==='MEDIA_VERIFICATION');
  native.release(second);
  assert.equal(focused,0);
  const result={ok:true,network:'all HTTPS intercepted locally',external_requests:0,focused_events:focused,
    reused_search_passed:true,verification_blocked:true,states,requests,snapshots};
  fs.writeFileSync(path.join(directory,'verification.json'),JSON.stringify(result,null,2));
  process.stdout.write(JSON.stringify(result)+'\n');
}).catch(async error=>{
  const diagnostic={error:error.message,requests,states,snapshots,focused_events:focused,
    url:contents?.getURL(),ready:native?.ready,loading:contents?.isLoadingMainFrame()};
  fs.writeFileSync(path.join(directory,'failure.json'),JSON.stringify(diagnostic,null,2));
  process.stderr.write(error.stack+'\n');process.exitCode=1;
}).finally(()=>{
  native?.close();guards?.close();if(contents&&!contents.isDestroyed())contents.close();
  window?.destroy();app.exit(process.exitCode||0);
});
