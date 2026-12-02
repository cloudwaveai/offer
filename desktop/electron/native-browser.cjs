'use strict';
const { randomBytes } = require('node:crypto');
const PLATFORMS = require('../platforms.json');
const { MediaAttention } = require('./media-guard.cjs');
const { PassiveImages } = require('./passive-images.cjs');
const { capturePreview } = require('./weibo-preview.cjs');
const { captureImage } = require('./weibo-images.cjs');
const { readSearchForm } = require('./douyin-search-form.cjs');

const READ_COMMANDS = Object.freeze({
  'capture-enable': 'Network.enable', 'response-body': 'Network.getResponseBody',
  'dom-enable': 'DOM.enable', 'dom-root': 'DOM.getDocument', 'dom-search': 'DOM.performSearch',
  'dom-results': 'DOM.getSearchResults', 'dom-discard': 'DOM.discardSearchResults',
  'dom-html': 'DOM.getOuterHTML', 'dom-box': 'DOM.getBoxModel', 'viewport': 'Page.getLayoutMetrics',
});

function allowedURL(role, value) {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password && (!url.port || url.port === '443') &&
      (PLATFORMS[role]?.hosts || []).some(host => url.hostname === host || url.hostname.endsWith('.' + host));
  } catch { return false; }
}

function captures(role, value) {
  if (!allowedURL(role, value)) return false;
  const path = new URL(value).pathname;
  if (role === 'recruit') return path.includes('/boss/search/geeks.json') || path.includes('/boss/search/geek/info');
  if (role === 'company') return path.includes('seo/job/detail.json') || path.includes('brand/job/querylist.json');
  if (role === 'douyin') return path.includes('/search/') && path.includes('/aweme/');
  if (role === 'weibo') return path.endsWith('/api/container/getIndex');
  if (role === 'toutiao') return path.includes('search') && (path.includes('stream') || path.includes('api'));
  return false;
}

