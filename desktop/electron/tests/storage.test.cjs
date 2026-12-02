'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const { checkCompatibility } = require('../storage.cjs');

test('incompatible storage is rejected before opening Chromium and never rewritten', t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-storage-check-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  checkCompatibility(directory);
  const marker = path.join(directory, 'storage-state.json');
  const original = JSON.stringify({ app_id: 'local.offer.desktop', format_version: 1, extra: true });
  fs.writeFileSync(marker, original); checkCompatibility(directory);
  assert.equal(fs.readFileSync(marker, 'utf8'), original);
  for (const content of ['{broken', 'null', '{"app_id":"local.offer.desktop","format_version":2}']) {
    fs.writeFileSync(marker, content);
    assert.throws(() => checkCompatibility(directory));
    assert.equal(fs.readFileSync(marker, 'utf8'), content);
  }
});
