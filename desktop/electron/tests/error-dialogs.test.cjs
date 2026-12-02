'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { ErrorDialogs } = require('../error-dialogs.cjs');

test('operation errors are modal, duplicate messages merge until dismissed, and different errors queue', async () => {
  const messages = [], finishes = [];
  const dialogs = new ErrorDialogs(message => { messages.push(message); return new Promise(resolve => finishes.push(resolve)); });
  const first = dialogs.show('请先完成飞书登录');
  assert.equal(dialogs.show('请先完成飞书登录'), first);
  const second = dialogs.show('页面加载失败');
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(messages, ['请先完成飞书登录']);
  finishes.shift()(); await first; await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(messages, ['请先完成飞书登录', '页面加载失败']);
  finishes.shift()(); await second;
  assert.equal(dialogs.pending.size, 0);
});

test('closing cancels queued dialogs and a display failure does not block later errors', async () => {
  let open = false, calls = 0;
  const dialogs = new ErrorDialogs(async () => { calls++; if (calls === 1) throw Error('closed'); }, () => open);
  await dialogs.show('软件正在关闭'); assert.equal(calls, 0);
  open = true;
  await dialogs.show('first'); await dialogs.show('second');
  assert.equal(calls, 2); assert.equal(dialogs.pending.size, 0);
});
