'use strict';
const { WebContentsView, session, shell } = require('electron');
const path = require('node:path');

const PREFERENCES = Object.freeze({ sandbox: true, contextIsolation: true,
  nodeIntegration: false, webSecurity: true });
const PLATFORMS = require('../platforms.json');
const STORAGE = require('../storage-contract.json');
const BROWSER_URLS = Object.freeze(Object.fromEntries(
  Object.entries(PLATFORMS).map(([role, config]) => [role, config.home])));

class Views {
  constructor(window, onPageState = () => {}, boss = {}, onError = () => {}) {
    this.window = window;
    this.active = 'manage';
    this.ready = false;
    this.items = new Map();
    this.collecting = new Map();
    this.appliedBounds = new WeakMap();
    this.problems = new Map();
    this.onPageState = onPageState;
    this.onError = onError;
    this.boss = boss;
    // 与单行标题栏同高。壳层量完真实高度后会立刻覆盖这个初值。
    this.toolbarHeight = 40;
    this.contentLayout = { railWidth: 0, headerHeight: 0 };
    window.on('resize', () => this.layout());
  }

  publish(status) {
    if (this.window.isDestroyed()) return;
    const contents = this.items.get(this.active)?.webContents;
    const state = { active: this.active, bossRole: this.boss.getBossRole?.() || 'company', ready: this.ready,
      collecting: this.isCollecting(this.active),
      searching: this.collecting.get(this.active)?.mode === 'search-only',
      canBack: !this.isCollecting(this.active) && !!contents && !contents.isDestroyed() && contents.navigationHistory.canGoBack(),
      status: status || '', maximized: this.window.isMaximized() };
    this.window.webContents.send('offer:state', state);
    this.items.get('manage')?.webContents.send?.('offer:state',state);
  }

  report(key, message) {
    const previous = this.problems.get(key);
    if (message) this.problems.set(key, message);
    else this.problems.delete(key);
    if (message && previous !== message) this.onError(message);
    this.publish();
  }

  isCollecting(role) { return this.collecting.has(role); }

  setCollecting(role, value, mode = 'collect') {
    if(value===this.isCollecting(role) || !this.items.has(role))return;
    if(value) {
      this.collecting.set(role,{...this.contentLayout, mode});
      if(!this.lockView) {
        this.lockView=new WebContentsView({webPreferences:{...PREFERENCES}});
        this.lockView.setBackgroundColor?.('#00000000');
        this.lockView.webContents.setWindowOpenHandler(()=>({action:'deny'}));
        this.lockView.webContents.on('will-navigate',event=>event.preventDefault());
        this.lockView.webContents.loadFile(path.join(__dirname,'collection-lock.html')).catch(error=>this.onError(error.message));
      }
    } else this.collecting.delete(role);
    this.selectionKey=null;this.select(this.active,false);
    if(value && this.active===role && this.items.get(role).webContents.isFocused?.())this.lockView.webContents.focus();
  }

  select(name, loadHome = true) {
    if (name === 'boss') name = this.boss.getBossRole?.() || 'company';
    if (!this.items.has(name) || this.window.isDestroyed()) throw new Error('页签未就绪');
    if (['company', 'recruit'].includes(name)) {
      if (this.boss.canSelectBoss && !this.boss.canSelectBoss(name)) throw new Error('BOSS 采集中，请等待任务结束后切换');
      this.boss.setBossRole?.(name);
    }
    const selectionKey = `${name}:${this.contentLayout.railWidth > 0}`;
    const changed = this.selectionKey !== selectionKey;
    this.active = name;
    // Hidden native siblings can retain stale compositor surfaces on Windows.
    // Collecting surfaces remain rendered underneath the selected view; idle
    // native pages keep the existing detach-on-switch behavior.
    if (changed) {
      for (const view of this.items.values()) {
        if([...this.collecting.keys()].some(role=>this.items.get(role)===view))continue;
        view.setVisible(false);
        this.window.contentView.removeChildView(view);
      }
      if(this.lockView){this.lockView.setVisible(false);this.window.contentView.removeChildView(this.lockView);}
      for(const role of this.collecting.keys()) {
        const view=this.items.get(role);
        this.window.contentView.addChildView(view,0);view.setVisible(true);
      }
      const manage=this.items.get('manage');
      if (manage && name!=='manage' && this.contentLayout.railWidth>0) {
        this.window.contentView.addChildView(manage);manage.setVisible(true);
        this.appliedBounds.delete(manage);
      }
      const selected = this.items.get(name);
      this.window.contentView.addChildView(selected);
      this.appliedBounds.delete(selected);
      this.layout();
      selected.setVisible(true);
      if(this.isCollecting(name)) {
        this.window.contentView.addChildView(this.lockView);
        this.lockView.setBounds(selected.getBounds());this.lockView.setVisible(true);
      }
      if (PLATFORMS[name]?.kind !== 'content') selected.webContents.focus();
      this.selectionKey = selectionKey;
    }
    const contents = this.items.get(name).webContents;
    if (loadHome && PLATFORMS[name] && ['', 'about:blank'].includes(contents.getURL())) {
      contents.loadURL(BROWSER_URLS[name]).catch(error => this.report(name, error.message));
    }
    this.publish();
  }

