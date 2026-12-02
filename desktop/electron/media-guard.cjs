'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const PLATFORMS = require('../platforms.json');

function retryAfterAt(value, now=Date.now()) {
  if(Array.isArray(value))value=value[0];
  if(typeof value!=='string'||value.length>100)return 0;
  value=value.trim();
  const deadline=/^\d+$/.test(value)?now/1000+Number(value):Date.parse(value)/1000;
  return Number.isFinite(deadline)&&deadline>now/1000&&deadline<=8640000000000?deadline:0;
}

function owned(role, value) {
  try { const u=new URL(value); return PLATFORMS[role].hosts.some(host=>u.hostname===host || u.hostname.endsWith('.'+host)); }
  catch { return false; }
}

function challengeURL(value) {
  try {
    const url = new URL(value);
    if (!/^https?:$/.test(url.protocol) || /\.(?:js|css|png|jpe?g|gif|svg|woff2?)(?:$|\/)/i.test(url.pathname)) return false;
    return /(?:^|[/.])(?:captcha|challenge|security[-_]check|verify)(?:[/. _-]|$)/i.test(url.pathname) ||
      /^(?:verify|captcha)\./i.test(url.hostname);
  } catch { return false; }
}

// This fixed read-only inspection is executed in the owned page's isolated world.
// It does not solve, click, refresh or modify a verification widget.
function inspectChallenge() {
  const suspect = value => {
    try {
      const u = new URL(value, location.href);
      if (/\.(?:js|css|png|jpe?g|gif|svg|woff2?)(?:$|\/)/i.test(u.pathname)) return false;
      return /(?:^|[/.])(?:captcha|challenge|security[-_]check|verify)(?:[/. _-]|$)/i.test(u.pathname) || /^(?:verify|captcha)\./i.test(u.hostname);
    } catch { return false; }
  };
  const visible = node => {
    const r = node.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return false;
    for (let n = node; n; n = n.parentElement) {
      if (n.hidden) return false;
      const s = typeof getComputedStyle === 'function' ? getComputedStyle(n) : n.style;
      if (s && (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0')) return false;
    }
    return true;
  };
  let code = '';
  if (suspect(location.href) || /^(安全验证|人机验证|验证码中间页|访问验证|安全检测)$/.test(document.title)) code = 'verification_document';
  for (const node of document.querySelectorAll('iframe[src],#captcha_container,#captcha-verify-image,[class*="secsdk-captcha"],[id*="captcha-verify"]')) {
    if (visible(node) && (node.tagName !== 'IFRAME' || suspect(node.getAttribute('src')))) { code = 'verification_widget'; break; }
  }
  const text = (document.body?.innerText || '').slice(0, 200000);
  if (/您的访问行为异常|访问过于频繁|请完成安全验证|拖动滑块|请验证您是真人|请完成验证后继续|拖动下方滑块完成拼图/.test(text)) code = 'verification_text';
  return { blocked: !!code, code, ready: document.readyState !== 'loading', width: innerWidth, height: innerHeight };
}

class MediaAttention extends Error {
  constructor(code = 'verification_required',retryAfter=0) {
    const verification=/verification|access_restricted/.test(code);
    super(verification ? '检测到平台验证或访问限制，自动操作已停止' : '页面状态或安全检查异常，自动操作已停止');
    this.code = code==='rate_limit_cooldown'?'MEDIA_COOLDOWN':verification ? 'MEDIA_VERIFICATION' : 'MEDIA_SAFETY_STOP'; this.attentionCode = code;
    this.retry_after_at=retryAfter;
  }
}

class MediaGuards {
  constructor(directory,{now=Date.now}={}) {
    this.file = path.join(directory, 'media-attention.json');
    this.log = path.join(directory, 'logs', 'media-actions.jsonl');
    this.pages = new Map(); this.listeners = []; this.headerSessions=[];this.fault = false;this.now=now;
    this.state = { version: 1, roles: {} };
    try {
      if (fs.existsSync(this.file)) {
        const saved = JSON.parse(fs.readFileSync(this.file, 'utf8'));
        if (saved.version !== 1 || !saved.roles || typeof saved.roles !== 'object' || Array.isArray(saved.roles) ||
          Object.values(saved.roles).some(value=>!value || typeof value.blocked!=='boolean'||
            (value.retry_after_at!==undefined&&(!Number.isFinite(value.retry_after_at)||value.retry_after_at<0)))) throw Error('invalid state');
        this.state = saved;
      }
    } catch { this.fault = true; }
  }
  audit(role, op, phase, code = '', id = randomUUID(), address = '') {
    try {
      fs.mkdirSync(path.dirname(this.log), { recursive: true });
      if (fs.existsSync(this.log) && fs.statSync(this.log).size > 5*1024*1024) fs.renameSync(this.log, this.log+'.'+Date.now());
      let safeAddress = '';
      try { const u = new URL(address); safeAddress = u.origin + u.pathname; } catch {}
      fs.appendFileSync(this.log, JSON.stringify({ at: new Date().toISOString(), role, op, phase, code, id, address: safeAddress })+'\n');
    } catch { this.fault = true; throw new MediaAttention('audit_storage_failure'); }
    return id;
  }
  persist() {
    const temporary = this.file+'.tmp';
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    fs.writeFileSync(temporary, JSON.stringify(this.state));
    fs.renameSync(temporary, this.file);
  }
  block(role, code, address = '',retryAfter=0) {
    const until=Math.max(this.state.roles[role]?.retry_after_at||0,retryAfter);
    this.state.roles[role] = { blocked: true, code, at: new Date(this.now()).toISOString(),...(until?{retry_after_at:until}:{}) };
    try { this.persist(); this.audit(role, 'attention', 'blocked', code, undefined, address); }
    catch { this.fault = true; }
    return this.state.roles[role];
  }
  status(role) {
    return this.fault ? { blocked: true, code: 'safety_storage_failure' } : this.state.roles[role] || { blocked: false };
  }
  bind(role, contents) {
    this.pages.set(role, contents);
    const navigation = (_event, url, status) => {
      if (challengeURL(url)) this.block(role, 'verification_frame', url);
      else if (owned(role,url) && [401,403,429].includes(status)) this.block(role, 'frame_access_restricted', url);
      else { try { this.audit(role, 'frame_navigation', 'observed', '', undefined, url); } catch { /* fail closed on next action */ } }
    };
    contents.on('did-frame-navigate', navigation);
    this.listeners.push([contents, 'did-frame-navigate', navigation]);
    // Metadata only, including Baidu which never attaches a Network debugger.
    // No headers, cookies or bodies are copied into state or logs.
    if(contents.session?.webRequest?.onHeadersReceived){
      const handler=(details,done)=>{
        try{
          if(details.webContentsId===contents.id&&owned(role,details.url)&&details.statusCode===429&&
            ['mainFrame','subFrame','xhr'].includes(details.resourceType)){
            const header=Object.entries(details.responseHeaders||{}).find(([key])=>key.toLowerCase()==='retry-after')?.[1];
            this.block(role,'response_access_restricted',details.url,retryAfterAt(header,this.now()));
          }
        }catch{this.fault=true;}finally{done({});}
      };
      contents.session.webRequest.onHeadersReceived(handler);
      this.headerSessions.push(contents.session);
    }
    return {
      check: options => this.check(role, options),
      status: () => this.status(role),
      observe: (url, status, type) => {
        if (!['Document','XHR','Fetch'].includes(type)) return;
        if (challengeURL(url)) this.block(role, 'verification_response', url);
        else if (owned(role,url) && [401,403,429].includes(status)) this.block(role, 'response_access_restricted', url);
      },
      audit: (op, phase, code, id) => this.audit(role, op, phase, code, id, contents.getURL()),
    };
  }
  async inspect(role) {
    const contents = this.pages.get(role);
    if (!contents || contents.isDestroyed() || !contents.getURL() || contents.getURL() === 'about:blank') throw new MediaAttention('page_not_ready');
    let timer;
    try {
      const result = await Promise.race([
        contents.executeJavaScriptInIsolatedWorld(1089, [{ code: `(${inspectChallenge.toString()})()` }]),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new MediaAttention('inspection_timeout')), 5000); }),
      ]);
      if (!result || typeof result.blocked !== 'boolean') throw new MediaAttention('inspection_invalid');
      if (result.blocked) this.block(role, result.code, contents.getURL());
      return result;
    } finally { clearTimeout(timer); }
  }
  async check(role, { input = false, x, y, navigate = false, allowUnloaded = false, allowLoading = false } = {}) {
    const state = this.status(role);
    if (state.blocked) throw new MediaAttention(state.code);
    const contents = this.pages.get(role);
    // The read adapter will return "loading" without touching the document.
    // Passive frame/header observations continue and remain checked above.
    if(allowLoading && contents.isLoadingMainFrame?.())return;
    // A lazy page can start its first search. Existing documents are inspected.
    if ((navigate || allowUnloaded) && ['', 'about:blank'].includes(contents.getURL())) return;
    const result = await this.inspect(role);
    if (result.blocked) throw new MediaAttention(result.code);
    if (input && (!result.ready || !(result.width > 0 && result.height > 0) ||
      (x !== undefined && !(x >= 0 && x < result.width && y >= 0 && y < result.height)))) throw new MediaAttention('page_not_interactive');
  }
  async clear(role) {
    if (this.fault) throw new MediaAttention('safety_storage_failure');
    const waiting=this.status(role).retry_after_at||0;
    if(waiting>this.now()/1000)throw new MediaAttention('rate_limit_cooldown',waiting);
    const result = await this.inspect(role);
    if (result.blocked || !result.ready || !(result.width>0 && result.height>0)) throw new MediaAttention(result.code || 'page_not_ready');
    const contents = this.pages.get(role);
    if ([...(contents.mainFrame?.framesInSubtree || [])].some(frame => challengeURL(frame.url))) throw new MediaAttention('verification_frame');
    this.audit(role, 'manual_clear', 'checked');
    this.state.roles[role] = { blocked: false, at: new Date().toISOString() };
    try { this.persist(); } catch { this.fault = true; throw new MediaAttention('safety_storage_failure'); }
    return { state: 'clear' };
  }
  close() { for (const [page, event, handler] of this.listeners) page.removeListener(event, handler); this.listeners=[];
    for(const own of this.headerSessions)own.webRequest.onHeadersReceived(null);this.headerSessions=[]; }
}

module.exports = { MediaGuards, MediaAttention, challengeURL, inspectChallenge,retryAfterAt };
