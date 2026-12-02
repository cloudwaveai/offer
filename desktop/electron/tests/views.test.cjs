'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const Module = require('node:module');

// 内存替身验证原生页面布局与权限，不启动 Electron 或加载页面。
const partitions = new Map();
class FakeView {
  constructor(options) {
    this.options = options;
    this.webContents = new EventEmitter();
    Object.assign(this.webContents, { setWindowOpenHandler() {}, isDestroyed: () => false,
      navigationHistory: { canGoBack: () => false }, focus() {}, close() {},
      getURL: () => this.url || '', loadURL: async url => { this.url = url; }, loadFile: async file => { this.file = file; } });
  }
  setBounds(bounds) { this.bounds = bounds; }
  setVisible(visible) { this.visible = visible; }
  getBounds() { return this.bounds; }
}
const load = Module._load;
let Views;
try {
  Module._load = function(name, parent, isMain) {
    if (name === 'electron') return { WebContentsView: FakeView, shell: {}, session: {
      fromPartition(name) {
        if (!partitions.has(name)) partitions.set(name, {
          setPermissionRequestHandler(handler) { this.request = handler; },
          setPermissionCheckHandler(handler) { this.check = handler; },
        });
        return partitions.get(name);
      },
    } };
    return load.call(this, name, parent, isMain);
  };
  ({ Views } = require('../views.cjs'));
} finally { Module._load = load; }

function fixture() {
  const window = new EventEmitter();
  const children = [];
  Object.assign(window, { isDestroyed: () => false, isMaximized: () => false,
    getContentSize: () => [1000, 650], contentView: { children, addChildView(view,position) {
      const index = children.indexOf(view);
      if (index !== -1) children.splice(index, 1);
      if(position===undefined)children.push(view);else children.splice(position,0,view);
    }, removeChildView(view) {
      const index=children.indexOf(view);
      if(index!==-1)children.splice(index,1);
    } },
    webContents: { send() {} } });
  return { window, views: new Views(window) };
}

test('collecting pages stay rendered under other modules with frozen layout and a separate input shield', () => {
  const {window,views}=fixture();
  const manage=views.create('manage','http://127.0.0.1:8000'),page=views.create('baidu','https://www.baidu.com/');
  views.setContentLayout({railWidth:180,headerHeight:48});views.select('baidu',false);
  const bounds={...page.bounds};views.setCollecting?.('baidu',true);
  assert.equal(window.contentView.children.at(-1),views.lockView);
  assert.deepEqual(views.lockView.bounds,bounds);
  assert.equal(views.isCollecting('baidu'),true);
  assert.equal(views.lockView.options.webPreferences.sandbox,true);
  let focus=0;views.lockView.webContents.focus=()=>focus++;
  page.webContents.emit('focus');assert.equal(focus,1);
  views.select('manage');views.setContentLayout({railWidth:180,headerHeight:0});
  assert.equal(page.visible,true);assert.ok(window.contentView.children.includes(page));
  assert.equal(window.contentView.children[0],page);
  assert.deepEqual(page.bounds,bounds);assert.equal(window.contentView.children.at(-1),manage);
  assert.equal(page.url,undefined,'switching cannot navigate the collecting page');
  views.setCollecting('baidu',false);
  assert.equal(page.visible,false);assert.ok(!window.contentView.children.includes(page));
});

test('a collecting page denies manual back and reload without blocking workspace selection', () => {
  const {views}=fixture();views.create('manage','http://127.0.0.1:8000');
  const page=views.create('weibo','https://m.weibo.cn/');let back=0,reloads=0;
  page.webContents.navigationHistory={canGoBack:()=>true,goBack:()=>back++};page.webContents.reload=()=>reloads++;
  views.select('weibo',false);views.setCollecting?.('weibo',true);
  assert.throws(()=>views.back(),/采集/);assert.throws(()=>views.reload(),/采集/);
  assert.equal(back,0);assert.equal(reloads,0);
  views.select('manage');assert.equal(views.active,'manage');
  views.setCollecting('weibo',false);views.select('weibo',false);views.back();views.reload();
  assert.equal(back,1);assert.equal(reloads,1);
});

test('page errors use the dialog callback once and never become titlebar status text', () => {
  const { window } = fixture(), messages = [], states = [];
  window.webContents.send = (_event,state) => states.push(state);
  const views = new Views(window, () => {}, {}, message => messages.push(message));
  views.report('weibo','页面加载失败');
  views.report('weibo','页面加载失败');
  assert.deepEqual(messages,['页面加载失败']);
  assert.equal(states.at(-1).status,'');
  views.report('weibo','');views.report('weibo','页面加载失败');
  assert.equal(messages.length,2);
});

test('native pages leave room for measured controls and reject invalid heights', () => {
  const { window, views } = fixture();
  const page = views.create('manage', 'http://127.0.0.1:8000');
  assert.deepEqual(page.bounds, { x: 0, y: 40, width: 1000, height: 610 });
  views.setToolbarHeight(96.2);
  assert.deepEqual(page.bounds, { x: 0, y: 97, width: 1000, height: 553 });
  for (const height of [NaN, Infinity, '100', 31, 201]) views.setToolbarHeight(height);
  assert.equal(page.bounds.y, 97);
  window.getContentSize = () => [1000, 50];
  window.emit('resize');
  assert.deepEqual(page.bounds, { x: 0, y: 50, width: 1000, height: 0 });
});