// Fixed DOM operations in an isolated world. BOSS never executes this script.
function nativeDOM(op, args, epoch) {
  let state = globalThis.__offerOwnedDOM;
  if (op === 'reset') { delete globalThis.__offerOwnedDOM; return {}; }
  if (!state || state.epoch !== epoch) {
    state = { epoch, nodes: new Map(), ids: new WeakMap(), searches: new Map(), next: 1, search: 0 };
    globalThis.__offerOwnedDOM = state;
  }
  const register = node => {
    if (state.ids.has(node)) return state.ids.get(node);
    if (state.nodes.size >= 5000) throw new Error('DOM reference limit reached');
    const id = epoch * 100000 + state.next++;
    state.nodes.set(id, node); state.ids.set(node, id); return id;
  };
  const find = id => {
    const node = state.nodes.get(id);
    if (!node || node.isConnected === false) throw new Error('DOM reference is no longer current');
    return node;
  };
  if (op === 'dom-enable' || op === 'page-enable') return {};
  if (op === 'dom-root') return { root: { nodeId: register(document) } };
  if (op === 'dom-search') {
    const nodes = [...document.querySelectorAll(args.query)];
    if (nodes.length > 1000 || state.searches.size >= 32) throw new Error('DOM search limit reached');
    const searchId = `${epoch}:${++state.search}`;
    state.searches.set(searchId, nodes.map(register));
    return { searchId, resultCount: nodes.length };
  }
  if (op === 'dom-results') {
    const nodes = state.searches.get(args.searchId);
    if (!nodes) throw new Error('DOM search is no longer current');
    return { nodeIds: nodes.slice(args.fromIndex, args.toIndex) };
  }
  if (op === 'dom-discard') { state.searches.delete(args.searchId); return {}; }
  if (op === 'dom-html') {
    const node = find(args.nodeId);
    return { outerHTML: node === document ? document.documentElement.outerHTML : node.outerHTML };
  }
  if (op === 'dom-box') {
    const node = find(args.nodeId), r = node.getBoundingClientRect();
    for (let current=node; current; current=current.parentElement) {
      const style=typeof getComputedStyle==='function' ? getComputedStyle(current) : current.style;
      if (current.hidden || style?.display==='none' || style?.visibility==='hidden' || style?.opacity==='0') return {model:{content:[]}};
    }
    if (typeof document.elementFromPoint==='function') {
      const x=(r.left+r.right)/2,y=(r.top+r.bottom)/2,hit=document.elementFromPoint(x,y);
      if (!(x>0 && y>0 && x<innerWidth && y<innerHeight) || !hit || !(node===hit || node.contains(hit))) return {model:{content:[]}};
    }
    return { model: { content: r.width && r.height ? [r.left, r.top, r.right, r.top, r.right, r.bottom, r.left, r.bottom] : [] } };
  }
  if (op === 'viewport' || op === 'scroll') {
    const x=op==='scroll'?args.x:innerWidth*.55,y=op==='scroll'?args.y:Math.min(600,innerHeight-100);
    if(op==='scroll' && !(x>=0 && y>=0 && x<innerWidth && y<innerHeight))throw new Error('Scroll point is outside the viewport');
    const root=document.scrollingElement || document.documentElement;
    let target=root;
    for (let node=typeof document.elementFromPoint==='function' ? document.elementFromPoint(x,y) : null; node; node=node.parentElement) {
      const overflow=typeof getComputedStyle==='function' ? getComputedStyle(node).overflowY : '';
      if (node.scrollHeight>node.clientHeight+4 && (node===root || /auto|scroll|overlay/.test(overflow))) {
        target=node;break;
      }
    }
    const top=Number(target.scrollTop)||0,height=Number(target.clientHeight)||innerHeight;
    const total=Math.max(Number(target.scrollHeight)||height,height);
    if(op==='scroll') {
      // One bounded operation on the actual scrolling element. Chromium wheel
      // acknowledgements can stall for unfocused native views on Windows.
      // This does not focus the window, synthesize a mouse path or retry input.
      target.scrollBy({top:args.deltaY||0,left:args.deltaX||0,behavior:'instant'});
      return {scrollState:{containerId:register(target),before:top,top:Number(target.scrollTop)||0,height,total}};
    }
    return { cssVisualViewport: { clientWidth: innerWidth, clientHeight: innerHeight },
      scrollState: { containerId:register(target),top,height,total,canScroll:total>height+4,atEnd:top+height>=total-6 } };
  }
  throw new Error('Unknown native DOM operation');
}

class NativeBrowser {
  constructor(contents, role, { now = Date.now, isWindowFocused = () => true, getViewState, guard, assetDirectory, onLeaseChange=()=>{} } = {}) {
    if (!PLATFORMS[role] || role === 'baidu') throw new Error('Unsupported native browser role');
    this.contents = contents; this.role = role; this.now = now;
    this.isWindowFocused = isWindowFocused;
    this.getViewState = getViewState;
    this.onLeaseChange=onLeaseChange;
    this.guard = guard; this.lastInspection = 0;
    this.lease = null; this.events = []; this.requests = new Set(); this.eventBytes = 0;
    this.epoch = 1; this.failure = ''; this.waiter = null; this.closed = false;
    this.inflight = new Set();
    this.images = role === 'weibo' && assetDirectory ? new PassiveImages(assetDirectory,
      id => this.contents.debugger.sendCommand('Network.getResponseBody', { requestId: id })) : null;
    this.onMessage = (_event, method, params, sessionId) => {
      if (method === 'Network.responseReceived') this.guard?.observe(params.response?.url,params.response?.status,params.type);
      if (sessionId) return;
      if (!this.lease || this.lease.mode === 'search-only') return;
      this.images?.observe(method, params);
      if (method === 'Network.requestWillBeSent' && this.role === 'company' && params.type === 'Document' && allowedURL(this.role, params.request?.url)) {
        this.track(params.requestId); this.push({ type: 'document', id: params.requestId, url: params.request.url });
      } else if (method === 'Network.responseReceived') {
        const response = params.response || {};
        if (this.requests.has(params.requestId) && !allowedURL(this.role, response.url)) {
          this.requests.delete(params.requestId); this.fail('响应已离开所属平台，已停止'); return;
        }
        if (allowedURL(this.role, response.url) && (captures(this.role, response.url) || this.requests.has(params.requestId))) {
          this.track(params.requestId);
          this.push({ type: 'response', id: params.requestId, url: response.url, status: response.status, mime: response.mimeType });
          if ([401, 403, 429].includes(response.status)) this.fail('平台要求登录、验证或限制访问');
        }
      } else if (method === 'Network.loadingFinished' && this.requests.has(params.requestId)) {
        this.push({ type: 'finished', id: params.requestId });
      } else if (method === 'Network.loadingFailed' && this.requests.delete(params.requestId)) {
        this.push({ type: 'failed', id: params.requestId });
      }
    };
    this.onNavigation = (_event, url, isMainFrame) => {
      if (isMainFrame === false) return;
      this.epoch++;
      if (this.lease) this.push({ type: 'navigation', url });
    };
    this.onGone = () => this.fail('平台页面进程退出');
    this.onDetach = () => { if (this.lease) this.fail('宿主内部采集会话中断'); };
    contents.debugger.on('message', this.onMessage);
    contents.debugger.on('detach', this.onDetach);
    contents.on('did-navigate', this.onNavigation);
    contents.on('did-navigate-in-page', this.onNavigation);
    contents.on('render-process-gone', this.onGone);
  }

