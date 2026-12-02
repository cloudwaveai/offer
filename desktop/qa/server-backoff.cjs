'use strict';
// An actual HTTP 429 from loopback, using a fresh session and no user profile.
const {app,BrowserWindow,session}=require('electron');
const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),assert=require('node:assert/strict');
const directory=path.resolve(__dirname,'../dist/acceptance-20261112/server-backoff');
fs.mkdirSync(directory,{recursive:true});const profile=fs.mkdtempSync(path.join(directory,'profile-'));
app.setPath('userData',profile);app.enableSandbox();app.commandLine.appendSwitch('disable-background-networking');
const platforms=require('../platforms.json');platforms.baidu.hosts=['127.0.0.1']; // This test process only.
const {MediaGuards}=require('../electron/media-guard.cjs');
let win,guard,server;const report={local_only:true,profile,requests:[]};
app.whenReady().then(async()=>{
  server=http.createServer((request,response)=>{
    report.requests.push(request.url.split('?')[0]);response.writeHead(429,{'Retry-After':'7200','Set-Cookie':'test=TEST_SECRET','Content-Type':'text/html;charset=utf-8'});
    response.end('<!doctype html><body>访问过于频繁</body>');
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const own=session.fromPartition('local-rate-limit-'+Date.now());
  own.webRequest.onBeforeRequest((details,done)=>done({cancel:!details.url.startsWith(`http://127.0.0.1:${server.address().port}/`)}));
  win=new BrowserWindow({show:false,width:1000,height:700,skipTaskbar:true,webPreferences:{session:own,sandbox:true,contextIsolation:true,nodeIntegration:false}});
  win.showInactive();guard=new MediaGuards(profile);guard.bind('baidu',win.webContents);
  await win.loadURL(`http://127.0.0.1:${server.address().port}/limited?token=TEST_SECRET`).catch(error=>{report.navigation_error=error.code;});
  const status=guard.status('baidu');assert.equal(status.blocked,true);assert(status.retry_after_at>Date.now()/1000+7100);
  await assert.rejects(guard.clear('baidu'),error=>error.code==='MEDIA_COOLDOWN');
  const restored=new MediaGuards(profile);assert.equal(restored.status('baidu').retry_after_at,status.retry_after_at);
  const stored=fs.readFileSync(guard.file,'utf8')+fs.readFileSync(guard.log,'utf8');assert(!stored.includes('TEST_SECRET'));
  report.status=status;report.restarted_wait_preserved=true;report.early_clear_refused=true;
  report.windowFocused=win.isFocused();assert.equal(report.windowFocused,false);report.ok=true;
}).catch(error=>{report.error=error.stack;process.exitCode=1;}).finally(async()=>{
  guard?.close();win?.destroy();if(server)await new Promise(resolve=>server.close(resolve));
  fs.writeFileSync(path.join(directory,'result.json'),JSON.stringify(report,null,2));app.exit(process.exitCode||0);
});
