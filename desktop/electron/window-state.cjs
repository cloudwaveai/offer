'use strict';
const fs = require('node:fs');
const path = require('node:path');
const DEFAULT_BOUNDS = Object.freeze({ width: 1088, height: 720 });
const reportError = message => console.warn(message);

function validBounds(value) {
  return value && ['width', 'height'].every(key => Number.isInteger(value[key]) && value[key] > 0 && value[key] <= 32768);
}

function loadWindowBounds(directory, displays = [], report = reportError) {
  try {
    const saved = JSON.parse(fs.readFileSync(path.join(directory, 'window-state.json'), 'utf8'));
    if (!validBounds(saved)) throw new Error('invalid bounds');
    const bounds = { width: Math.max(1000, saved.width), height: Math.max(680, saved.height) };
    if (Number.isSafeInteger(saved.x) && Number.isSafeInteger(saved.y)) {
      // Keep a reachable title bar when a previously used monitor is disconnected.
      const reachable = !displays.length || displays.some(({ workArea: area }) =>
        saved.x + bounds.width >= area.x + 64 && saved.x <= area.x + area.width - 64 &&
        saved.y >= area.y && saved.y + 32 <= area.y + area.height);
      if (reachable) Object.assign(bounds, { x: saved.x, y: saved.y });
    }
    return bounds;
  } catch (error) {
    if (error.code !== 'ENOENT') report(`Window state could not be restored (${error.code || 'invalid data'})`);
    return { ...DEFAULT_BOUNDS };
  }
}

function trackWindowBounds(window, directory, { schedule = setTimeout, cancel = clearTimeout, report = reportError } = {}) {
  const filename = path.join(directory, 'window-state.json');
  const temporary = filename + '.tmp';
  let timer, pending, stopped = false;
  function capture() {
    if (window.isDestroyed() || window.isMinimized?.()) return;
    const bounds = window.getNormalBounds?.();
    if (validBounds(bounds)) pending = { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height };
  }
  function flush() {
    timer = undefined;
    if (!pending) return;
    try {
      fs.writeFileSync(temporary, JSON.stringify(pending));
      fs.renameSync(temporary, filename);
      pending = undefined;
    } catch (error) {
      report(`Window state could not be saved (${error.code || 'write error'})`);
    } finally {
      try { fs.unlinkSync(temporary); }
      catch (error) { if (error.code !== 'ENOENT') report(`Window state temporary file cleanup failed (${error.code})`); }
    }
  }
  function change() {
    capture();
    if (timer !== undefined) cancel(timer);
    if (pending) timer = schedule(flush, 200);
  }
  function stop() {
    if (stopped) return;
    stopped = true;
    if (timer !== undefined) cancel(timer);
    flush();
    window.removeListener('resize', change);
    window.removeListener('move', change);
    window.removeListener('close', close);
  }
  function close() { capture(); stop(); }
  window.on('resize', change);
  window.on('move', change);
  window.on('close', close);
  return stop;
}
module.exports = { loadWindowBounds, trackWindowBounds };
