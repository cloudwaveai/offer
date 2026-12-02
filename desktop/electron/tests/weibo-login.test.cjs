'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { readWeiboLoginState } = require('../weibo-login.cjs');

function inspect(config, extra = {}) {
  const app = { __vue__: { $store: { state: { config } } } };
  const prior = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', { configurable: true, value: extra.document || { getElementById: () => app } });
  try { return readWeiboLoginState(); }
  finally { if (prior) Object.defineProperty(globalThis, 'document', prior); else delete globalThis.document; }
}

test('Weibo account state comes from the existing application config without exposing identity fields', () => {
  const result = inspect({ login: true, uid: '123456', user: { name: 'PRIVATE-NAME' }, token: 'PRIVATE-TOKEN' });
  assert.equal(result.state, 'logged_in');
  assert.equal(JSON.stringify(result).includes('123456'), false);
  assert.equal(JSON.stringify(result).includes('PRIVATE'), false);
  assert.equal(inspect({ login: false, uid: '0' }).state, 'logged_out');
});

test('missing, ambiguous or malformed account evidence cannot claim a login', () => {
  for (const config of [null, {}, { login: 'true', uid: '123' }, { login: 1 }, { login: null }])
    assert.equal(inspect(config).state, 'unknown');
  assert.equal(inspect(null, { document: { getElementById: () => null } }).state, 'unknown');
});

test('live mobile config can confirm login without disclosing or requiring an account ID', () => {
  // Live diagnostic: DOM unknown, cookie present, config.login boolean true,
  // with no config.uid field. Identity fields are not part of this contract.
  assert.equal(inspect({ login: true }).state, 'logged_in');
  assert.equal(inspect({ login: false, uid: '123' }).state, 'logged_out');
  assert.equal(inspect({ login: true, config: { login: false } }).state, 'unknown');
});

test('the supported Vue config wrapper is read without scanning posts or requesting network data', () => {
  assert.equal(inspect({ config: { login: true, uid: 98765 } }).state, 'logged_in');
  const result = vm.runInNewContext(`(${readWeiboLoginState.toString()})()`, {
    document: { getElementById: () => ({ __vue_app__: { config: { globalProperties: {
      $store: { state: { config: { login: true } } },
    } } } }) },
  });
  assert.equal(result.state, 'logged_in', 'the serialized fixed reader must run without host dependencies');
});
