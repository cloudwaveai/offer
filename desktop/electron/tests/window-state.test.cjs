'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const { loadWindowBounds, trackWindowBounds } = require('../window-state.cjs');

function fixture(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'offer-window-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const window = new EventEmitter();
  window.bounds = { x: 200, y: 80, width: 1240, height: 820 };
  window.isDestroyed = () => false;
  window.isMinimized = () => false;
  window.getNormalBounds = () => ({ ...window.bounds });
  let pending;
  return { directory, window, schedule: callback => { pending = callback; return 1; },
    cancel: () => { pending = undefined; }, run: () => { const callback = pending; pending = undefined; callback?.(); } };
}

test('a fresh install uses the existing default dimensions', t => {
  const f = fixture(t);
  assert.deepEqual(loadWindowBounds(f.directory), { width: 1088, height: 720 });
});

test('resizing and moving persist the last normal bounds for the next launch', t => {
  const f = fixture(t);
  const stop = trackWindowBounds(f.window, f.directory, f);
  t.after(stop);
  f.window.emit('resize');
  f.window.bounds = { x: -1200, y: 110, width: 1320, height: 860 };
  f.window.emit('move');
  f.run();
  assert.deepEqual(loadWindowBounds(f.directory), f.window.bounds);
  assert.deepEqual(fs.readdirSync(f.directory), ['window-state.json']);
});

test('closing flushes a pending change without waiting for the save timer', t => {
  const f = fixture(t);
  const stop = trackWindowBounds(f.window, f.directory, f);
  t.after(stop);
  f.window.emit('resize');
  f.window.emit('close');
  assert.deepEqual(loadWindowBounds(f.directory), f.window.bounds);
  assert.equal(f.window.listenerCount('resize'), 0);
  assert.equal(f.window.listenerCount('move'), 0);
});

test('minimizing does not overwrite normal dimensions; maximizing saves normal bounds', t => {
  const f = fixture(t);
  const stop = trackWindowBounds(f.window, f.directory, f);
  t.after(stop);
  f.window.emit('resize'); f.run();
  f.window.isMinimized = () => true;
  f.window.bounds = { x: 0, y: 0, width: 0, height: 0 };
  f.window.emit('resize'); f.run();
  assert.deepEqual(loadWindowBounds(f.directory), { x: 200, y: 80, width: 1240, height: 820 });
  f.window.isMinimized = () => false;
  f.window.bounds = { x: 100, y: 50, width: 1400, height: 900 };
  f.window.getBounds = () => ({ x: 0, y: 0, width: 1920, height: 1080 });
  f.window.emit('resize'); f.run();
  assert.deepEqual(loadWindowBounds(f.directory), f.window.bounds);
});

test('invalid or damaged saved UI state falls back without changing business settings', t => {
  const f = fixture(t);
  const filename = path.join(f.directory, 'window-state.json');
  fs.writeFileSync(path.join(f.directory, 'settings.json'), '{"preserved":true}');
  for (const value of ['{', 'null', '{"width":"1200","height":800}', '{"width":0,"height":800}']) {
    fs.writeFileSync(filename, value);
    assert.deepEqual(loadWindowBounds(f.directory, [], () => {}), { width: 1088, height: 720 });
  }
  fs.writeFileSync(filename, JSON.stringify({ width: 900, height: 600, x: 'bad', y: 5 }));
  assert.deepEqual(loadWindowBounds(f.directory), { width: 1000, height: 680 });
  assert.equal(fs.readFileSync(path.join(f.directory, 'settings.json'), 'utf8'), '{"preserved":true}');
});

test('removed monitors discard offscreen position while retaining saved dimensions', t => {
  const f = fixture(t);
  fs.writeFileSync(path.join(f.directory, 'window-state.json'), JSON.stringify(f.window.bounds));
  const displays = [{ workArea: { x: -1920, y: 0, width: 1920, height: 1080 } }];
  assert.deepEqual(loadWindowBounds(f.directory, displays), { width: 1240, height: 820 });
  displays.push({ workArea: { x: 0, y: 0, width: 1920, height: 1080 } });
  assert.deepEqual(loadWindowBounds(f.directory, displays), f.window.bounds);
});

test('save failures are reported and the prior usable state is retained', t => {
  const f = fixture(t);
  const filename = path.join(f.directory, 'window-state.json');
  fs.mkdirSync(filename);
  const errors = [];
  const stop = trackWindowBounds(f.window, f.directory, { ...f, report: message => errors.push(message) });
  t.after(stop);
  f.window.emit('resize'); f.run();
  assert.equal(errors.length, 1);
  assert.match(errors[0], /window/i);
  assert.ok(fs.statSync(filename).isDirectory());
  assert.deepEqual(fs.readdirSync(f.directory), ['window-state.json']);
});
