'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parseHTML } = require('linkedom');
const vm = require('node:vm');
const { readFileSync } = require('node:fs');

function fixture(role = 'douyin') {
  const { EventEmitter } = require('node:events');
  const Module = require('node:module'), original = Module._load;
  const modulePath = require.resolve('../views.cjs');
  let options;
  class MockView {
    constructor(value) {
      options = value;
      this.webContents = Object.assign(new EventEmitter(), { setWindowOpenHandler() {} });
    }
    setVisible() {}
    setBounds() {}
  }
  const rendererSession = { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} };
  try {
    Module._load = function(name, ...rest) {
      if (name === 'electron') return { WebContentsView: MockView, session: { fromPartition: () => rendererSession } };
      return original.call(this, name, ...rest);
    };
    const window = Object.assign(new EventEmitter(), { isDestroyed: () => false, getContentSize: () => [800, 800] });
    new (require(modulePath).Views)(window).create(role, 'https://www.douyin.com/');
  } finally { Module._load = original; }
  const { document } = parseHTML('<header id="douyin-header"><svg class="aBnh3mJz"><path/></svg><svg class="JUwOkKOl"><path/></svg></header><article><svg class="JUwOkKOl"></svg></article>');
  const actions = [];
  const location = new URL('https://www.douyin.com/user/self');
  location.assign = url => actions.push(url);
  const page = { location, top: null, navigation: { currentEntry: { index: 1 }, entries: () => [
    { index: 0, url: 'https://www.douyin.com/search/example' }, { index: 1, url: location.href }] },
    history: { go: delta => actions.push(delta) }, addEventListener: (type, fn) => { if (type === 'click') page.click = fn; } };
  page.top = page;
  if (options.webPreferences.preload) vm.runInNewContext(readFileSync(options.webPreferences.preload, 'utf8'), { window: page, document, location, URL });
  const click = (selector, trusted = true) => page.click?.({ target: document.querySelector(selector), isTrusted: trusted, button: 0,
    preventDefault() {}, stopImmediatePropagation() {} });
  return { actions, click, page };
}
test('original Douyin header icons navigate on a user click, with home as the empty-history fallback', () => {
  const { actions, click, page } = fixture();
  click('.aBnh3mJz path');
  click('.JUwOkKOl path');
  page.navigation.entries = () => [];
  click('.JUwOkKOl path');
  assert.deepEqual(actions, ['https://www.douyin.com/', -1, 'https://www.douyin.com/']);
  click('article svg'); click('.JUwOkKOl path', false);
  assert.equal(actions.length, 3);
});
