'use strict';
const {app,BrowserWindow,session}=require('electron');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),assert=require('node:assert/strict');
const directory=path.resolve(__dirname,'../dist/acceptance-20261112/cold-page');
fs.mkdirSync(directory,{recursive:true});const profile=fs.mkdtempSync(path.join(directory,'profile-'));
app.setPath('userData',profile);app.enableSandbox();app.commandLine.appendSwitch('disable-background-networking');
require('../platforms.json').baidu.hosts=['127.0.0.1']; // Isolated test process only.
const {MediaGuards}=require('../electron/media-guard.cjs');
let win,guards,server;const report={local_only:true,profile,requests:0,loading_checks:0,unready_inspections:0};
app.whenReady().then(async()=>{
  server=http.createServer((_request,response)=>{
    report.requests++;response.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});response.flushHeaders();
    setTimeout(()=>response.end('<!doctype html><body>本地慢加载测试结果</body>'),6500);
  });await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const own=session.fromPartition('local-cold-page-'+Date.now());
  own.webRequest.onBeforeRequest((details,done)=>done({cancel:!details.url.startsWith(`http://127.0.0.1:${server.address().port}/`)}));
  win=new BrowserWindow({show:false,width:1000,height:700,skipTaskbar:true,webPreferences:{session:own,sandbox:true,contextIsolation:true,nodeIntegration:false}});win.showInactive();
  let ready=false;win.webContents.once('dom-ready',()=>ready=true);
  const execute=win.webContents.executeJavaScriptInIsolatedWorld.bind(win.webContents);
  win.webContents.executeJavaScriptInIsolatedWorld=(...args)=>{if(!ready)report.unready_inspections++;return execute(...args);};
  guards=new MediaGuards(profile);const guard=guards.bind('baidu',win.webContents);
  const started=Date.now(),navigation=win.loadURL(`http://127.0.0.1:${server.address().port}/slow`);
  while(!ready){await guard.check({allowUnloaded:true,allowLoading:true});report.loading_checks++;await new Promise(resolve=>setTimeout(resolve,100));}
  await navigation;await guard.check();report.elapsed_ms=Date.now()-started;
  assert.equal(report.unready_inspections,0);assert(report.elapsed_ms>=6500);assert.equal(report.requests,1);
  assert.equal(guard.status().blocked,false);report.windowFocused=win.isFocused();assert.equal(report.windowFocused,false);report.ok=true;
}).catch(error=>{report.error=error.stack;process.exitCode=1;}).finally(async()=>{
  guards?.close();win?.destroy();if(server)await new Promise(resolve=>server.close(resolve));
  fs.writeFileSync(path.join(directory,'result.json'),JSON.stringify(report,null,2));app.exit(process.exitCode||0);
});
