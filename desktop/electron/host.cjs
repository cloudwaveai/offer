'use strict';
const { app, BrowserWindow, ipcMain, shell, screen, dialog } = require('electron');
const path = require('node:path');
const fs = require('node:fs');
const { pathToFileURL } = require('node:url');
const { NativeBrowser } = require('./native-browser.cjs');
const { LocalService } = require('./service.cjs');
const { CommandChannel } = require('./command-channel.cjs');
const { BaiduNative } = require('./baidu-native.cjs');
const { prepareBaiduWindow } = require('./baidu-window.cjs');
const { Views, PREFERENCES, BROWSER_URLS, PLATFORMS } = require('./views.cjs');
const { MediaGuards } = require('./media-guard.cjs');
const { loadWindowBounds, trackWindowBounds } = require('./window-state.cjs');
const { PlatformSessions } = require('./platform-sessions.cjs');
const { ErrorDialogs } = require('./error-dialogs.cjs');

class DesktopHost {
  constructor(dataDirectory, fail) {
    this.dataDirectory = dataDirectory;
    this.fail = fail;
    this.stopping = false;
    this.browsers = new Map();
    this.handlers = new Map();
    this.shellURL = pathToFileURL(path.join(__dirname, 'shell.html')).href;
    this.mediaGuards = new MediaGuards(dataDirectory);
    this.pageGuards = new Map();
    this.bossRole = 'company';
    this.userAuthenticated = false;
    this.internalReady = false;
    this.failedWorkers = new Set();
    this.errorDialogs = new ErrorDialogs(message => dialog.showMessageBox(this.window, {
      type: 'error', title: '操作失败', message, buttons: ['确定'], defaultId: 0, cancelId: 0, noLink: true,
    }), () => !this.stopping && this.window && !this.window.isDestroyed());
    this.platformSessions = new PlatformSessions(dataDirectory, { bossRole: () => this.bossRole });
    this.bossPreference = path.join(dataDirectory, 'boss-view.json');
    try {
      const saved = JSON.parse(fs.readFileSync(this.bossPreference, 'utf8'));
      if (['company', 'recruit'].includes(saved.role)) this.bossRole = saved.role;
    } catch (error) { if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error; }
  }

  start() { this.startPromise ||= this.initialize(); return this.startPromise; }

