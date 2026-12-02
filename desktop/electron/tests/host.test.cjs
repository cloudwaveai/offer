'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const Module = require('node:module');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const platforms = require('../../platforms.json');

// 全部使用内存替身，验证启动/关闭边界，不创建 Electron 进程或页面。
let loadShell, channelGate, lastHost, serviceInstance;
const externalURLs=[];
const errorBoxes=[];
const ipcMain = new EventEmitter();
class Window extends EventEmitter {
  constructor(options) {
    super();
    this.options = options;
    this.webContents = new EventEmitter();
    this.webContents.mainFrame = { url: '' };
    this.webContents.setWindowOpenHandler = () => {};
  }
  setMenu() {}
  isVisible() { return true; }
  isMinimized() { return false; }
  showInactive() { this.shownInactive = true; }
  loadFile() { return new Promise(resolve => { loadShell = resolve; }); }
  isDestroyed() { return false; }
}
class FakeViews {
  constructor(_window, _record, boss) { this.items = new Map(); this.closed = false; this.ready = false; this.boss = boss; }
  create(role) {
    const contents = new EventEmitter();
    const view = { webContents: contents, getBounds:()=>({x:0,y:40,width:1200,height:800}) };
    Object.assign(contents, { loadURL: async url => { view.url = url; }, isDestroyed: () => false,
      getURL: () => view.url || '', getTitle: () => role, setBackgroundThrottling() {} });
    contents.debugger=new EventEmitter();
    let attached=false;
    Object.assign(contents.debugger,{isAttached:()=>attached,attach:()=>{attached=true;},
      detach:()=>{attached=false;contents.debugger.emit('detach');},sendCommand:async()=>({})});
    this.items.set(role, view);
    return view;
  }
  select(role) { this.active = role; }
  setCollecting(role,value) { this.collecting ||= new Set();if(value)this.collecting.add(role);else this.collecting.delete(role); }
  isCollecting(role) { return this.collecting?.has(role) || false; }
  publish() {}
  report() {}
  close() { this.closed = true; }
}
class Channel {
  constructor(dispatch) { this.dispatch = dispatch; }
  async listen() { if (channelGate) await channelGate; return {}; }
  async close() { this.closed = true; }
}
class Service extends EventEmitter {
  constructor(_command, _args, _directory, environment) { super(); serviceInstance = this; this.started = false; this.environment = environment; }
  wait() {
    return new Promise((resolve, reject) => {
      this.resolveReady = resolve;
      this.once('closed', () => reject(new Error('cancelled')));
    });
  }
  startHeartbeat() { this.started = true; }
  request(action, body) { this.requested = { action, body }; return Promise.resolve({ ok: true }); }
  async close() { this.closed = true; this.emit('closed'); }
}
const load = Module._load;
Module._load = function(name, parent, isMain) {
  if (name === 'electron') return { app: { isPackaged: false }, BrowserWindow: Window, ipcMain,
    dialog:{showMessageBox:async (parent,options)=>{errorBoxes.push({parent,options});return {response:0};}}, shell: {
    openExternal: async url=>externalURLs.push(url),
  } };
  if (parent?.filename.endsWith('host.cjs')) {
    if(name==='./baidu-window.cjs')return {prepareBaiduWindow:async window=>window.prepareForTest?.()};
    if (name==='./media-guard.cjs') return {MediaGuards:class {
      status(){return {blocked:false};}
      bind(){return {check:async()=>{},status:()=>({blocked:false}),audit(){},observe(){}};}
      async clear(){return {state:'clear'};}block(){}close(){}
    }};
    if (name === './views.cjs') return { Views: FakeViews, PREFERENCES: {}, PLATFORMS: platforms,
      BROWSER_URLS: Object.fromEntries(Object.entries(platforms).map(([key, value]) => [key, value.home])) };
    if (name === './command-channel.cjs') return { CommandChannel: Channel };
    if (name === './service.cjs') return { LocalService: Service };
  }
  return load.call(this, name, parent, isMain);
};
const { DesktopHost } = require('../host.cjs');
Module._load = load;
const advance = () => new Promise(resolve => setImmediate(resolve));

test('closing during shell startup prevents all later resources and removes IPC handlers', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start();
  const closing = host.close();
  loadShell();
  await Promise.all([start, closing]);
  assert.equal(host.service, undefined);
  assert.equal(host.channel, undefined);
  assert.equal(host.views.closed, true);
  assert.equal(ipcMain.listenerCount('offer:select'), 0);
});

