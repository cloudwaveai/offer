'use strict';
// Real Electron, isolated session and locally fulfilled HTTPS documents only.
// Never uses the production profile, service, credentials or external network.
const {app,BrowserWindow,WebContentsView,session}=require('electron');
const fs=require('node:fs'),path=require('node:path');
const {NativeBrowser,nativeDOM}=require('../electron/native-browser.cjs');
const output=path.resolve(__dirname,'../dist/native-input-qa');
fs.mkdirSync(path.join(output,'profiles'),{recursive:true});
const profile=fs.mkdtempSync(path.join(output,'profiles/run-'));
app.setPath('userData',profile);app.enableSandbox();
const keepRendering=process.argv.includes('--keep-background-rendering');
const focusContent=process.argv.includes('--focus-content');
if(keepRendering)app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');
const html=`<!doctype html><meta charset="utf-8"><style>
body{margin:0}#results{position:absolute;left:20px;top:20px;width:900px;height:680px;overflow:auto;background:#fff}
#list{height:2400px}a{display:block;margin-top:1900px;height:40px}</style>
<div id="results"><div id="list"><p>本地采集测试，不访问网站</p><a href="https://m.weibo.cn/page2" id="next">下一页</a></div></div>
<button id="filter" style="position:fixed;left:420px;top:0;z-index:2">筛选</button>
<div id="panel" hidden style="position:fixed;right:20px;top:30px;z-index:3;background:white;width:120px;height:80px"><button id="option">最新发布</button></div>
<script>document.querySelector('#filter').onmouseenter=()=>document.querySelector('#panel').hidden=false;
document.querySelector('#option').onclick=()=>document.body.dataset.selected='latest';</script>`;
const report={profile,keepRendering,focusContent,network:'all HTTPS fulfilled by an isolated local protocol handler',results:[]};
const resultFile=path.join(output,`result-${keepRendering?'render':'default'}-${focusContent?'focus':'unfocused'}.json`);
let window,page,browser;
async function main(){
  const isolated=session.fromPartition('local-qa-'+Date.now());
  let fulfilled=0;
  isolated.protocol.handle('https',request=>{
    fulfilled++;
    if(!request.url.startsWith('https://m.weibo.cn/'))throw Error('unexpected fixture URL');
    return new Response(html,{headers:{'content-type':'text/html; charset=utf-8'}});
  });
  isolated.webRequest.onBeforeRequest((details,done)=>done({cancel:!details.url.startsWith('https://m.weibo.cn/')&&!details.url.startsWith('about:')}));
  isolated.setPermissionRequestHandler((_w,_p,cb)=>cb(false));
  window=new BrowserWindow({width:1000,height:800,show:false,skipTaskbar:true,title:'采集工作台 本地交互测试',webPreferences:{sandbox:true,contextIsolation:true,nodeIntegration:false}});
  page=new WebContentsView({webPreferences:{session:isolated,sandbox:true,contextIsolation:true,nodeIntegration:false,backgroundThrottling:false}});
  window.contentView.addChildView(page);page.setBounds({x:0,y:0,width:980,height:740});window.showInactive();
  browser=new NativeBrowser(page.webContents,'weibo',{isWindowFocused:()=>window.isFocused()});
  const {lease}=browser.open();
  await browser.command({lease,op:'capture-enable'});
  const loaded=new Promise(resolve=>page.webContents.once('did-finish-load',resolve));
  await browser.command({lease,op:'navigate',args:{url:'https://m.weibo.cn/fixture'}});await loaded;
  if(!fulfilled)throw Error('local protocol handler did not serve the fixture');
  if(focusContent)page.webContents.focus();
  const read=()=>page.webContents.executeJavaScriptInIsolatedWorld(1088,[{code:`(${nativeDOM.toString()})('viewport',{},${browser.epoch})`}]);
  const before=await read(),started=Date.now();let result,error;
  try {result=await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:550,y:600,deltaX:0,deltaY:550}});}
  catch(e){error=e.message;}
  const samples=[await read()];
  for(let i=0;i<4;i++){await new Promise(resolve=>setTimeout(resolve,500));samples.push(await read());}
  const after=samples.at(-1);
  report.results.push({case:'background_nested_scroll',windowVisible:window.isVisible(),windowFocused:window.isFocused(),elapsed_ms:Date.now()-started,before,after,samples,result,error,moved:after.scrollState.top>before.scrollState.top,fulfilled});
  if(error || after.scrollState.top<=before.scrollState.top)throw Error('background scroll failed');
  async function center(selector){
    const found=await browser.command({lease,op:'dom-search',args:{query:selector}});
    try {
      if(!found.resultCount)return null;
      const {nodeIds}=await browser.command({lease,op:'dom-results',args:{searchId:found.searchId,fromIndex:0,toIndex:1}});
      const box=await browser.command({lease,op:'dom-box',args:{nodeId:nodeIds[0]}});
      const q=box.model.content;if(q.length!==8)return null;
      return {x:(q[0]+q[2]+q[4]+q[6])/4,y:(q[1]+q[3]+q[5]+q[7])/4};
    } finally {await browser.command({lease,op:'dom-discard',args:{searchId:found.searchId}});}
  }
  async function click(point){
    for(const type of ['mouseMoved','mousePressed','mouseReleased'])await browser.command({lease,op:'mouse',args:{type,...point,button:'left',clickCount:1}});
  }
  const hover=await center('#filter');if(!hover)throw Error('missing hover target');
  await browser.command({lease,op:'mouse',args:{type:'mouseMoved',...hover}});
  await new Promise(resolve=>setTimeout(resolve,250));
  const option=await center('#panel:not([hidden]) #option');if(!option)throw Error('hover panel did not appear');
  await click(option);
  const selected=await page.webContents.executeJavaScriptInIsolatedWorld(1088,[{code:'document.body.dataset.selected'}]);
  if(selected!=='latest')throw Error('selection not confirmed');
  report.results.push({case:'background_hover_and_selection',selected,windowFocused:window.isFocused()});
  let next=await center('#next');
  for(let i=0;!next&&i<4;i++){
    await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:550,y:600,deltaX:0,deltaY:550}});
    await new Promise(resolve=>setTimeout(resolve,250));next=await center('#next');
  }
  if(!next)throw Error('next page did not enter viewport');
  await click(next);
  for(let i=0;i<30&&!page.webContents.getURL().endsWith('/page2');i++)await new Promise(resolve=>setTimeout(resolve,100));
  if(!page.webContents.getURL().endsWith('/page2'))throw Error('next page not confirmed');
  report.results.push({case:'background_page_link',path:new URL(page.webContents.getURL()).pathname,windowFocused:window.isFocused()});
  if(window.isFocused())throw Error('input activated native window');
  report.ok=true;
  fs.writeFileSync(resultFile,JSON.stringify(report,null,2));
  process.stdout.write(JSON.stringify(report)+'\n');
}
app.whenReady().then(main).catch(error=>{
  report.error=error.stack;fs.writeFileSync(resultFile,JSON.stringify(report,null,2));process.stderr.write(error.stack+'\n');process.exitCode=1;
}).finally(()=>{browser?.close();page?.webContents.close();window?.destroy();app.exit(process.exitCode||0);});