  layout() {
    if (this.window.isDestroyed()) return;
    let [width, height] = this.window.getContentSize();
    if (width > 0 && height > 0) this.lastContentSize = [width, height];
    else {
      // Minimized Windows can report a zero client area. Preserve the page's
      // layout without restoring or raising the native window.
      const normal = this.window.getNormalBounds?.();
      [width, height] = this.lastContentSize || [normal?.width, normal?.height];
      if (!(width > 0 && height > 0)) return;
    }
    const top = Math.min(height, this.toolbarHeight);
    for (const [role,view] of this.items) {
      const layout=this.collecting.get(role) || this.contentLayout;
      const x=role==='manage'?0:Math.min(layout.railWidth,Math.max(0,width-320));
      const y=role==='manage'?top:Math.min(height,top+layout.headerHeight);
      const bounds = { x, y, width:width-x, height:Math.max(0,height-y) };
      const previous = this.appliedBounds.get(view);
      if (previous && Object.keys(bounds).every(key => bounds[key] === previous[key])) continue;
      view.setBounds(bounds);
      this.appliedBounds.set(view, bounds);
    }
    if(this.lockView && this.isCollecting(this.active))this.lockView.setBounds(this.items.get(this.active).getBounds());
  }

  setContentLayout(value) {
    if(!value || !Number.isFinite(value.railWidth) || value.railWidth<0 || value.railWidth>400 ||
        !Number.isFinite(value.headerHeight) || value.headerHeight<0 || value.headerHeight>160)return;
    this.contentLayout={railWidth:Math.ceil(value.railWidth),headerHeight:Math.ceil(value.headerHeight)};
    if(this.isCollecting(this.active))Object.assign(this.collecting.get(this.active), this.contentLayout);
    this.layout();
  }

  setToolbarHeight(height) {
    if (!Number.isFinite(height) || height < 32 || height > 200) return;
    this.toolbarHeight = Math.ceil(height);
    this.layout();
  }

  back() {
    if(this.isCollecting(this.active))throw new Error('采集中，页面已锁定');
    const history = this.items.get(this.active)?.webContents.navigationHistory;
    if (history?.canGoBack()) history.goBack();
  }

  reload() { if(this.isCollecting(this.active))throw new Error('采集中，页面已锁定');this.items.get(this.active)?.webContents.reload(); }