test('closing during channel binding waits and then closes the newly bound resource', async () => {
  let finish;
  channelGate = new Promise(resolve => { finish = resolve; });
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start();
  loadShell();
  await advance();
  const closing = host.close();
  finish();
  await Promise.all([start, closing]);
  assert.equal(host.channel.closed, true);
  assert.equal(host.browsers.size, 0);
  assert.equal(host.service, undefined);
  channelGate = null;
});

test('closing during service handshake cancels waiters and closes every owned adapter', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start().catch(error => error);
  loadShell();
  await advance();
  assert.ok(serviceInstance);
  const closing = host.close();
  assert.equal(host.close(), closing);
  await closing;
  assert.match((await start).message, /cancelled/);
  assert.equal(serviceInstance.closed, true);
  assert.ok([...host.browsers.values()].every(browser => browser.closed || browser === host.baidu));
  assert.equal(host.channel.closed, true);
  assert.equal(host.views.closed, true);
  assert.equal(ipcMain.listenerCount('offer:select'), 0);
});

test('only exact shell mainFrame IPC is accepted', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start();
  host.window.webContents.mainFrame.url = host.shellURL;
  const frame = host.window.webContents.mainFrame;
  assert.equal(host.trustedIPC({ sender: host.window.webContents, senderFrame: frame }), true);
  assert.equal(host.trustedIPC({ sender: host.window.webContents, senderFrame: { url: host.shellURL } }), false);
  assert.equal(host.trustedIPC({ sender: {}, senderFrame: frame }), false);
  const closing = host.close();
  loadShell();
  await Promise.all([start, closing]);
});

test('all six native targets reach the supervisor without visiting any remote platform on startup', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start();
  loadShell(); await advance();
  serviceInstance.resolveReady({ server_port: 19000, bootstrap_token: 'offline' });
  await start;
  try {
    assert.equal(host.browsers.size, 6);
    assert.deepEqual(Object.keys(serviceInstance.requested.body.targets), Object.keys(platforms));
    for (const [role, config] of Object.entries(platforms)) {
      assert.equal(serviceInstance.environment[`OFFER_${role.toUpperCase()}_PORT`], undefined);
      assert.equal(serviceInstance.requested.body.targets[role], `native:${role}`);
      assert.equal(host.views.items.get(role).url, undefined);
    }
    await host.channel.dispatch('login-weibo', {});
    assert.equal(host.views.active, 'weibo');
    assert.equal(host.window.shownInactive, undefined);
    host.window.isMinimized = () => true;
    await host.channel.dispatch('login-weibo', {});
    assert.equal(host.window.shownInactive, true);
    await host.channel.dispatch('browse-baidu', { url: 'https://example.com/source' });
    assert.equal(host.views.active, 'baidu');
    assert.equal(host.views.items.get('baidu').url, 'https://example.com/source');
  } finally { await host.close(); }
});

test('Baidu page input refuses an unready unauthenticated page without navigation or foreground stealing', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start();
  loadShell(); await advance();
  assert.equal(host.views.ready, false);
  await assert.rejects(host.channel.dispatch('baidu-start', { keyword: '半糖', task_id: 1 }), /前台/);
  assert.notEqual(host.views.active,'baidu');
  assert.equal(host.views.items.get('baidu').url,undefined);
  assert.equal(host.window.shownInactive,undefined);
  await assert.rejects(host.channel.dispatch('login-recruit', {}), /未就绪/);
  serviceInstance.resolveReady({ server_port: 19000, bootstrap_token: 'offline' });
  await start;
  await host.close();
});