  info() {
    if (this.closed || this.contents.isDestroyed()) throw new Error('平台页面未就绪');
    return { id: `native:${this.role}`, type: 'page', url: this.contents.getURL(), title: this.contents.getTitle(),
      ...(this.getViewState ? { view: this.getViewState() } : {}) };
  }

  open(mode = 'collect') {
    this.info();
    if (this.inflight.size) throw new Error('上一项原生操作尚未完成，不能重放');
    if (this.lease && this.now() - this.lease.touched < 90000) throw new Error('平台页面已有采集任务');
    this.releaseAll();
    this.epoch++;
    this.lease = { token: randomBytes(24).toString('hex'), touched: this.now(), mode };
    this.onLeaseChange(true, mode);
    this.failure = ''; this.events = []; this.eventBytes = 0; this.requests.clear();
    this.contents.setBackgroundThrottling(false);
    return { lease: this.lease.token, target: this.info() };
  }

  requireLease(token) {
    this.info();
    if (!this.lease || this.lease.token !== token) throw new Error('平台采集会话已结束');
    if (this.now() - this.lease.touched >= 90000) { this.releaseAll(); throw new Error('平台采集会话已过期'); }
    this.lease.touched = this.now();
    return this.lease;
  }

  track(id) {
    if (this.requests.size >= 256 && !this.requests.has(id)) { this.fail('响应读取队列超出上限'); return; }
    this.requests.add(id);
  }

  fail(message) {
    if (!this.failure) {
      this.failure = message;
      this.events = [{ type: 'gone', message }]; this.eventBytes = 100;
      this.flush();
    }
  }

  push(event) {
    if (this.failure) return;
    const size = Buffer.byteLength(JSON.stringify(event));
    if (this.events.length >= 512 || this.eventBytes + size > 4*1024*1024) { this.fail('采集事件队列积压，已停止'); return; }
    this.events.push(event); this.eventBytes += size; this.flush();
  }

  drain() { const events = this.events; this.events = []; this.eventBytes = 0; return { events }; }
  flush() { if (this.waiter && this.events.length) { const finish = this.waiter; this.waiter = null; finish(this.drain()); } }

