'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { inspectChallenge, challengeURL } = require('./media-guard.cjs');
const { readWeiboLoginState } = require('./weibo-login.cjs');
const CONFIG = {
  boss: { label: 'BOSS直聘', hosts: ['zhipin.com'], cookies: ['wt2'] },
  douyin: { label: '抖音', hosts: ['douyin.com'], cookies: ['sessionid', 'sessionid_ss', 'sid_guard'] },
  weibo: { label: '微博', hosts: ['weibo.cn', 'weibo.com'], cookies: ['SUB'] },
  toutiao: { label: '今日头条', hosts: ['toutiao.com'], cookies: ['sessionid', 'sessionid_ss', 'sid_tt'] },
  baidu: { label: '百度搜索', hosts: ['baidu.com'], cookies: ['BDUSS', 'BDUSS_BFESS'] },
};
const canonical = role => ['company', 'recruit'].includes(role) ? 'boss' : role;
const owned = (key, domain) => CONFIG[key].hosts.some(host => domain === host || domain.endsWith('.' + host));
const empty = () => ({ state: 'unknown', checked_at: '', last_confirmed_at: '', expires_at: '' });

// Fixed, read-only profile controls. No identity text, cookies or tokens leave the page.
function inspectLogin(platform) {
  const visible = node => {
    if (!node) return false;
    const box = node.getBoundingClientRect();
    if (box.width <= 0 || box.height <= 0) return false;
    for (let current = node; current; current = current.parentElement) {
      const style = getComputedStyle(current);
      if (current.hidden || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    }
    return true;
  };
  if (platform === 'douyin' && [...document.querySelectorAll('.douyin_login_new_class,[role="dialog"]')]
    .some(node => visible(node) && (node.innerText || node.textContent || '').includes('登录后即可搜索'))) {
    return { state: 'logged_out' };
  }
  const controls = document.querySelectorAll('header a,header button,nav a,nav button,.login-btn,.btn-sign,[data-e2e="top-login-button"],.sign-form button,#s-top-right a,.m-top-nav a');
  if ([...controls].some(node => visible(node) && /^(登录|登录\/注册|注册\/登录|立即登录|登录BOSS直聘)$/.test((node.innerText || node.textContent || '').trim()))) return { state: 'logged_out' };
  const selectors = {
    boss: '.nav-figure img,.nav-figure .label-text,.user-nav .avatar',
    douyin: '[data-e2e="navigation-user-avatar"],header [data-e2e="user-avatar"]',
    weibo: '.m-top-nav .m-avatar,.gn_person,a.gn_name',
    toutiao: '.user-tools .avatar,.user-panel .avatar,header .user-info img',
    baidu: '#s_username_top,.s-top-username',
  };
  return { state: [...document.querySelectorAll(selectors[platform] || 'header [data-user-profile]')].some(visible) ? 'logged_in' : 'unknown' };
}

// SPA account controls can render after did-finish-load. Observe only the
// existing document for a bounded time; never navigate or request an endpoint.
function observeLogin(read, wait = 800) {
  const first = read();
  if (['logged_in', 'verification'].includes(first.state) || typeof MutationObserver === 'undefined' || !document.documentElement)
    return Promise.resolve(first);
  return new Promise((resolve, reject) => {
    let observer, timer;
    const finish = (result, error) => {
      observer?.disconnect(); clearTimeout(timer);
      if (error) reject(error); else resolve(result);
    };
    const inspect = final => {
      try {
        const result = read();
        if (final || ['logged_in', 'verification'].includes(result.state)) finish(result);
      } catch (error) { finish(null, error); }
    };
    observer = new MutationObserver(() => inspect(false));
    observer.observe(document.documentElement, { childList: true, subtree: true, attributes: true,
      attributeFilter: ['class', 'style', 'hidden', 'href'] });
    timer = setTimeout(() => inspect(true), wait);
  });
}

class PlatformSessions {
  constructor(directory, { now = Date.now, bossRole = () => 'company', timeout = 1500 } = {}) {
    this.file = path.join(directory, 'platform-login-state.json');
    this.now = now; this.bossRole = bossRole; this.timeout = timeout;
    this.records = Object.fromEntries(Object.keys(CONFIG).map(key => [key, empty()]));
    this.pages = new Map(); this.pending = new Map(); this.timers = new Map(); this.listeners = [];
    this.versions = new Map();
    this.cookieBindings = new Set(); this.closed = false; this.dirty = false;
    try {
      if (fs.existsSync(this.file)) {
        const saved = JSON.parse(fs.readFileSync(this.file, 'utf8'));
        for (const key of Object.keys(CONFIG)) {
          const value = saved.platforms?.[key];
          if (value && typeof value.last_confirmed_at === 'string' && Number.isFinite(Date.parse(value.last_confirmed_at)))
            this.records[key].last_confirmed_at = value.last_confirmed_at;
          if (value && ['logged_out', 'verification'].includes(value.state)) {
            this.records[key].state = value.state;
            if (Number.isFinite(Date.parse(value.checked_at))) this.records[key].checked_at = value.checked_at;
          }
        }
      }
    } catch { this.storageError = true; }
  }
  page(key) { return this.pages.get(key === 'boss' ? this.bossRole() : key); }
  bind(role, contents) {
    const key = canonical(role);
    if (!CONFIG[key] || this.closed) return;
    this.pages.set(role, contents);
    const changed = () => {
      this.versions.set(key, (this.versions.get(key) || 0) + 1);
      this.schedule(key);
    };
    const navigating = (_event, _url, _inPlace, mainFrame) => { if (mainFrame !== false) changed(); };
    contents.on('did-start-navigation', navigating); this.listeners.push([contents, 'did-start-navigation', navigating]);
    for (const event of ['did-finish-load', 'did-navigate-in-page']) {
      contents.on(event, changed); this.listeners.push([contents, event, changed]);
    }
    const cookies = contents.session?.cookies;
    if (cookies?.on && !this.cookieBindings.has(key)) {
      const cookieChanged = (_event, cookie) => {
        if (CONFIG[key].cookies.includes(cookie.name) && owned(key, (cookie.domain || '').replace(/^\./, ''))) changed();
      };
      cookies.on('changed', cookieChanged); this.listeners.push([cookies, 'changed', cookieChanged]);
      this.cookieBindings.add(key);
    }
  }
  schedule(key) {
    clearTimeout(this.timers.get(key));
    if (!this.closed) this.timers.set(key, setTimeout(() => { this.timers.delete(key); void this.check(key); }, 500));
  }
  async bounded(promise) {
    let timer;
    try { return await Promise.race([promise, new Promise((_, reject) => { timer = setTimeout(() => reject(Error('read timeout')), this.timeout); })]); }
    finally { clearTimeout(timer); }
  }
  check(key) {
    if (!CONFIG[key]) return Promise.reject(Error('Unknown platform'));
    if (this.closed) return Promise.resolve({ ...this.records[key] });
    if (!this.pending.has(key)) this.pending.set(key, this.readCurrent(key).catch(() => {
      console.warn('Local platform login state could not be inspected');
      if (!this.closed) this.records[key] = { ...this.records[key], state: 'unknown' };
      return { ...this.records[key] };
    }).finally(() => this.pending.delete(key)));
    return this.pending.get(key);
  }
  async readCurrent(key) {
    for (let attempt = 0; attempt < 2; attempt++) {
      const version = this.versions.get(key) || 0;
      try {
        const result = await this.inspect(key, version);
        if (this.closed || version === (this.versions.get(key) || 0)) {
          clearTimeout(this.timers.get(key)); this.timers.delete(key);
          return result;
        }
      } catch (error) { if (version === (this.versions.get(key) || 0)) throw error; }
    }
    this.schedule(key);
    return { ...this.records[key] };
  }
  async inspect(key, version) {
    const contents = this.page(key);
    if (this.closed || !contents || contents.isDestroyed()) return { ...this.records[key] };
    const address = contents.getURL();
    if (!address && !contents.session?.cookies) return { ...this.records[key] };
    let cookies = [], result = ['logged_out', 'verification'].includes(this.records[key].state) ? this.records[key].state : 'unknown', expires = '';
    try { if (owned(key, new URL(address).hostname) && challengeURL(address)) result = 'verification'; } catch {}
    try {
      const jar = contents.session?.cookies;
      if (jar?.get) cookies = (await this.bounded(jar.get({}))).filter(cookie =>
        CONFIG[key].cookies.includes(cookie.name) && owned(key, cookie.domain.replace(/^\./, '')) &&
        (!cookie.expirationDate || cookie.expirationDate < 0 || cookie.expirationDate * 1000 > this.now()));
      const deadlines = cookies.map(cookie => cookie.expirationDate).filter(value => value > 0);
      if (deadlines.length) expires = new Date(Math.min(...deadlines) * 1000).toISOString();
      if (cookies.length && result === 'unknown') result = 'saved';
      else if (!cookies.length && this.records[key].state === 'logged_in') result = 'logged_out';
      let url;
      try { url = new URL(address); } catch {}
      if (url?.protocol === 'https:' && owned(key, url.hostname)) {
        if (challengeURL(address)) result = 'verification';
        else if (/(?:^|\/)(?:login|signin)(?:\/|$)/i.test(url.pathname)) result = 'logged_out';
        else if (!contents.isLoadingMainFrame?.()) {
          const code = `(${observeLogin.toString()})(() => { const check = (${inspectChallenge.toString()})(); if (check.blocked) return {state:'verification'}; if (!check.ready) return {state:'unknown'}; return (${inspectLogin.toString()})(${JSON.stringify(key)}); })`;
          let observed = await this.bounded(contents.executeJavaScriptInIsolatedWorld(1001, [{ code }]));
          if (key === 'weibo' && url.hostname === 'm.weibo.cn' && observed?.state !== 'verification' &&
              typeof contents.executeJavaScript === 'function') {
            let identity;
            try { identity = await this.bounded(contents.executeJavaScript(`(${readWeiboLoginState.toString()})()`, false)); }
            catch { identity = { state: 'unknown', reason: 'account_config_read_failed' }; }
            try {
              fs.mkdirSync(path.join(path.dirname(this.file), 'logs'), { recursive: true });
              fs.writeFileSync(path.join(path.dirname(this.file), 'logs', 'weibo-login-check.json'), JSON.stringify({
                at: new Date(this.now()).toISOString(), dom_state: observed?.state || 'unknown',
                cookie_present: cookies.length > 0, ...identity,
              }));
            } catch { console.warn('Weibo login diagnostic could not be saved'); }
            if (['logged_in', 'logged_out'].includes(identity?.state)) observed = identity;
          }
          if (['logged_out', 'verification'].includes(observed?.state)) result = observed.state;
          else if (observed?.state === 'logged_in' && cookies.length) result = 'logged_in';
        }
      }
    } catch { /* Cookie-only evidence remains saved, never confirmed as logged in. */ }
    if (this.closed || version !== (this.versions.get(key) || 0) || contents.isDestroyed() ||
        contents.getURL() !== address || this.page(key) !== contents) return { ...this.records[key] };
    const timestamp = new Date(this.now()).toISOString();
    this.records[key] = { state: result, checked_at: timestamp, expires_at: expires,
      last_confirmed_at: result === 'logged_in' ? timestamp : this.records[key].last_confirmed_at };
    this.dirty = true;
    clearTimeout(this.saveTimer); this.saveTimer = setTimeout(() => this.persist(), 250);
    return { ...this.records[key] };
  }
  async checkAll() { await Promise.all(Object.keys(CONFIG).map(key => this.check(key))); return this.snapshot(); }
  snapshot() {
    return { items: Object.entries(CONFIG).map(([platform, value]) => ({ platform, label: value.label,
      requires_login: platform !== 'baidu', login: { ...this.records[platform] } })), storage_error: !!this.storageError };
  }
  persist() {
    if (!this.dirty) return;
    const temporary = this.file + '.tmp';
    try {
      fs.mkdirSync(path.dirname(this.file), { recursive: true });
      fs.writeFileSync(temporary, JSON.stringify({ version: 1, platforms: this.records }));
      fs.renameSync(temporary, this.file); this.dirty = false; this.storageError = false;
    } catch { this.storageError = true; console.warn('Platform login record could not be saved'); }
    finally { try { fs.unlinkSync(temporary); } catch (error) { if (error.code !== 'ENOENT') this.storageError = true; } }
  }
  close() {
    this.closed = true; clearTimeout(this.saveTimer);
    for (const timer of this.timers.values()) clearTimeout(timer);
    for (const [target, event, listener] of this.listeners) target.removeListener(event, listener);
    this.listeners = []; this.persist();
  }
}
module.exports = { PlatformSessions, inspectLogin, observeLogin };
