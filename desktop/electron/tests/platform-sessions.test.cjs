'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const { parseHTML } = require('linkedom');
const vm = require('node:vm');
const { PlatformSessions, inspectLogin } = require('../platform-sessions.cjs');
const sessionModule = require('../platform-sessions.cjs');

function fixture(t, options = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-sessions-'));
  const sessions = new PlatformSessions(directory, options);
  t.after(() => { sessions.close(); fs.rmSync(directory, { recursive: true, force: true }); });
  const changes = new EventEmitter(), contents = new EventEmitter();
  let cookies = [{ name: 'SUB', domain: '.weibo.com', value: 'SECRET-COOKIE', expirationDate: 2000000000 }];
  Object.assign(contents, { session: { cookies: Object.assign(changes, { get: async () => cookies }) },
    isDestroyed: () => false, getURL: () => '', isLoadingMainFrame: () => false,
    loadURL: () => { throw Error('must not visit a platform'); },
    executeJavaScriptInIsolatedWorld: async () => { throw Error('blank pages must not be inspected'); } });
  sessions.bind('weibo', contents);
  return { directory, sessions, contents, changes, cookies: value => { cookies = value; } };
}

test('saved cookies on an unopened page are recorded without claiming login or loading a website', async t => {
  const f = fixture(t, { now: () => 1800000000000 });
  const state = await f.sessions.check('weibo');
  assert.equal(state.state, 'saved');
  assert.equal(state.expires_at, new Date(2000000000000).toISOString());
  f.sessions.close();
  const persisted = fs.readFileSync(path.join(f.directory, 'platform-login-state.json'), 'utf8');
  assert.ok(!persisted.includes('SECRET-COOKIE'));
  assert.ok(!persisted.includes('SUB'));
  const reopened = new PlatformSessions(f.directory);
  t.after(() => reopened.close());
  assert.equal(reopened.snapshot().items.find(item => item.platform === 'weibo').login.state, 'unknown');
});

test('current page evidence confirms login; visible logout and verification override saved cookies', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  let observed = 'logged_in';
  f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: observed });
  assert.equal((await f.sessions.check('weibo')).state, 'logged_in');
  assert.ok(f.sessions.snapshot().items.find(item => item.platform === 'weibo').login.last_confirmed_at);
  observed = 'logged_out';
  assert.equal((await f.sessions.check('weibo')).state, 'logged_out');
  observed = 'verification';
  assert.equal((await f.sessions.check('weibo')).state, 'verification');
});

test('expired credentials and unrelated pages cannot confirm a logged-in account', async t => {
  const f = fixture(t, { now: () => 2100000000000 });
  f.contents.getURL = () => 'https://m.weibo.cn/';
  f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: 'logged_in' });
  assert.equal((await f.sessions.check('weibo')).state, 'unknown');
  f.cookies([{ name: 'SUB', domain: '.evil.test', value: 'SECRET', expirationDate: 3000000000 }]);
  assert.equal((await f.sessions.check('weibo')).state, 'unknown');
  f.contents.getURL = () => 'https://unrelated.test/';
  f.cookies([{ name: 'SUB', domain: '.weibo.com', value: 'SECRET' }]);
  assert.equal((await f.sessions.check('weibo')).state, 'saved');
});

test('a result from a navigated-away page never overwrites the new page status', async t => {
  const f = fixture(t);
  let address = 'https://m.weibo.cn/', finish;
  f.contents.getURL = () => address;
  f.contents.executeJavaScriptInIsolatedWorld = () => new Promise(resolve => { finish = resolve; });
  const checking = f.sessions.check('weibo');
  await new Promise(resolve => setImmediate(resolve));
  address = 'https://m.weibo.cn/login'; finish({ state: 'logged_in' });
  assert.notEqual((await checking).state, 'logged_in');
});

test('read failures are bounded and closing releases cookie and page listeners', async t => {
  const f = fixture(t, { timeout: 10 });
  f.contents.getURL = () => 'https://m.weibo.cn/';
  f.contents.executeJavaScriptInIsolatedWorld = () => new Promise(() => {});
  assert.equal((await f.sessions.check('weibo')).state, 'saved');
  f.sessions.close();
  assert.equal(f.changes.listenerCount('changed'), 0);
  assert.equal(f.contents.listenerCount('did-finish-load'), 0);
});