  async poll({ lease }) {
    this.requireLease(lease);
    if (this.guard?.status().blocked) throw new MediaAttention(this.guard.status().code);
    if (this.guard && allowedURL(this.role,this.contents.getURL()) && this.now()-this.lastInspection>=5000) {
      this.lastInspection=this.now();
      await this.guard.check();
    }
    if (this.events.length) return this.drain();
    if (this.failure) return { events: [{ type: 'gone', message: this.failure }] };
    if (this.waiter) throw new Error('重复订阅平台事件');
    let timer;
    try {
      return await new Promise(resolve => {
        this.waiter = resolve;
        timer = setTimeout(() => { this.waiter = null; resolve({ events: [] }); }, 500);
      });
    } finally { clearTimeout(timer); }
  }

  async command({ lease, op, args = {} }) {
    const owner = this.requireLease(lease);
    if (op === 'toutiao-search-status' && this.role === 'toutiao' && owner.mode === 'search-only') {
      await this.guard?.check({allowLoading:true,allowUnloaded:true});
      return {url: this.contents.getURL(), loading: this.contents.isLoadingMainFrame()};
    }
    if (owner.mode === 'search-only' && !['douyin-search-form', 'text', 'mouse', 'navigate'].includes(op))
      throw new Error('只搜索模式不支持读取采集数据');
    if (this.failure) throw new Error(this.failure);
    if (this.inflight.size >= 8) { this.fail('原生操作队列超出上限'); throw new Error(this.failure); }
    if (op === 'douyin-search-form' && this.role === 'douyin' && allowedURL(this.role, this.contents.getURL())) {
      await this.guard?.check({allowLoading:true});
      return this.bounded(this.contents.executeJavaScriptInIsolatedWorld(1088, [{
        code: '(' + readSearchForm.toString() + ')()',
      }]), 3000, owner);
    }
    if (!READ_COMMANDS[op] && !['navigate', 'page-enable', 'mouse', 'key', 'text', 'media-assets'].includes(op)) throw new Error('未知宿主操作');
    if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('操作参数无效');
    if (op === 'media-assets') {
      if (!this.images || !allowedURL(this.role, this.contents.getURL())) throw new Error('图片会话不可用');
      const epoch=this.epoch,url=this.contents.getURL();
      const current=()=>this.lease===owner && this.epoch===epoch && this.contents.getURL()===url && !this.failure;
      const result = await this.images.take(args.urls || []);
      if(args.image_post_id || args.video_post_id) {
        result.preview=await captureImage(this.contents,args.image_post_id || args.video_post_id,args.urls || [],this.guard,this.images,current);
      }
      if (args.video_post_id) {
        if(result.preview?.status!=='saved')result.preview = await capturePreview(this.contents, args.video_post_id, args.urls || [], this.guard, this.images,current) || result.preview;
      }
      if (this.lease !== owner) throw new Error('图片会话已结束');
      return result;
    }
    if (op==='capture-enable' && this.contents.getURL()==='') {
      // Create the lazy page's renderer locally before attaching capture. This
      // avoids a website-home request and does not change the persistent session.
      await this.bounded(this.contents.loadURL('about:blank'),12000,owner);
    }
    if (op === 'navigate') {
      if (this.role === 'recruit' || !allowedURL(this.role, args.url)) throw new Error('禁止平台外导航');
      await this.guard?.check({navigate:true});
      const actionId=this.guard?.audit('navigate','started');
      this.bounded(this.contents.loadURL(args.url),12000,owner).then(()=>{
        try { this.guard?.audit('navigate','loaded','',actionId); } catch { this.fail('审计写入失败，已停止'); }
      },error=>{
        if (this.lease===owner && error.code!=='ERR_ABORTED') this.fail('页面加载失败');
        try { this.guard?.audit('navigate','uncertain','navigation_failed',actionId); } catch { this.fail('审计写入失败，已停止'); }
      });
      return {};
    }
    if (!allowedURL(this.role, this.contents.getURL()) && !['capture-enable', 'dom-enable', 'page-enable'].includes(op)) throw new Error('页面已离开所属平台');
    if (op === 'mouse' || op === 'key' || op === 'text') {
      if (/\/login|\/verify|\/captcha|\/web\/user/.test(new URL(this.contents.getURL()).pathname)) throw new Error('登录或验证页面禁止自动输入');
      await this.guard?.check({input:true,x:args.x,y:args.y});
      const operation=op==='mouse' ? ({mouseMoved:'pointer_move',mousePressed:'pointer_down',mouseReleased:'pointer_up',mouseWheel:'scroll'}[args.type] || 'invalid_input') : op;
      const actionId=this.guard?.audit(operation,'started');
      try {
        const result=await this.bounded(Promise.resolve(this.input(op,args)),PLATFORMS[this.role].kind==='content'?8000:3000,owner);
        this.guard?.audit(operation,'acknowledged','',actionId);
        return result;
      } catch (error) {
        this.guard?.audit(operation,'uncertain','input_not_confirmed',actionId);throw error;
      }
    }
    if (op === 'page-enable') return {};
    if (op === 'response-body' && !this.requests.has(args.requestId)) throw new Error('只能读取本任务已观察到的响应');
    if (op !== 'capture-enable' && op !== 'response-body' && PLATFORMS[this.role].kind !== 'boss') {
      return this.checkedResult(await this.bounded(this.contents.executeJavaScriptInIsolatedWorld(1088, [{
        code: `(${nativeDOM.toString()})(${JSON.stringify(op)},${JSON.stringify(args)},${this.epoch})`,
      }]), 8000, owner));
    }
    // Electron webRequest cannot supply response bodies. Keep only the host-owned
    // Network/DOM domains for BOSS, with no Runtime, external debugger port or replay.
    if (!this.contents.debugger.isAttached()) this.contents.debugger.attach('1.3');
    const method = READ_COMMANDS[op];
    const params = op === 'capture-enable' ? { maxTotalBufferSize: 32*1024*1024, maxResourceBufferSize: 16*1024*1024 } : args;
    try {
      const result = await this.bounded(this.contents.debugger.sendCommand(method, params), 12000, owner);
      return this.checkedResult(result);
    } finally { if (op === 'response-body') this.requests.delete(args.requestId); }
  }

