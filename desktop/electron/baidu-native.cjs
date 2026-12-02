'use strict';
const { randomBytes } = require('node:crypto');
const { readRelatedSearches } = require('./baidu-related.cjs');
const { searchThroughPage, nextThroughPage, browseThroughPage } = require('./baidu-input.cjs');
const { BaiduPageInput } = require('./baidu-page-input.cjs');
const { BaiduImages } = require('./baidu-images.cjs');

function searchIdentity(value, keyword) {
  try {
    const url = new URL(value);
    if (url.origin !== 'https://www.baidu.com' || url.username || url.password || url.pathname !== '/s') return null;
    if ((url.searchParams.get('wd') || url.searchParams.get('word')) !== keyword) return null;
    const page = Number(url.searchParams.get('pn') || '0');
    return Number.isSafeInteger(page) && page >= 0 && page <= 1000 ? { url: url.href, page } : null;
  } catch { return null; }
}

// This fixed, read-only function runs in an isolated Chromium world. No caller-supplied code.
function readSearchDocument() {
  const text = node => (node?.innerText || node?.textContent || '').trim();
  const visible = node => !!node && !!node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden';
  const body = text(document.body);
  const risk = ['百度安全验证', '您的访问行为异常', '访问过于频繁', '请完成安全验证', '请验证您是真人', '拖动滑块']
    .some(word => body.includes(word));
  if (risk || /captcha|\/verify|\/security-check/.test(location.pathname)) return { state: 'risk', message: '百度出现验证或访问限制，请在平台页处理' };
  const rows = [];
  const pictures = card => [...card.querySelectorAll('img')].slice(0, 12).flatMap((img, index) => {
    const r = img.getBoundingClientRect();
    if (r.width < 32 || r.height < 24) return [];
    const raw = img.currentSrc || img.getAttribute('src') || '';
    let urls = [];
    try { const u = new URL(raw, location.href); if (/^https?:$/.test(u.protocol) && !u.username && !u.password && u.href.length <= 1024) urls = [u.href]; } catch {}
    const item = {kind:'image',order:index,urls,status:'not_received',capture_mode:'visible_image_region'};
    let shown = document.visibilityState === 'visible';
    for (let n=img;n;n=n.parentElement) { const s=getComputedStyle(n); if(n.hidden || s.display==='none' || s.visibility==='hidden' || s.opacity==='0')shown=false; }
    const x=Math.max(0,Math.ceil(r.left)),y=Math.max(0,Math.ceil(r.top));
    const width=Math.floor(Math.min(innerWidth,r.right))-x,height=Math.floor(Math.min(innerHeight,r.bottom))-y;
    if(shown && img.complete && img.naturalWidth>=32 && img.naturalHeight>=24 && width>=32 && height>=24 && width*height<=4000000)
      {item.region={x,y,width,height};item.viewport={x:typeof scrollX==='number'?scrollX:0,y:typeof scrollY==='number'?scrollY:0,width:innerWidth,height:innerHeight};}
    return [item];
  });
  for (const anchor of document.querySelectorAll('#content_left h3 a[href]')) {
    if (!visible(anchor)) continue;
    const card = anchor.closest('.result,.result-op,.c-container,[tpl]');
    if (!card || !document.querySelector('#content_left')?.contains(card) || !visible(card)) continue;
    const sponsored = card.hasAttribute('data-tuiguang') || card.querySelector('[data-tuiguang],.ec_tuiguang_container,.ec-tuiguang') ||
      [...card.querySelectorAll('.c-color-gray,.c-gap-left-small,[class*="ad-label"]')].some(node => text(node) === '广告' || text(node) === '商业推广');
    if (sponsored) continue;
    let url;
    const candidates = [card.getAttribute('mu'), anchor.getAttribute('data-landurl'), anchor.getAttribute('href')];
    for (let i = 0; i < candidates.length; i++) {
      const value = candidates[i];
      if (!value || i < 2 && !/^https?:\/\/|^\/\//i.test(value)) continue;
      try {
        const candidate = new URL(value, location.href);
        if (['https:', 'http:'].includes(candidate.protocol) && !candidate.username && !candidate.password) { url = candidate; break; }
      } catch { /* Use the visible link if source metadata is invalid. */ }
    }
    if (!url) continue;
    const title = text(anchor).slice(0, 1000);
    if (!title) continue;
    const summary = card.querySelector('.c-abstract,[class*="content-right"],.c-span-last,[class*="summary"],[class*="abstract"]');
    const author = card.querySelector('[class*="source-text"],.c-showurl,[class*="site-name"]');
    const snippet = text(summary || card).slice(0, 16000);
    const aliases = [];
    for (const [index, value] of candidates.entries()) {
      if (!value || index < 2 && !/^https?:\/\/|^\/\//i.test(value)) continue;
      try {
        const alias = new URL(value, location.href);
        if (value && ['https:', 'http:'].includes(alias.protocol) && !alias.username && !alias.password && alias.href.length <= 8192) aliases.push(alias.href);
      } catch { /* Invalid evidence is not retained. */ }
    }
    const media=pictures(card);
    rows.push({ ...(media.length?{media}:{}),title, snippet, author: text(author).slice(0, 256), source_url: url.href,
      url_aliases: [...new Set(aliases)], position: rows.length + 1 });
    if (rows.length >= 100) break;
  }
  const next = [...document.querySelectorAll('#page a[href],a.n[href]')].find(node => visible(node) && /下一页/.test(text(node)));
  let nextURL = '';
  try { if (next) nextURL = new URL(next.getAttribute('href'), location.href).href; } catch { /* Invalid pagination is never followed. */ }
  const marker=text(document.querySelector('#page strong .pc,#page strong'));
  const displayedPage=/^\d+$/.test(marker)?Number(marker):null;
  return { state: 'ready', rows, next_url: nextURL,
    displayed_page:displayedPage,document_loading:typeof document.readyState==='string' && document.readyState!=='complete',
    empty: !rows.length && /没有找到相关|未找到相关|抱歉，没有找到|暂无搜索结果/.test(body) };
}

const READ_SCRIPT = `(()=>{const result=(${readSearchDocument.toString()})();return result.state==='ready'?{...result,related_searches:(${readRelatedSearches.toString()})()}:result;})()`;

class BaiduNative {
  constructor(contents, { now = Date.now, guard, canInput=()=>true,isForeground=()=>true,assetDirectory,onLeaseChange=()=>{} } = {}) {
    this.contents = contents;
    this.onLeaseChange=onLeaseChange;
    this.now = now;
    this.inputOptions = {guard,canInput,beforeSubmit:()=>{this.ready=false;this.generation++;}};
    this.pageInputOptions={guard,isForeground};
    this.lease = null;
    this.ready = false;
    this.generation = 0;
    this.navigationRequest = 0;
    this.failure = '';
    this.reading = false;
    this.images=assetDirectory?new BaiduImages(contents,assetDirectory):null;
    this.onStart = (_event, _url, _inPlace, isMainFrame) => {
      if (isMainFrame) { this.generation++; this.ready = false; this.failure = ''; }
    };
    this.onReady = () => { this.ready = true; };
    this.onInPage = () => { this.generation++; this.ready = true; };
    this.onFailure = (_event, code, message, _url, isMainFrame) => {
      if (isMainFrame && code !== -3) this.failure = message || '百度页面加载失败';
    };
    this.onGone = () => { this.failure = '百度页面进程退出'; this.ready = false; };
    contents.on('did-start-navigation', this.onStart);
    contents.on('dom-ready', this.onReady);
    contents.on('did-navigate-in-page', this.onInPage);
    contents.on('did-fail-load', this.onFailure);
    contents.on('render-process-gone', this.onGone);
  }

  releaseAll() {
    const owned=!!this.lease;
    this.images?.reset();
    this.lease = null;
    if(owned)this.onLeaseChange(false);
    this.inputOptions.input?.release();
    if (!this.contents.isDestroyed()) this.contents.setBackgroundThrottling(true);
  }

  async start({ keyword, task_id }) {
    if (typeof keyword !== 'string' || !keyword.trim() || keyword.length > 100 || !Number.isSafeInteger(task_id) || task_id < 1) throw new Error('百度任务参数无效');
    if (this.contents.isDestroyed()) throw new Error('百度页面未就绪');
    if(this.inputOptions.input?.pending || this.inputOptions.input?.failure)throw new Error('百度上次输入未获确认，请检查后重新启动软件；不会重试');
    if (this.lease && this.now() - this.lease.touched < 90000) throw new Error('百度页面已有采集任务');
    if (!this.inputOptions.canInput()) {
      const error=new Error('百度页尚未就绪或已切换，未发送输入；不会自动抢前台');
      error.code='BAIDU_INPUT_NOT_SENT';error.not_sent=true;throw error;
    }
    this.releaseAll();
    this.inputOptions.input=new BaiduPageInput(this.contents,this.pageInputOptions);
    const token = randomBytes(24).toString('hex');
    this.lease = { token, keyword, task_id, touched: this.now(), page: 0, next: '', readPage: null, actionAt: this.now() };
    this.onLeaseChange(true);
    this.contents.setBackgroundThrottling(false);
    const session=this.lease;
    let timer;
    try {
      const current=new URL(this.contents.getURL() || 'about:blank');
      if(current.origin!=='https://www.baidu.com' || !['/','/s'].includes(current.pathname)) {
        this.ready=false;this.generation++;
        await Promise.race([this.contents.loadURL('https://www.baidu.com/'),
          new Promise((_resolve,reject)=>{timer=setTimeout(()=>reject(new Error('百度首页加载超时，已停止')),10000);})]);
      }
      if(this.lease!==session)throw new Error('百度采集会话已结束');
      await searchThroughPage(this.contents,keyword,{...this.inputOptions,isCurrent:()=>this.lease===session && !session.stopped});
      session.actionAt=this.now();
      return { lease: token };
    } catch(error) { this.halt(session,error.message);this.releaseAll();throw error; }
    finally { clearTimeout(timer); }
  }

  requireLease(token) {
    if (!this.lease || this.lease.token !== token) throw new Error('百度采集会话已结束');
    if (this.now() - this.lease.touched >= 90000) { this.releaseAll(); throw new Error('百度采集会话已过期'); }
    this.lease.touched = this.now();
    if (this.contents.isDestroyed()) throw new Error('百度页面已关闭');
    return this.lease;
  }

  touch({lease}) { this.requireLease(lease); return {alive:true}; }

  async read({ lease }) {
    const session = this.requireLease(lease);
    if (session.stopped) return { state: 'risk', message: session.stopped };
    if (this.failure) return { state: 'failed', message: this.failure };
    if (!this.ready || this.contents.isLoadingMainFrame?.()) return { state: 'loading' };
    const identity = searchIdentity(this.contents.getURL(), session.keyword);
    if (!identity || identity.page !== session.page) return this.halt(session, '百度页面或搜索关键词已变化，已停止');
    if (this.reading) throw new Error('百度页面正在读取');
    this.reading = true;
    const generation = this.generation;
    let timer;
    try {
      const result = await Promise.race([
        this.contents.executeJavaScriptInIsolatedWorld(1087, [{ code: READ_SCRIPT }]),
        new Promise((_resolve, reject) => { timer = setTimeout(() => reject(new Error('百度页面读取超时')), 2000); }),
      ]);
      if(this.contents.isLoadingMainFrame?.())return {state:'loading'};
      if (this.lease !== session || generation !== this.generation || !this.ready || this.contents.getURL() !== identity.url) {
        return this.halt(session, '读取期间百度页面已变化，已停止');
      }
      if (!result || !Array.isArray(result.rows) && result.state !== 'risk') throw new Error('百度页面读取结果无效');
      if (result.state === 'risk') return this.halt(session, result.message || '百度要求验证');
      if(result.document_loading || result.displayed_page!=null && (result.displayed_page-1)*10!==session.page)return {state:'loading'};
      if (result.rows.length > 100) throw new Error('百度结果超出读取上限');
      if(!Array.isArray(result.related_searches) || result.related_searches.length>100)throw new Error('百度相关搜索读取结果无效');
      const next = searchIdentity(result.next_url, session.keyword);
      session.next = next && next.page > session.page ? next.url : '';
      session.readPage = session.page;
      if(this.images)result.rows=await this.images.capture(result.rows,identity.url,()=>this.lease===session && this.generation===generation && this.contents.getURL()===identity.url,8);
      if(this.lease!==session || this.generation!==generation)return this.halt(session,'保存图片期间页面已变化，已停止');
      session.snapshot={ ...result, next_url: session.next, page: session.page, url: identity.url };
      return session.snapshot;
    } catch (error) {
      this.halt(session, error.message || '百度读取失败'); throw error;
    } finally { clearTimeout(timer); this.reading = false; }
  }

  halt(session, message) {
    session.stopped = message; session.next = ''; session.readPage = null;
    return { state: 'risk', message };
  }

  async captureViewport(session, identity, budget=200) {
    if(!this.images || !session.snapshot || this.contents.getURL()!==identity.url || this.contents.isLoadingMainFrame?.())return;
    const generation=this.generation;
    let timer,active=true;
    try {
      const current=()=>active && this.lease===session && this.generation===generation && this.contents.getURL()===identity.url;
      await Promise.race([(async()=>{
        const raw=await this.contents.executeJavaScriptInIsolatedWorld(1087,[{code:READ_SCRIPT}]);
        if(!current() || raw?.state!=='ready' || !Array.isArray(raw.rows))return;
        const rows=await this.images.capture(raw.rows,identity.url,current,1);
        if(current())session.snapshot={...session.snapshot,rows};
      })(),new Promise(resolve=>{timer=setTimeout(resolve,budget);})]);
    } catch { /* Optional local image read never replays input or drops text. */ }
    finally {active=false;clearTimeout(timer);}
  }

  async next({ lease }) {
    const session = this.requireLease(lease);
    if (session.stopped || this.failure) throw new Error('百度任务已停止，请处理平台页后重跑');
    if (!this.ready || session.readPage !== session.page || !session.next) throw new Error('当前百度页面尚未读取或没有下一页');
    const identity = searchIdentity(this.contents.getURL(), session.keyword);
    if (!identity || identity.page !== session.page) throw new Error('百度搜索页面已变化');
    const wait = 120000 - (this.now() - session.actionAt);
    if (wait > 0) return { state: 'cooldown', retry_after: Math.ceil(wait / 1000) };
    const next = searchIdentity(session.next, session.keyword);
    if (!next || next.page <= session.page) throw new Error('百度下一页地址无效');
    session.page = next.page; session.actionAt = this.now(); session.next = ''; session.readPage = null;
    let imageBudget=500;
    try { await nextThroughPage(this.contents,next.url,{...this.inputOptions,isCurrent:()=>this.lease===session && !session.stopped,
      onViewport:async()=>{if(imageBudget<=0)return;const before=Date.now();await this.captureViewport(session,identity,Math.min(200,imageBudget));imageBudget-=Date.now()-before;}}); }
    catch(error) { this.halt(session,error.message);throw error; }
    session.actionAt=this.now();
    return { state: 'loading',...(this.images && session.snapshot?{previous_page:session.snapshot}:{}) };
  }

  async browse({lease}) {
    const session=this.requireLease(lease),generation=this.generation;
    if(session.stopped || this.failure || !this.ready || session.readPage!==session.page || this.browsing)throw Error('百度页面尚未就绪或已停止');
    const identity=searchIdentity(this.contents.getURL(),session.keyword);
    if(!identity || identity.page!==session.page)throw Error('百度搜索页面已变化');
    const wait=120000-(this.now()-session.actionAt);
    if(wait>0)return {state:'cooldown',retry_after:Math.ceil(wait/1000)};
    this.browsing=true;let timer,active=true,imageBudget=1000;
    const current=()=>active && this.lease===session && !session.stopped && this.generation===generation && this.contents.getURL()===identity.url;
    try {
      await Promise.race([browseThroughPage(this.contents,{...this.inputOptions,isCurrent:current,
        onViewport:async()=>{if(imageBudget<=0)return;const before=Date.now();await this.captureViewport(session,identity,Math.min(200,imageBudget));imageBudget-=Date.now()-before;}}),
        new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('百度页内浏览超时，已停止')),12000);})]);
      if(!current())throw Error('百度浏览期间页面已变化');
      session.actionAt=this.now();return session.snapshot;
    } catch(error){this.halt(session,error.message);throw error;}
    finally{active=false;this.browsing=false;clearTimeout(timer);}
  }

  release({ lease }) { this.requireLease(lease); this.releaseAll(); return { released: true }; }

  close() {
    this.releaseAll();
    for (const [event, handler] of [['did-start-navigation', this.onStart], ['dom-ready', this.onReady],
      ['did-navigate-in-page',this.onInPage],['did-fail-load', this.onFailure], ['render-process-gone', this.onGone]]) this.contents.removeListener(event, handler);
  }
}

module.exports = { BaiduNative, searchIdentity, readSearchDocument };