test('BOSS role selection reads the selected shared account page and exposes one BOSS record', async t => {
  const f = fixture(t, { bossRole: () => 'company' });
  const page = new EventEmitter();
  Object.assign(page, { session: f.contents.session, isDestroyed: () => false,
    getURL: () => 'https://www.zhipin.com/', executeJavaScriptInIsolatedWorld: async () => ({ state: 'logged_out' }) });
  f.sessions.bind('company', page);
  f.sessions.bind('recruit', f.contents);
  assert.equal((await f.sessions.check('boss')).state, 'logged_out');
  assert.equal(f.sessions.snapshot().items.filter(item => item.platform === 'boss').length, 1);
});

test('DOM checks distinguish profile controls, login actions and incidental article text', () => {
  function inspect(html, platform = 'boss') {
    const { document } = parseHTML(html);
    for (const node of document.querySelectorAll('*')) node.getBoundingClientRect = () => ({ width: 30, height: 30 });
    return vm.runInNewContext(`(${inspectLogin.toString()})(${JSON.stringify(platform)})`, {
      document, getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    }).state;
  }
  assert.equal(inspect('<header><div class="nav-figure"><img src="avatar.png"></div></header>'), 'logged_in');
  assert.equal(inspect('<header><a class="btn-sign">登录</a></header>'), 'logged_out');
  assert.equal(inspect('<article>登录功能介绍<button>登录</button></article>'), 'unknown');
  assert.equal(inspect('<div class="douyin_login_new_class">登录后即可搜索更多精彩视频 一键登录</div>', 'douyin'), 'logged_out');
  assert.equal(inspect('<article>登录后即可搜索更多精彩视频</article>', 'douyin'), 'unknown');
});

test('explicit logout and verification survive restart and residual cookies never override them', async t => {
  for (const negative of ['logged_out', 'verification']) {
    const f = fixture(t);
    f.contents.getURL = () => 'https://m.weibo.cn/';
    f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: negative });
    assert.equal((await f.sessions.check('weibo')).state, negative);
    f.sessions.close();
    const reopened = new PlatformSessions(f.directory);
    try {
      assert.equal(reopened.snapshot().items.find(item => item.platform === 'weibo').login.state, negative);
      f.contents.getURL = () => '';
      reopened.bind('weibo', f.contents);
      assert.equal((await reopened.check('weibo')).state, negative);
      f.contents.getURL = () => 'https://m.weibo.cn/';
      f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: 'logged_in' });
      assert.equal((await reopened.check('weibo')).state, 'logged_in');
    } finally { reopened.close(); }
  }
});

test('a known login URL records logout even if the page has not loaded and a cookie remains', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://passport.weibo.cn/signin/login';
  f.contents.isLoadingMainFrame = () => true;
  assert.equal((await f.sessions.check('weibo')).state, 'logged_out');
});

test('a login cookie change on the same URL invalidates a pending old logout result', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  let resolveOld, reads = 0;
  f.contents.executeJavaScriptInIsolatedWorld = () => ++reads === 1
    ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve({ state: 'logged_in' });
  const pending = f.sessions.check('weibo');
  await new Promise(resolve => setImmediate(resolve));
  f.cookies([{ name: 'SUB', domain: '.weibo.cn', value: 'NEW-PRIVATE-COOKIE' }]);
  f.changes.emit('changed', {}, { name: 'SUB', domain: '.weibo.cn' }, 'explicit', false);
  resolveOld({ state: 'logged_out' });
  assert.equal((await pending).state, 'logged_in');
  assert.equal(reads, 2);
  assert.ok(f.sessions.snapshot().items.find(row => row.platform === 'weibo').login.last_confirmed_at);
});

test('same-address document reload discards old verification evidence and reads the new document', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  let resolveOld, reads = 0;
  f.contents.executeJavaScriptInIsolatedWorld = () => ++reads === 1
    ? new Promise(resolve => { resolveOld = resolve; }) : Promise.resolve({ state: 'logged_in' });
  const pending = f.sessions.check('weibo');
  await new Promise(resolve => setImmediate(resolve));
  f.contents.emit('did-finish-load');
  resolveOld({ state: 'verification' });
  assert.equal((await pending).state, 'logged_in');
  assert.equal(reads, 2);
});