  checkedResult(result) {
    if (Buffer.byteLength(JSON.stringify(result)) > 20*1024*1024) {
      this.fail('页面读取结果超出上限'); throw new Error(this.failure);
    }
    return result;
  }

  ownedInput(method, params) {
    if (!this.contents.debugger.isAttached()) this.contents.debugger.attach('1.3');
    return this.contents.debugger.sendCommand(method, params);
  }

  input(op, args) {
    // sendInputEvent needs window focus. Content and company jobs use fixed
    // input commands on their owned page when backgrounded, without focus changes.
    const backgroundInput=(PLATFORMS[this.role].kind==='content' || this.role==='company') &&
      (!this.isWindowFocused() || this.contents.isFocused?.()===false);
    if (op === 'text') {
      if (typeof args.text !== 'string' || args.text.length > 256) throw new Error('输入文本无效');
      if (backgroundInput) return this.ownedInput('Input.insertText',{text:args.text});
      return Promise.resolve(this.contents.insertText(args.text)).then(() => ({}));
    }
    if (op === 'key') {
      if (!['keyDown', 'keyUp'].includes(args.type)) throw new Error('键盘事件无效');
      const keyCode = { Escape: 'Escape', Enter: 'Return', Return: 'Return', Tab: 'Tab', Backspace: 'Backspace' }[args.key || args.code];
      if (!keyCode) throw new Error('不支持的按键');
      if (backgroundInput) {
        const key=keyCode==='Return' ? 'Enter' : keyCode;
        return this.ownedInput('Input.dispatchKeyEvent',{type:args.type,key,code:key,
          windowsVirtualKeyCode:{Escape:27,Enter:13,Tab:9,Backspace:8}[key]});
      }
      this.contents.sendInputEvent({ type: args.type, keyCode }); return {};
    }
    const type = { mouseMoved: 'mouseMove', mousePressed: 'mouseDown', mouseReleased: 'mouseUp', mouseWheel: 'mouseWheel' }[args.type];
    if (!type || ![args.x, args.y].every(value => Number.isFinite(value) && value >= 0 && value <= 16384)) throw new Error('鼠标坐标无效');
    const event = { type, x: Math.round(args.x), y: Math.round(args.y) };
    if (type === 'mouseWheel') {
      if (![args.deltaX || 0, args.deltaY || 0].every(value => Number.isFinite(value) && Math.abs(value) <= 5000)) throw new Error('滚动距离无效');
      if (PLATFORMS[this.role].kind==='content') {
        return this.contents.executeJavaScriptInIsolatedWorld(1088,[{
          code:`(${nativeDOM.toString()})('scroll',${JSON.stringify({x:event.x,y:event.y,deltaX:args.deltaX||0,deltaY:args.deltaY||0})},${this.epoch})`,
        }]);
      }
      // CDP uses positive deltas to scroll down/right; Chromium native wheel
      // events use the opposite sign. Preserve the collector's existing contract.
      Object.assign(event, { deltaX: -(args.deltaX || 0), deltaY: -(args.deltaY || 0) });
    } else if (type !== 'mouseMove') {
      if (!Number.isInteger(args.clickCount || 1) || (args.clickCount || 1) < 1 || (args.clickCount || 1) > 3) throw new Error('点击次数无效');
      Object.assign(event, { button: 'left', clickCount: args.clickCount || 1 });
    }
    if (backgroundInput) {
      const params={type:args.type,x:event.x,y:event.y};
      if (type==='mouseWheel') Object.assign(params,{deltaX:args.deltaX||0,deltaY:args.deltaY||0});
      else if (type!=='mouseMove') Object.assign(params,{button:'left',clickCount:args.clickCount||1});
      return this.ownedInput('Input.dispatchMouseEvent',params);
    }
    this.contents.sendInputEvent(event); return {};
  }

