import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'

async function loadHook(name) {
  const mounted = [], unmounted = [], timers = new Map()
  let id = 0
  const document = new EventTarget()
  document.hidden = false
  const context = vm.createContext({ AbortController, Promise, document,
    setTimeout: callback => { timers.set(++id, callback); return id },
    clearTimeout: key => timers.delete(key) })
  const vue = new vm.SyntheticModule(['onMounted', 'onBeforeUnmount'], function () {
    this.setExport('onMounted', callback => mounted.push(callback))
    this.setExport('onBeforeUnmount', callback => unmounted.push(callback))
  }, { context })
  const source = await fs.readFile(new URL(`../src/composables/${name}.js`, import.meta.url), 'utf8')
  const module = new vm.SourceTextModule(source, { context })
  await module.link(() => vue)
  await module.evaluate()
  return { hook: module.namespace[name], mounted, unmounted, timers, document }
}
const flush = () => new Promise(resolve => setImmediate(resolve))

test('polling coalesces refreshes, does not overlap, and cancels work on disposal', async () => {
  const state = await loadHook('usePolling')
  let finish, calls = 0, signal
  const polling = state.hook(options => {
    calls++; signal = options.signal
    return new Promise(resolve => { finish = resolve })
  }, 5000)
  state.mounted.forEach(callback => callback())
  await flush()
  polling.refresh(); polling.refresh()
  assert.equal(calls, 1)
  finish()
  await flush()
  assert.equal(calls, 2)
  state.unmounted.forEach(callback => callback())
  assert.equal(signal.aborted, true)
  finish()
  await flush()
  assert.equal(state.timers.size, 0)
})

test('hidden pages pause network polling and visibility restores one refresh', async () => {
  const state = await loadHook('usePolling')
  let calls = 0
  state.document.hidden = true
  state.hook(async () => { calls++ }, 5000)
  state.mounted.forEach(callback => callback())
  await flush()
  assert.equal(calls, 0)
  assert.equal(state.timers.size, 0)
  state.document.hidden = false
  state.document.dispatchEvent(new Event('visibilitychange'))
  await flush()
  assert.equal(calls, 1)
  state.unmounted.forEach(callback => callback())
  assert.equal(state.timers.size, 0)
})

test('latest request ignores responses for superseded filters and aborts on disposal', async () => {
  const state = await loadHook('useLatestRequest')
  const request = state.hook()
  const results = [], signals = []
  let firstDone, secondDone
  const first = request(options => {
    signals.push(options.signal)
    return new Promise(resolve => { firstDone = resolve })
  }, result => results.push(result))
  const second = request(options => {
    signals.push(options.signal)
    return new Promise(resolve => { secondDone = resolve })
  }, result => results.push(result))
  assert.equal(signals[0].aborted, true)
  secondDone('new filter'); await second
  firstDone('old filter'); await first
  assert.deepEqual(results, ['new filter'])
  state.unmounted.forEach(callback => callback())
  assert.equal(signals[1].aborted, true)
})

test('manual pages load once, never schedule refreshes and do not reload on returning to the window',async()=>{
  const state=await loadHook('usePolling');let calls=0
  const page=state.hook(async()=>{calls++},0)
  state.mounted.forEach(callback=>callback());await flush()
  assert.equal(calls,1);assert.equal(state.timers.size,0)
  state.document.hidden=true;state.document.dispatchEvent(new Event('visibilitychange'))
  state.document.hidden=false;state.document.dispatchEvent(new Event('visibilitychange'));await flush()
  assert.equal(calls,1)
  await page.refresh();assert.equal(calls,2);assert.equal(state.timers.size,0)
  state.unmounted.forEach(callback=>callback())
})

test('a manual page first opened while hidden loads only on its first display',async()=>{
  const state=await loadHook('usePolling');let calls=0;state.document.hidden=true
  state.hook(async()=>{calls++},0);state.mounted.forEach(callback=>callback());await flush()
  assert.equal(calls,0)
  state.document.hidden=false;state.document.dispatchEvent(new Event('visibilitychange'));await flush()
  assert.equal(calls,1);assert.equal(state.timers.size,0)
  state.document.hidden=true;state.document.dispatchEvent(new Event('visibilitychange'))
  state.document.hidden=false;state.document.dispatchEvent(new Event('visibilitychange'));await flush()
  assert.equal(calls,1)
  state.unmounted.forEach(callback=>callback())
})