  async initialize() {
    const bounds = loadWindowBounds(this.dataDirectory, screen?.getAllDisplays() || []);
    this.window = new BrowserWindow({ ...bounds, minWidth: 1000, minHeight: 680,
      title: '采集工作台', show: false, frame: false, autoHideMenuBar: true,
      backgroundColor: '#e6e6e6',
      webPreferences: { ...PREFERENCES, preload: path.join(__dirname, 'preload.cjs') } });
    this.stopWindowState = trackWindowBounds(this.window, this.dataDirectory);
    const pageStates = {};
    this.views = new Views(this.window, (role, state) => {
      pageStates[role] = state;
      try {
        fs.writeFileSync(path.join(this.dataDirectory, 'logs', 'browser-status.json'), JSON.stringify(pageStates, null, 2));
      } catch { /* Diagnostics must never interrupt page loading. */ }
    }, {
      getBossRole: () => this.bossRole,
      setBossRole: role => {
        if (role === this.bossRole) return;
        fs.writeFileSync(this.bossPreference, JSON.stringify({ role }));
        this.bossRole = role;
      },
      canSelectBoss: role => !this.browsers.get(role === 'company' ? 'recruit' : 'company')?.lease,
    }, message => { void this.errorDialogs.show(message); });
    for (const event of ['focus','blur','show','hide','minimize','restore']) {
      this.window.on(event,()=>this.baiduInputState());
    }
    this.window.setMenu(null);
    this.window.webContents.on('will-navigate', (event, url) => { if (url !== this.shellURL) event.preventDefault(); });
    this.window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    this.window.once('ready-to-show', () => this.window.show());
    for (const [name, action] of [['select', value => this.views.select(value)],
      ['back', () => this.views.back()], ['reload', () => this.views.reload()],
      ['layout', height => this.views.setToolbarHeight(height)],
      ['window', action => {
        if (action === 'minimize') this.window.minimize();
        else if (action === 'maximize') {
          if (this.window.isMaximized()) this.window.unmaximize(); else this.window.maximize();
        } else if (action === 'close') this.window.close();
      }]]) {
      const handler = (event, value) => {
        if (!this.trustedIPC(event)) return;
        try { action(value); } catch (error) { void this.errorDialogs.show(error.message); }
      };
      this.handlers.set(`offer:${name}`, handler);
      ipcMain.on(`offer:${name}`, handler);
    }
    this.window.on('maximize', () => this.views.publish());
    this.window.on('unmaximize', () => this.views.publish());
    for(const [name,action] of [
      ['select',role=>{
        if(role!=='manage' && !this.userAuthenticated)throw new Error('请先完成飞书登录');
        if(!['manage','boss',...Object.keys(PLATFORMS)].includes(role))throw new Error('无效的平台');
        this.views.select(role);
      }],
      ['layout',size=>this.views.setContentLayout(size)],
      ['state',()=>this.views.publish()],
      ['back',()=>this.views.back()],['reload',()=>this.views.reload()],
      ['auth',url=>{
        const parsed=new URL(url);
        if(parsed.protocol!=='https:' || parsed.hostname!=='accounts.feishu.cn' || parsed.port ||
            parsed.username || parsed.password || parsed.pathname!=='/open-apis/authen/v1/authorize')
          throw new Error('无效的飞书授权地址');
        shell.openExternal(parsed.href).catch(()=>this.errorDialogs.show('无法打开飞书授权页面'));
      }],
    ]) {
      const handler=(event,value)=>{
        if(!this.trustedManageIPC(event))return;
        try{action(value);}catch(error){void this.errorDialogs.show(error.message);}
      };
      this.handlers.set(`offer:manage-${name}`,handler);ipcMain.on(`offer:manage-${name}`,handler);
    }
    await this.window.loadFile(path.join(__dirname, 'shell.html'));
    if (this.stopping) return;
    this.channel = new CommandChannel(async (action, payload) => {
      if (this.stopping) throw new Error('宿主未就绪');
      if (action === 'platform-status') {
        if (payload?.refresh === true) await this.platformSessions.checkAll();
        const snapshot = this.platformSessions.snapshot();
        return { ...snapshot, items: snapshot.items.map(item => ({ ...item,
          available: this.internalReady && !this.failedWorkers.has(item.platform === 'boss' ? this.bossRole : 'media'),
          blocked: item.platform === 'boss' ? false : this.mediaGuards.status(item.platform).blocked,
        })) };
      }
      if(action==='desktop-authenticated') {
        this.userAuthenticated=payload?.authenticated===true;
        if(!this.userAuthenticated && this.views.items.has('manage'))this.views.select('manage');
        this.views.publish();
        return {authenticated:this.userAuthenticated};
      }
      if(action==='media-status'){
        if(PLATFORMS[payload?.role]?.kind!=='content')throw new Error('无效的平台');
        return { ...this.mediaGuards.status(payload.role),
          ...(payload.role==='baidu'?{interaction:this.baiduInputState()}: {}) };
      }
      if (action==='media-clear') {
        if (PLATFORMS[payload?.role]?.kind!=='content') throw new Error('无效的平台');
        return this.mediaGuards.clear(payload.role);
      }
      if (['baidu-start', 'baidu-read', 'baidu-next', 'baidu-browse', 'baidu-release', 'baidu-touch'].includes(action)) {
        if (!this.baidu) throw new Error('百度内置页面未就绪');
        if(action==='baidu-start' && this.userAuthenticated)this.views.select('baidu',false);
        if(['baidu-start','baidu-next','baidu-browse'].includes(action) && this.userAuthenticated && (this.views.active==='baidu' || this.views.isCollecting('baidu'))) {
          // Windows suspends native input on minimized surfaces. Keep rendering
          // behind every other application, without activating this window.
          await prepareBaiduWindow(this.window);
        }
        const guard=this.pageGuards.get('baidu');
        if (['baidu-start','baidu-next'].includes(action)) await guard.check({navigate:true});
        else if(action==='baidu-browse')await guard.check({input:true});
        else if (action==='baidu-read') await guard.check({allowUnloaded:true,allowLoading:true});
        else if (action==='baidu-touch' && guard.status().blocked) await guard.check();
        const result=await this.baidu[action.slice(6)](payload);
        if (result.state==='risk') this.mediaGuards.block('baidu','verification_or_access_restricted');
        if (action==='baidu-start' && result.lease) {
          try { if(this.userAuthenticated)this.views.select('baidu',false); }
          catch(error){this.baidu.releaseAll();throw error;}
        }
        return result;
      }
      if (['browser-info', 'browser-open', 'browser-poll', 'browser-command', 'browser-release'].includes(action)) {
        if (!payload || payload.role === 'baidu') throw new Error('无效的平台操作');
        const browser = this.browsers.get(payload.role);
        if (!browser) throw new Error('平台页面未就绪');
        if (action === 'browser-open' && ['company', 'recruit'].includes(payload.role) &&
            this.browsers.get(payload.role === 'company' ? 'recruit' : 'company')?.lease)
          throw new Error('BOSS 另一端正在采集');
        if (action==='browser-open' && (PLATFORMS[payload.role]?.kind==='content' || payload.role==='company')) {
          const opened=browser.open(['douyin','toutiao'].includes(payload.role) && payload.mode === 'search-only' ? 'search-only' : 'collect');
          try { if(this.userAuthenticated)this.views.select(payload.role,false); }
          catch (error) { browser.releaseAll(); throw error; }
          return {...opened,target:browser.info()};
        }
        return browser[action.slice(8)](payload);
      }
      if (!this.views.ready) throw new Error('宿主未就绪');
      if (action === 'open-data') {
        const error = await shell.openPath(this.dataDirectory);
        if (error) throw new Error(error);
      } else if (action.startsWith('login-') && Object.hasOwn(BROWSER_URLS, action.slice(6))) {
        if (this.window.isMinimized?.() || this.window.isVisible?.() === false) this.window.showInactive();
        this.views.select(action.slice(6));
      } else if (action.startsWith('browse-') && Object.hasOwn(BROWSER_URLS, action.slice(7))) {
        const role = action.slice(7);
        if(this.views.isCollecting(role))throw new Error('采集中，页面已锁定');
        this.views.select(role, false);
        this.views.items.get(role).webContents.loadURL(payload.url).catch(error => this.views.report(role, error.message));
      } else throw new Error('未知浏览器操作');
    }, (action, error) => {
      fs.appendFileSync(path.join(this.dataDirectory, 'logs', 'host-errors.jsonl'), JSON.stringify({
        at: new Date().toISOString(), action, message: String(error?.message || error).slice(0, 500),
        code:error?.attentionCode||error?.code||'',
      }) + '\n');
    });
    const environment = await this.channel.listen();
    if (this.stopping) return;
    for (const [role, url] of Object.entries(BROWSER_URLS)) {
      const view = this.views.create(role, url);
      this.platformSessions.bind(role, view.webContents);
      const guard=PLATFORMS[role].kind==='content' ? this.mediaGuards.bind(role,view.webContents) : undefined;
      if (guard) this.pageGuards.set(role,guard);
      if (role === 'baidu') {
        this.baidu = new BaiduNative(view.webContents,{guard,
          assetDirectory:path.join(this.dataDirectory,'media-assets'),
          onLeaseChange:active=>this.views.setCollecting(role,active),
          canInput:()=>this.baiduInputState().can_input,
          isForeground:()=>this.window.isFocused?.()===true});
        this.browsers.set(role, this.baidu);
        continue;
      }
      this.browsers.set(role, new NativeBrowser(view.webContents, role,
        { isWindowFocused: () => this.window.isFocused?.() ?? true,
          assetDirectory: path.join(this.dataDirectory, 'media-assets'),
          onLeaseChange:(active,mode)=>this.views.setCollecting(role,active,mode),
          guard,
          getViewState: () => ({ active: this.views.active === role, bounds: view.getBounds(),
            windowVisible: this.window.isVisible(), windowMinimized: this.window.isMinimized() }) }));
    }
    const command = app.isPackaged ? path.join(process.resourcesPath, 'service', 'offer-service.exe') : 'py';
    const args = app.isPackaged ? ['--service'] : ['-3.13', path.resolve(__dirname, '..', 'main.py'), '--service'];
    this.service = new LocalService(command, args, this.dataDirectory, environment);
    this.service.on('failure', this.fail);
    this.service.on('worker-failed', message => {
      this.failedWorkers.add(message.role);
      if (message.role === 'media') this.baidu?.releaseAll();
      for (const [role, browser] of this.browsers) {
        if (role === message.role || (message.role === 'media' && PLATFORMS[role]?.kind === 'content')) browser.releaseAll();
      }
      this.views.report(`worker:${message.role}`, message.message);
    });
    const runtime = await this.service.wait('ready');
    if (this.stopping) return;
    this.service.startHeartbeat();
    const address = `http://127.0.0.1:${runtime.server_port}`;
    this.manageOrigin = address;
    const manage = this.views.create('manage', address);
    const targets = Object.fromEntries(Object.keys(BROWSER_URLS).map(role => [role, `native:${role}`]));
    await this.service.request('targets', { targets }, 30000);
    if (this.stopping) return;
    this.internalReady = true;
    await this.platformSessions.checkAll();
    if (this.stopping) return;
    // Remote platforms are loaded only when explicitly opened or used by a task.
    // Starting/restarting the local app must not revisit unused BOSS accounts.
    await manage.webContents.loadURL(`${address}/?desktop_bootstrap=${encodeURIComponent(runtime.bootstrap_token)}`);
    if (this.stopping) return;
    this.views.ready = true;
    this.views.publish();
  }