  async bounded(promise, ms, owner) {
    const entry = { owner }; this.inflight.add(entry);
    let timer;
    // A timeout does not release the underlying native operation slot.
    const work = Promise.resolve(promise).finally(() => this.inflight.delete(entry));
    try {
      const result = await Promise.race([work, new Promise((_resolve, reject) => {
        timer = setTimeout(() => { this.fail('宿主操作超时，已停止且不会自动重试'); reject(new Error(this.failure)); }, ms);
      })]);
      if (this.lease !== owner) throw new Error('采集会话已变化');
      return result;
    } finally { clearTimeout(timer); }
  }

  async release({ lease }) {
    const owner=this.requireLease(lease);
    if (PLATFORMS[this.role].kind !== 'boss' && allowedURL(this.role,this.contents.getURL()) && !this.inflight.size) {
      try { await this.bounded(this.contents.executeJavaScriptInIsolatedWorld(1088,[{
        code:`(${nativeDOM.toString()})('reset',{},${this.epoch})`,
      }]),2000,owner); } catch { /* Release never retries a timed-out native operation. */ }
    }
    this.releaseAll(); return { released: true };
  }
  releaseAll() {
    const owned=!!this.lease;
    this.images?.reset();
    this.lease = null;
    if(owned)this.onLeaseChange(false);
    if (this.waiter) { const finish = this.waiter; this.waiter = null; finish({ events: [{ type: 'gone', message: '采集会话已释放' }] }); }
    this.events = []; this.eventBytes = 0; this.requests.clear();
    if (!this.contents.isDestroyed()) {
      if (this.contents.debugger.isAttached()) this.contents.debugger.detach();
      this.contents.setBackgroundThrottling(true);
    }
  }

  close() {
    this.releaseAll(); this.closed = true;
    this.contents.debugger.removeListener('message', this.onMessage);
    this.contents.debugger.removeListener('detach', this.onDetach);
    this.contents.removeListener('did-navigate', this.onNavigation);
    this.contents.removeListener('did-navigate-in-page', this.onNavigation);
    this.contents.removeListener('render-process-gone', this.onGone);
  }
}

module.exports = { NativeBrowser, allowedURL, captures, nativeDOM };