test('session authorization checks retain their delayed periodic schedule',async()=>{
  const state=await loadHook('usePolling');let calls=0
  state.hook(async()=>{calls++},60000,{immediate:false})
  state.mounted.forEach(callback=>callback());await flush()
  assert.equal(calls,0);assert.equal(state.timers.size,1)
  const check=state.timers.values().next().value
  check();await flush()
  assert.equal(calls,1);assert.equal(state.timers.size,1)
  state.unmounted.forEach(callback=>callback());assert.equal(state.timers.size,0)
})

test('polling aborts superseded and hidden requests without overlapping a new request', async () => {
  const state = await loadHook('usePolling')
  let active = 0, calls = 0
  const polling = state.hook(({ signal }) => {
    active++; calls++
    assert.equal(active, 1)
    return new Promise((_resolve, reject) => signal.addEventListener('abort', () => {
      active--; reject(new Error('cancelled'))
    }, { once: true }))
  }, 5000)
  state.mounted.forEach(callback => callback()); await flush()
  polling.refresh({ cancel: true }); await flush()
  assert.equal(calls, 2)
  state.document.hidden = true
  state.document.dispatchEvent(new Event('visibilitychange')); await flush()
  assert.equal(active, 0)
  assert.equal(state.timers.size, 0)
  state.document.hidden = false
  state.document.dispatchEvent(new Event('visibilitychange')); await flush()
  assert.equal(calls, 3)
  state.unmounted.forEach(callback => callback()); await flush()
  assert.equal(active, 0)
})

test('manual refresh requested while hidden is retained and coalesced until visible', async t => {
  const state = await loadHook('usePolling'); let calls = 0
  const page = state.hook(async () => { calls++ }, 0)
  t.after(() => state.unmounted.forEach(fn => fn()))
  state.mounted.forEach(fn => fn()); await flush()
  state.document.hidden = true; state.document.dispatchEvent(new Event('visibilitychange'))
  await page.refresh(); await page.refresh()
  assert.equal(calls, 1)
  state.document.hidden = false; state.document.dispatchEvent(new Event('visibilitychange')); await flush()
  assert.equal(calls, 2, 'latest user action must not be discarded while hidden')
  assert.equal(state.timers.size, 0)
  state.document.hidden = true; state.document.dispatchEvent(new Event('visibilitychange'))
  state.document.hidden = false; state.document.dispatchEvent(new Event('visibilitychange')); await flush()
  assert.equal(calls, 2, 'an idle manual page must not refresh on every return')
})

test('an interrupted manual reload resumes once even after the first successful load', async t => {
  const state = await loadHook('usePolling'); let calls = 0
  const page = state.hook(({ signal }) => {
    if (++calls !== 2) return Promise.resolve()
    return new Promise((_resolve, reject) => signal.addEventListener('abort', () => reject(new Error('cancelled')), { once: true }))
  }, 0)
  t.after(() => state.unmounted.forEach(fn => fn()))
  state.mounted.forEach(fn => fn()); await flush()
  const reload = page.refresh(); await flush()
  assert.equal(calls, 2)
  state.document.hidden = true; state.document.dispatchEvent(new Event('visibilitychange'))
  await reload
  state.document.hidden = false; state.document.dispatchEvent(new Event('visibilitychange')); await flush()
  assert.equal(calls, 3, 'interrupted explicit reload must resume on return')
  assert.equal(state.timers.size, 0)
})

test('queued refresh promises wait for the final response and never overlap requests', async t => {
  const state = await loadHook('usePolling'); const completions = []
  const page = state.hook(() => new Promise(resolve => completions.push(resolve)), 0)
  t.after(() => state.unmounted.forEach(fn => fn()))
  state.mounted.forEach(fn => fn()); await flush()
  let finished = false
  const queued = page.refresh().then(() => { finished = true })
  page.refresh()
  assert.equal(completions.length, 1)
  completions[0](); await flush()
  assert.equal(completions.length, 2)
  assert.equal(finished, false, 'caller must await the queued latest page, not only the old request')
  completions[1](); await queued
  assert.equal(finished, true)
  assert.equal(state.timers.size, 0)
})
