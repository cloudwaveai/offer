'use strict';
const {app,BrowserWindow,WebContentsView,session}=require('electron');
const fs=require('node:fs'),path=require('node:path');const {NativeBrowser}=require('../electron/native-browser.cjs');
const output=path.resolve(__dirname,'../dist/acceptance-20261112/intersection');fs.mkdirSync(output,{recursive:true});
app.setPath('userData',fs.mkdtempSync(path.join(output,'profile-')));app.enableSandbox();
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows');app.commandLine.appendSwitch('disable-background-networking');
let win,view,browser;const report={local_only:true};const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
app.whenReady().then(async()=>{
  const own=session.fromPartition('local-observer-'+Date.now());
  own.protocol.handle('https',()=>new Response('<!doctype html><style>body{margin:0}#list{height:3200px}#end{height:40px}</style><div id="list">本地可见性测试</div><div id="end">后续加载</div><script>new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting))document.body.dataset.loaded="yes";}).observe(document.querySelector("#end"));</script>',{headers:{'content-type':'text/html;charset=utf-8'}}));
  own.webRequest.onBeforeRequest((details,done)=>done({cancel:!details.url.startsWith('https://m.weibo.cn/')&&details.url!=='about:blank'}));
  win=new BrowserWindow({width:1000,height:800,show:false,skipTaskbar:true});
  view=new WebContentsView({webPreferences:{session:own,sandbox:true,nodeIntegration:false,contextIsolation:true,backgroundThrottling:true}});
  win.contentView.addChildView(view);view.setBounds({x:0,y:0,width:980,height:740});win.showInactive();
  browser=new NativeBrowser(view.webContents,'weibo',{isWindowFocused:()=>win.isFocused()});const {lease}=browser.open();
  await browser.command({lease,op:'capture-enable'});
  const loaded=new Promise(resolve=>view.webContents.once('did-finish-load',resolve));
  await browser.command({lease,op:'navigate',args:{url:'https://m.weibo.cn/fixture'}});await loaded;await wait(100);
  win.minimize();await wait(200);
  async function inspect(){return view.webContents.executeJavaScriptInIsolatedWorld(1088,[{code:'({visibility:document.visibilityState,loaded:document.body.dataset.loaded||"no",top:document.scrollingElement.scrollTop,total:document.scrollingElement.scrollHeight,height:innerHeight})'}]);}
  report.before=await inspect();report.throttling=view.webContents.getBackgroundThrottling();
  for(let i=0;i<8;i++){await browser.command({lease,op:'mouse',args:{type:'mouseWheel',x:550,y:600,deltaY:550}});await wait(100);}
  await wait(500);report.after=await inspect();
  if(report.after.loaded!=='yes'){
    try{await view.webContents.capturePage({x:0,y:0,width:1,height:1},{stayHidden:true,stayAwake:true});}catch(error){report.capture_error=error.message;}
    await wait(300);report.after_frame=await inspect();
  }
  report.minimized=win.isMinimized();report.focused=win.isFocused();report.ok=report.after.loaded==='yes'&&!report.focused;
}).catch(error=>{report.error=error.stack;process.exitCode=1;}).finally(()=>{
  fs.writeFileSync(path.join(output,'result.json'),JSON.stringify(report,null,2));browser?.close();view?.webContents.close();win?.destroy();app.exit(process.exitCode||0);
});