test('BOSS roles share the existing job-seeker session with sandbox and denied permissions', () => {
  const { views } = fixture();
  const recruit = views.create('recruit', 'https://www.zhipin.com/');
  const company = views.create('company', 'https://www.zhipin.com/');
  assert.equal(recruit.options.webPreferences.session, company.options.webPreferences.session);
  assert.equal(recruit.options.webPreferences.session, partitions.get('persist:company'));
  for (const page of [recruit, company]) {
    const prefs = page.options.webPreferences;
    assert.equal(prefs.sandbox, true);
    assert.equal(prefs.contextIsolation, true);
    assert.equal(prefs.nodeIntegration, false);
    assert.equal(prefs.webSecurity, true);
    assert.equal(prefs.backgroundThrottling, true);
    assert.equal(prefs.preload, undefined);
    let allowed;
    prefs.session.request(null, 'camera', value => { allowed = value; });
    assert.equal(allowed, false);
    assert.equal(prefs.session.check(), false);
  }
});

test('BOSS selection remembers the role and rejects switching during a lease', () => {
  const {window}=fixture(); let remembered='company', busy=false;
  const views=new Views(window,()=>{}, {getBossRole:()=>remembered, setBossRole:role=>{remembered=role;},
    canSelectBoss:()=>!busy});
  views.create('manage','http://127.0.0.1:8000');
  views.create('company','https://www.zhipin.com/');views.create('recruit','https://www.zhipin.com/');
  views.select('boss');assert.equal(views.active,'company');
  views.select('recruit');assert.equal(remembered,'recruit');
  views.select('manage');views.select('boss');assert.equal(views.active,'recruit');
  busy=true;assert.throws(()=>views.select('company'),/采集/);
  assert.equal(views.active,'recruit');assert.equal(remembered,'recruit');
});

test('local blank initialization is allowed only before a content page is loaded', () => {
  const {views}=fixture();const page=views.create('weibo','https://m.weibo.cn/');
  let blocked=false;const event={preventDefault(){blocked=true;}};
  page.webContents.emit('will-navigate',event,'about:blank');
  assert.equal(blocked,false);
  page.url='https://m.weibo.cn/';
  page.webContents.emit('will-navigate',event,'about:blank');
  assert.equal(blocked,true);
});

test('content sources retain separate sessions and load their home only when selected', () => {
  const { views } = fixture();
  const pages = ['douyin', 'weibo', 'toutiao', 'baidu'].map(role => views.create(role, 'https://example.com'));
  assert.equal(new Set(pages.map(page => page.options.webPreferences.session)).size, 4);
  assert.ok(pages.every(page => page.options.webPreferences.backgroundThrottling === true));
  assert.ok(pages.every(page => !page.url));
  views.select('weibo');
  assert.equal(pages[1].url, 'https://m.weibo.cn/');
  assert.ok(!pages[0].url && !pages[2].url && !pages[3].url);
  views.select('baidu', false);
  assert.equal(pages[3].url, undefined);
});

test('BOSS pages load only on explicit selection and selecting again never reloads the page',()=>{
  const {views}=fixture();const page=views.create('recruit','https://www.zhipin.com/');
  assert.equal(page.url,undefined);
  views.select('recruit',false);assert.equal(page.url,undefined);
  views.select('recruit');assert.equal(page.url,'https://www.zhipin.com/web/chat/search');
  page.url='https://www.zhipin.com/web/passport/zp/403.html';
  views.select('recruit');assert.equal(page.url,'https://www.zhipin.com/web/passport/zp/403.html');
});

test('switching tabs mounts only the selected native view while preserving every session', () => {
  const { window, views } = fixture();
  const weibo = views.create('weibo', 'https://m.weibo.cn/');
  const manage = views.create('manage', 'http://127.0.0.1:8000');
  assert.equal(window.contentView.children.at(-1), manage);
  views.select('weibo');
  assert.equal(window.contentView.children.at(-1), weibo);
  assert.equal(weibo.visible, true);
  assert.equal(manage.visible, false);
  views.select('manage');
  assert.equal(window.contentView.children.at(-1), manage);
  views.select('weibo');
  assert.equal(window.contentView.children.at(-1), weibo);
  assert.deepEqual(window.contentView.children, [weibo]);
  assert.equal(views.items.get('manage'),manage);
  assert.equal(views.items.get('weibo'),weibo);
  views.select('weibo',false);
  assert.deepEqual(window.contentView.children,[weibo]);
});

test('selecting a native view reapplies layout after it is reattached', () => {
  const { window, views } = fixture();
  const page = views.create('weibo', 'https://m.weibo.cn/');
  const add = window.contentView.addChildView.bind(window.contentView);
  window.contentView.addChildView = view => { add(view); view.setBounds({x:0,y:0,width:0,height:0}); };
  views.select('weibo', false);
  assert.deepEqual(page.bounds, {x:0,y:40,width:1000,height:610});
  assert.equal(page.url, undefined);
});

