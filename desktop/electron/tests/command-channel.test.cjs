'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { CommandChannel } = require('../command-channel.cjs');
const http = require('node:http');

test('command channel authorizes exact host/token and acknowledges every accepted operation', async t => {
  const operations = [];
  const channel = new CommandChannel(action => operations.push(action));
  await channel.listen();
  t.after(() => channel.close());
  const url = `http://127.0.0.1:${channel.port}/action/login-recruit`;
  const headers = { Authorization: `Bearer ${channel.token}` };
  assert.equal((await fetch(url, { method: 'POST' })).status, 403);
  assert.equal((await fetch(url, { method: 'POST', headers: { Authorization: 'Bearer wrong' } })).status, 403);
  assert.equal((await fetch(url, { method: 'POST', headers: { ...headers, Origin: 'https://www.zhipin.com' } })).status, 403);
  const rebound = await new Promise(resolve => {
    const request = http.request(url, { method: 'POST', headers: { ...headers, Host: 'other.host' } }, response => {
      response.resume(); resolve(response.statusCode);
    });
    request.end();
  });
  assert.equal(rebound, 403);
  assert.equal((await fetch(url, { headers })).status, 404);
  assert.equal((await fetch(url + '?other', { method: 'POST', headers })).status, 404);
  const results = await Promise.all(Array.from({ length: 20 }, () => fetch(url, { method: 'POST', headers })));
  assert.ok(results.every(result => result.status === 200));
  assert.equal(operations.length, 20);
});

test('command channel waits for completion and reports failure rather than false success', async t => {
  const errors=[];
  const channel = new CommandChannel(async () => { throw new Error('failed to open folder'); },
    (...args) => { errors.push(args); throw new Error('logging failed'); });
  await channel.listen();
  t.after(() => channel.close());
  const response = await fetch(`http://127.0.0.1:${channel.port}/action/open-data`, {
    method: 'POST', headers: { Authorization: `Bearer ${channel.token}` } });
  assert.equal(response.status, 503);
  assert.equal(errors.length,1);
  assert.equal(errors[0].length,2);
  assert.equal(errors[0][0],'open-data');
  assert.equal(errors[0][1].message,'failed to open folder');
  assert.deepEqual(await response.json(),{success:false});
});

test('content sources open inside the app and record commands validate bounded URL payloads', async t => {
  const operations = [];
  const channel = new CommandChannel((action, payload) => operations.push({ action, payload }));
  await channel.listen();
  t.after(() => channel.close());
  const call = (action, body = '') => fetch(`http://127.0.0.1:${channel.port}/action/${action}`, {
    method: 'POST', headers: { Authorization: `Bearer ${channel.token}` }, body,
  });
  for (const source of ['douyin', 'weibo', 'toutiao', 'baidu']) {
    assert.equal((await call(`login-${source}`)).status, 200);
    assert.equal((await call(`browse-${source}`, JSON.stringify({ url: 'https://example.com/article' }))).status, 200);
  }
  for (const url of ['javascript:alert(1)', 'file:///C:/Windows', 'http://example.com', 'https://user:password@example.com']) {
    assert.equal((await call('browse-baidu', JSON.stringify({ url }))).status, 400);
  }
  assert.equal((await call('browse-recruit', JSON.stringify({ url: 'https://example.com' }))).status, 404);
  assert.equal((await call('browse-weibo', '{')).status, 400);
  assert.equal((await call('browse-weibo', JSON.stringify({ url: 'https://example.com/' + 'x'.repeat(8200) }))).status, 413);
  assert.equal(operations.length, 8);
});