test('Baidu input diagnostics distinguish window focus from selected page without changing either', async t => {
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-input-state-'));
  fs.mkdirSync(path.join(directory,'logs'));
  t.after(()=>fs.rmSync(directory,{recursive:true,force:true}));
  const host=new DesktopHost(directory,()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  try {
    await host.channel.dispatch('desktop-authenticated',{authenticated:true});
    host.window.isFocused=()=>true;
    host.views.select('baidu');
    let status=await host.channel.dispatch('media-status',{role:'baidu'});
    assert.deepEqual(status.interaction,{window_focused:true,window_minimized:false,window_visible:true,
      active_role:'baidu',page_focused:false,can_input:true});
    host.window.isFocused=()=>false;
    host.window.emit('blur');
    status=await host.channel.dispatch('media-status',{role:'baidu'});
    assert.equal(status.interaction.can_input,true);
    assert.equal(status.interaction.active_role,'baidu');
    host.window.isMinimized=()=>true;
    status=await host.channel.dispatch('media-status',{role:'baidu'});
    assert.equal(status.interaction.can_input,false);
    host.window.isFocused=()=>true;
    host.views.select('manage');
    status=await host.channel.dispatch('media-status',{role:'baidu'});
    assert.equal(status.interaction.window_focused,true);
    assert.equal(status.interaction.can_input,false);
    const saved=JSON.parse(fs.readFileSync(path.join(directory,'logs','baidu-interaction.json'),'utf8'));
    assert.equal(saved.active_role,'manage');
    assert.equal(host.window.shownInactive,undefined);
  } finally {await host.close();}
});

test('a minimized Baidu task restores rendering behind other windows without activating the application',async()=>{
  const host=new DesktopHost('C:/test',()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  try {
    await host.channel.dispatch('desktop-authenticated',{authenticated:true});
    let minimized=true;const calls=[];
    host.window.isMinimized=()=>minimized;host.window.isFocused=()=>false;
    host.window.prepareForTest=()=>{calls.push('prepareBackground');minimized=false;};
    host.window.focus=()=>assert.fail('must not steal focus');
    host.baidu.start=async()=>({state:'test'});
    await host.channel.dispatch('baidu-start',{keyword:'半糖',task_id:1});
    assert.deepEqual(calls,['prepareBackground']);
    assert.equal(host.baiduInputState().can_input,true);
    assert.equal(host.baiduInputState().window_focused,false);
  } finally {await host.close();}
});

test('media and company leases select their tab without home navigation; rejected leases never change tabs', async () => {
  const host=new DesktopHost('C:/test',()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  await host.channel.dispatch('desktop-authenticated',{authenticated:true});
  try {
    host.views.select('manage');
    const opened=await host.channel.dispatch('browser-open',{role:'weibo'});
    assert.equal(host.views.isCollecting('weibo'),true);
    assert.equal(host.views.active,'weibo');
    assert.equal(host.views.items.get('weibo').url,undefined);
    host.views.select('manage');
    await assert.rejects(host.channel.dispatch('browser-open',{role:'weibo'}),/已有/);
    assert.equal(host.views.active,'manage');
    await host.channel.dispatch('browser-release',{role:'weibo',lease:opened.lease});
    assert.equal(host.views.isCollecting('weibo'),false);
    const boss=await host.channel.dispatch('browser-open',{role:'recruit'});
    assert.equal(host.views.active,'manage');
    await assert.rejects(host.channel.dispatch('browser-open',{role:'company'}),/另一端/);
    assert.equal(host.views.boss.canSelectBoss('company'), false);
    await host.channel.dispatch('browser-release',{role:'recruit',lease:boss.lease});
    const company=await host.channel.dispatch('browser-open',{role:'company'});
    assert.equal(host.views.active,'company');
    assert.equal(host.views.items.get('company').url,undefined);
    host.views.select('manage');
    await assert.rejects(host.channel.dispatch('browser-open',{role:'company'}),/已有/);
    assert.equal(host.views.active,'manage');
    await host.channel.dispatch('browser-release',{role:'company',lease:company.lease});
  } finally {await host.close();}
});

test('Baidu keeps its owned input while the user visits management and cannot replace the collecting URL',async()=>{
  const host=new DesktopHost('C:/test',()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  try {
    await host.channel.dispatch('desktop-authenticated',{authenticated:true});
    host.views.setCollecting('baidu',true);host.views.select('manage');
    assert.equal(host.baiduInputState().can_input,true);
    await assert.rejects(host.channel.dispatch('browse-baidu',{url:'https://www.baidu.com/other'}),/采集/);
    assert.equal(host.views.active,'manage');
    host.views.setCollecting('baidu',false);assert.equal(host.baiduInputState().can_input,false);
  } finally {await host.close();}
});

test('last BOSS role persists across host restarts without changing the storage contract', async t => {
  const directory=fs.mkdtempSync(path.join(os.tmpdir(),'offer-boss-role-'));
  t.after(()=>fs.rmSync(directory,{recursive:true,force:true}));
  const host=new DesktopHost(directory,()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  assert.equal(host.views.boss.getBossRole(),'company');
  host.views.boss.setBossRole('recruit');
  await host.close();
  const next=new DesktopHost(directory,()=>{});
  assert.equal(next.bossRole,'recruit');
});

test('the host restores saved dimensions and flushes resized bounds during shutdown', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-host-window-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const filename = path.join(directory, 'window-state.json');
  fs.writeFileSync(filename, JSON.stringify({ x: 80, y: 60, width: 1280, height: 850 }));
  const host = new DesktopHost(directory, () => {});
  const start = host.start();
  assert.equal(host.window.options.width, 1280);
  assert.equal(host.window.options.height, 850);
  assert.equal(host.window.options.x, 80);
  const changed = { x: 110, y: 75, width: 1360, height: 900 };
  host.window.getNormalBounds = () => changed;
  host.window.emit('resize');
  const closing = host.close(); loadShell(); await Promise.all([start, closing]);
  assert.deepEqual(JSON.parse(fs.readFileSync(filename, 'utf8')), changed);
  const next = new DesktopHost(directory, () => {});
  const nextStart = next.start();
  assert.equal(next.window.options.width, 1360);
  assert.equal(next.window.options.height, 900);
  const nextClosing = next.close(); loadShell(); await Promise.all([nextStart, nextClosing]);
});

test('platform session snapshots are local and reflect failures of the owned internal capability', async () => {
  const host = new DesktopHost('C:/test', () => {});
  const start = host.start(); loadShell(); await advance();
  serviceInstance.resolveReady({ server_port: 19000, bootstrap_token: 'offline' }); await start;
  try {
    const snapshot = await host.channel.dispatch('platform-status', {});
    assert.equal(snapshot.items.length, 5);
    assert.ok(snapshot.items.every(item => item.available && item.login.state === 'unknown'));
    assert.ok(Object.keys(platforms).every(role => !host.views.items.get(role).url));
    serviceInstance.emit('worker-failed', { role: 'media', message: 'fixture failure' });
    const failed = await host.channel.dispatch('platform-status', {});
    assert.equal(failed.items.find(item => item.platform === 'boss').available, true);
    assert.ok(failed.items.filter(item => item.platform !== 'boss').every(item => !item.available));
  } finally { await host.close(); }
});

test('only the trusted local main frame can navigate; unauthenticated and foreign frames cannot open platforms',async()=>{
  const host=new DesktopHost('C:/test',()=>{});
  const start=host.start();loadShell();await advance();
  serviceInstance.resolveReady({server_port:19000,bootstrap_token:'offline'});await start;
  try{
    const manage=host.views.items.get('manage').webContents;
    manage.mainFrame={url:'http://127.0.0.1:19000/collect'};
    const event={sender:manage,senderFrame:manage.mainFrame};
    host.views.select('manage');
    const errorCount=errorBoxes.length;
    ipcMain.emit('offer:manage-select',event,'company');assert.equal(host.views.active,'manage');
    await advance();
    assert.equal(errorBoxes.length,errorCount+1);
    assert.equal(errorBoxes.at(-1).parent,host.window);
    assert.equal(errorBoxes.at(-1).options.type,'error');
    assert.equal(errorBoxes.at(-1).options.message,'请先完成飞书登录');
    await host.channel.dispatch('desktop-authenticated',{authenticated:true});
    ipcMain.emit('offer:manage-select',{sender:manage,senderFrame:{url:manage.mainFrame.url}},'company');
    assert.equal(host.views.active,'manage');
    ipcMain.emit('offer:manage-select',event,'company');assert.equal(host.views.active,'company');
    await host.channel.dispatch('desktop-authenticated',{authenticated:false});assert.equal(host.views.active,'manage');
    const before=externalURLs.length;
    ipcMain.emit('offer:manage-auth',event,'https://accounts.feishu.cn.evil.test/open-apis/authen/v1/authorize');
    assert.equal(externalURLs.length,before);
    ipcMain.emit('offer:manage-auth',event,'https://accounts.feishu.cn/open-apis/authen/v1/authorize?state=offline');
    assert.equal(externalURLs.length,before+1);
  }finally{await host.close();}
});