test('selecting a media tab never activates its WebContents or native window', () => {
  const { views } = fixture();
  const page=views.create('toutiao','https://www.toutiao.com/');
  page.webContents.focus=()=>{throw Error('media tab must not activate the window');};
  views.select('toutiao',false);
  assert.equal(page.visible,true);
});

test('minimizing preserves page dimensions without restoring the native window', () => {
  const { window, views } = fixture();
  const page = views.create('weibo', 'https://m.weibo.cn/');
  window.getContentSize = () => [0, 0];
  window.emit('resize');
  views.select('weibo', false);
  assert.deepEqual(page.bounds, {x:0,y:40,width:1000,height:610});
});

test('an initially minimized window uses its saved normal dimensions', () => {
  const { window, views } = fixture();
  window.getContentSize = () => [0, 0];
  window.getNormalBounds = () => ({x:200,y:100,width:1440,height:960});
  const page = views.create('weibo', 'https://m.weibo.cn/');
  assert.deepEqual(page.bounds, {x:0,y:40,width:1440,height:920});
});

test('page diagnostics distinguish load failures and empty documents without recording URL tokens', async () => {
  const { window } = fixture();
  const records = [];
  const views = new Views(window, (role, state) => records.push({ role, ...state }));
  const page = views.create('weibo', 'https://m.weibo.cn/');
  page.url = 'https://m.weibo.cn/login?token=private#secret';
  page.webContents.emit('did-fail-load', {}, -105, 'ERR_NAME_NOT_RESOLVED', page.url, true);
  assert.equal(records.at(-1).event, 'load-failed');
  assert.equal(records.at(-1).code, -105);
  assert.equal(records.at(-1).address, 'https://m.weibo.cn/login');
  page.webContents.executeJavaScriptInIsolatedWorld = async () => ({ readyState: 'complete', bodyCharacters: 0 });
  page.webContents.emit('did-finish-load');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(records.at(-1).event, 'loaded');
  assert.equal(records.at(-1).page.bodyCharacters, 0);
  assert.ok(!JSON.stringify(records).includes('private'));
});

test('desktop navigation stays mounted beside platform content and layout rejects invalid dimensions', () => {
  const {window,views}=fixture();
  const manage=views.create('manage','http://127.0.0.1:8000');
  const company=views.create('company','https://www.zhipin.com/');
  views.setContentLayout({railWidth:208,headerHeight:64});
  views.select('company',false);
  assert.deepEqual(window.contentView.children,[manage,company]);
  assert.equal(manage.visible,true);
  assert.deepEqual(manage.bounds,{x:0,y:40,width:1000,height:610});
  assert.deepEqual(company.bounds,{x:208,y:104,width:792,height:546});
  for(const bad of [{railWidth:-1,headerHeight:64},{railWidth:2000,headerHeight:64},{railWidth:208,headerHeight:NaN}]) views.setContentLayout(bad);
  assert.deepEqual(company.bounds,{x:208,y:104,width:792,height:546});
  views.select('manage');assert.deepEqual(window.contentView.children,[manage]);
});

test('reselecting the current page preserves its compositor attachment and focus', () => {
  const { window, views } = fixture();
  const manage = views.create('manage', 'http://127.0.0.1:8000');
  views.create('company', 'https://www.zhipin.com/');
  views.select('manage');
  let added = 0, removed = 0, focused = 0;
  const add = window.contentView.addChildView.bind(window.contentView);
  const remove = window.contentView.removeChildView.bind(window.contentView);
  window.contentView.addChildView = page => { added++; add(page); };
  window.contentView.removeChildView = page => { removed++; remove(page); };
  manage.webContents.focus = () => { focused++; };
  for (let index = 0; index < 20; index++) views.select('manage');
  assert.deepEqual({ added, removed, focused }, { added: 0, removed: 0, focused: 0 });
  assert.deepEqual(window.contentView.children, [manage]);
});

test('unchanged layouts skip native bounds updates but resizing and reattaching apply them', () => {
  const { window, views } = fixture();
  const manage = views.create('manage', 'http://127.0.0.1:8000');
  const company = views.create('company', 'https://www.zhipin.com/');
  views.setContentLayout({ railWidth: 160, headerHeight: 56 });
  views.select('manage');
  let writes = 0;
  for (const page of [manage, company]) {
    const set = page.setBounds.bind(page);
    page.setBounds = bounds => { writes++; set(bounds); };
  }
  for (let index = 0; index < 20; index++) {
    views.setContentLayout({ railWidth: 160, headerHeight: 56 });
    window.emit('resize');
  }
  assert.equal(writes, 0);
  window.getContentSize = () => [1200, 800]; window.emit('resize');
  assert.equal(writes, 2);
  views.select('company', false);
  assert.deepEqual(company.bounds, { x: 160, y: 96, width: 1040, height: 704 });
  assert.ok(writes > 2);
});