  trustedIPC(event) {
    return !this.stopping && this.window && !this.window.isDestroyed() &&
      event.sender === this.window.webContents && event.senderFrame === this.window.webContents.mainFrame &&
      event.senderFrame.url === this.shellURL;
  }

  baiduInputState() {
    const state={window_focused:this.window?.isFocused?.()===true,
      window_minimized:this.window?.isMinimized()===true,window_visible:this.window?.isVisible()===true,
      active_role:this.views?.active||'manage',
      page_focused:this.views?.items.get('baidu')?.webContents.isFocused?.()===true};
    const contents=this.views?.items.get('baidu')?.webContents;
    state.can_input=this.internalReady && this.userAuthenticated && !state.window_minimized && (state.active_role==='baidu' || this.views.isCollecting('baidu')) && !!contents && !contents.isDestroyed();
    const signature=JSON.stringify(state);
    if(signature!==this.lastBaiduInputState) {
      this.lastBaiduInputState=signature;
      const diagnostic={at:new Date().toISOString(),...state};
      try {
        fs.writeFileSync(path.join(this.dataDirectory,'logs','baidu-interaction.json'),JSON.stringify(diagnostic));
        fs.appendFileSync(path.join(this.dataDirectory,'logs','baidu-interaction.jsonl'),JSON.stringify(diagnostic)+'\n');
      } catch { /* Passive diagnostics cannot change the input gate. */ }
    }
    return state;
  }

  trustedManageIPC(event) {
    const contents=this.views?.items.get('manage')?.webContents;
    if(this.stopping || !this.manageOrigin || !contents || event.sender!==contents ||
       event.senderFrame!==contents.mainFrame)return false;
    try{return new URL(event.senderFrame.url).origin===this.manageOrigin;}catch{return false;}
  }

  focus() {
    if (!this.window || this.window.isDestroyed()) return;
    if (this.window.isMinimized()) this.window.restore();
    this.window.show(); this.window.focus();
  }

  close() {
    this.closePromise ||= this.dispose();
    return this.closePromise;
  }

  async dispose() {
    this.stopping = true;
    this.internalReady = false;
    this.platformSessions.close();
    this.stopWindowState?.();
    // 先取消服务等待，再等待启动阶段结束，避免关闭时又创建新资源。
    await this.service?.close();
    await this.startPromise?.catch(() => {});
    for (const [name, handler] of this.handlers) ipcMain.removeListener(name, handler);
    await this.channel?.close();
    for (const browser of this.browsers.values()) browser.close();
    this.mediaGuards.close();
    this.views?.close();
  }
}

module.exports = { DesktopHost };