  create(name, address) {
    if (!Object.hasOwn(STORAGE.partitions, name)) throw new Error('未知持久会话');
    const partition = session.fromPartition(STORAGE.partitions[name === 'recruit' ? 'company' : name]);
    partition.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    partition.setPermissionCheckHandler(() => false);
    const view = new WebContentsView({ webPreferences: { ...PREFERENCES, session: partition,
      ...(name==='manage'?{preload:path.join(__dirname,'manage-preload.cjs')}:{}),
      ...(name==='douyin'?{preload:path.join(__dirname,'douyin-navigation-preload.cjs')}:{}),
      backgroundThrottling: true } });
    const contents = view.webContents;
    if (name === 'douyin') contents.on('dom-ready', () => {
      if (!contents.getURL().startsWith('https://www.douyin.com/')) return;
      const icons = ':is(#douyin-header,.BFXWU9R6,.bXkCQMZn) :is(.aBnh3mJz,.JUwOkKOl)';
      contents.insertCSS(icons + ',' + icons + ' * { -webkit-app-region: no-drag !important; }',
        { cssOrigin: 'user' }).catch(error => this.report(name, error.message));
    });
    contents.on('focus',()=>{
      if(!this.isCollecting(name))return;
      const target=this.isCollecting(this.active)?this.lockView:this.items.get(this.active);
      target?.webContents.focus();
    });
    const record = (event, details = {}) => {
      if (contents.isDestroyed()) return;
      let address = '';
      try { const url = new URL(contents.getURL()); address = url.origin + url.pathname; } catch {}
      this.onPageState(name, { event, address, at: new Date().toISOString(), ...details });
    };
    const allowed = url => {
      try {
        const parsed = new URL(url);
        if (name!=='manage' && url==='about:blank' && ['', 'about:blank'].includes(contents.getURL())) return true;
        return name === 'manage' ? parsed.origin === new URL(address).origin : parsed.protocol === 'https:';
      } catch { return false; }
    };
    contents.on('will-navigate', (event, url) => { if (!allowed(url)) event.preventDefault(); });
    contents.on('will-redirect', (event, url) => { if (!allowed(url)) event.preventDefault(); });
    contents.on('will-attach-webview', event => event.preventDefault());
    contents.setWindowOpenHandler(({ url }) => {
      if (allowed(url)) contents.loadURL(url).catch(error => this.report(name, error.message));
      else if (name === 'manage' && /^https:\/\//.test(url)) shell.openExternal(url).catch(() => {});
      return { action: 'deny' };
    });
    contents.on('did-navigate', () => this.publish());
    contents.on('did-navigate-in-page', () => this.publish());
    contents.on('did-start-loading', () => record('loading'));
    contents.on('did-finish-load', () => {
      this.report(name, '');
      record('loaded');
      if (PLATFORMS[name]?.kind !== 'content') return;
      contents.executeJavaScriptInIsolatedWorld(999, [{ code: `({
        readyState: document.readyState,
        title: document.title,
        bodyCharacters: (document.body?.innerText || '').trim().length,
        htmlCharacters: document.documentElement?.outerHTML.length || 0,
        childElements: document.body?.childElementCount || 0,
        searchControls: location.hostname==='www.baidu.com' ? [...document.querySelectorAll('input:not([type="hidden"]),textarea,[contenteditable="true"]')].slice(0,20).map(node=>{
          const r=node.getBoundingClientRect(),s=getComputedStyle(node),x=Math.round(r.left+r.width/2),y=Math.round(r.top+r.height/2);
          const top=document.elementFromPoint(x,y);
          return {tag:node.tagName,id:node.id,name:node.getAttribute('name'),placeholder:node.getAttribute('placeholder'),
            disabled:!!node.disabled,readOnly:!!node.readOnly,rect:{x:r.x,y:r.y,width:r.width,height:r.height},
            visibility:s.visibility,display:s.display,opacity:s.opacity,top:top?{tag:top.tagName,id:top.id,classes:String(top.className).slice(0,160)}:null};
        }) : undefined
      })` }]).then(page => record('loaded', { page })).catch(() => record('inspection-failed'));
    });
    contents.on('did-fail-load', (_event, code, message, _url, mainFrame) => {
      if (mainFrame && code !== -3) {
        record('load-failed', { code, message });
        this.report(name, `页面加载失败：${message}`);
      }
    });
    contents.on('render-process-gone', (_event, details) => {
      record('renderer-gone', { reason: details?.reason });
      this.report(name, '页面进程退出，请刷新页签');
    });
    if (name === this.active) this.window.contentView.addChildView(view);
    this.items.set(name, view);
    view.setVisible(name === this.active);
    this.layout();
    return view;
  }

  close() {
    if(this.lockView && !this.lockView.webContents.isDestroyed())this.lockView.webContents.close();
    this.collecting.clear();
    for (const view of this.items.values()) {
      if (!view.webContents.isDestroyed()) view.webContents.close();
    }
    this.items.clear();
  }
}

module.exports = { Views, PREFERENCES, BROWSER_URLS, PLATFORMS };