test('unrelated cookie changes cannot invalidate the current platform inspection', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  let resolveOld, reads = 0;
  f.contents.executeJavaScriptInIsolatedWorld = () => { reads++; return new Promise(resolve => { resolveOld = resolve; }); };
  const pending = f.sessions.check('weibo');
  await new Promise(resolve => setImmediate(resolve));
  f.changes.emit('changed', {}, { name: 'SUB', domain: '.unrelated.test' }, 'explicit', false);
  resolveOld({ state: 'logged_in' }); await pending;
  assert.equal(f.sessions.timers.size, 0);
  assert.equal(reads, 1);
});

function pageRuntime(t, values) {
  for (const [name, value] of Object.entries(values)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    t.after(() => { if (previous) Object.defineProperty(globalThis, name, previous); else delete globalThis[name]; });
  }
}

test('bounded DOM observation catches late login rendering and disconnects without requesting a website', async t => {
  let callback, disconnected = 0, observed = 'logged_out', reads = 0;
  const timers = new Map(); let timerId = 0;
  const context = {
    document: { documentElement: {} },
    MutationObserver: class { constructor(fn) { callback = fn; } observe() {} disconnect() { disconnected++; } },
    setTimeout: fn => { timers.set(++timerId, fn); return timerId; }, clearTimeout: id => timers.delete(id),
    read: () => { reads++; return { state: observed }; },
  };
  pageRuntime(t, { document: context.document, MutationObserver: context.MutationObserver });
  t.mock.method(globalThis, 'setTimeout', context.setTimeout);
  t.mock.method(globalThis, 'clearTimeout', context.clearTimeout);
  const result = sessionModule.observeLogin(context.read);
  observed = 'logged_in'; callback();
  assert.equal((await result).state, 'logged_in');
  assert.equal(reads, 2); assert.equal(disconnected, 1); assert.equal(timers.size, 0);
});

test('DOM observation keeps explicit logout when the bounded wait ends and clears its observer', async t => {
  let finish, disconnected = 0;
  const context = {
    document: { documentElement: {} },
    MutationObserver: class { observe() {} disconnect() { disconnected++; } },
    setTimeout: fn => { finish = fn; return 1; }, clearTimeout() {}, read: () => ({ state: 'logged_out' }),
  };
  pageRuntime(t, { document: context.document, MutationObserver: context.MutationObserver });
  t.mock.method(globalThis, 'setTimeout', context.setTimeout);
  t.mock.method(globalThis, 'clearTimeout', context.clearTimeout);
  const result = sessionModule.observeLogin(context.read);
  finish(); assert.equal((await result).state, 'logged_out'); assert.equal(disconnected, 1);
});

test('Weibo current account config confirms login even when its page has no recognized avatar controls', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: 'unknown' });
  f.contents.executeJavaScript = async () => ({ state: 'logged_in', reason: 'account_config', store_present: true });
  assert.equal((await f.sessions.check('weibo')).state, 'logged_in');
});

test('Weibo config logout overrides stale profile DOM, but verification overrides account config', async t => {
  const f = fixture(t);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  let observed = 'logged_in';
  f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: observed });
  f.contents.executeJavaScript = async () => ({ state: 'logged_out', reason: 'account_config' });
  assert.equal((await f.sessions.check('weibo')).state, 'logged_out');
  observed = 'verification';
  f.contents.executeJavaScript = async () => { throw Error('verification must not inspect app state'); };
  assert.equal((await f.sessions.check('weibo')).state, 'verification');
});

test('Weibo account config alone cannot confirm a login without a valid platform cookie', async t => {
  const f = fixture(t); f.cookies([]);
  f.contents.getURL = () => 'https://m.weibo.cn/';
  f.contents.executeJavaScriptInIsolatedWorld = async () => ({ state: 'unknown' });
  f.contents.executeJavaScript = async () => ({ state: 'logged_in', reason: 'account_config' });
  assert.notEqual((await f.sessions.check('weibo')).state, 'logged_in');
  assert.equal(f.sessions.records.weibo.last_confirmed_at, '');
});
