import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import * as Vue from 'vue'
import * as Icons from '@element-plus/icons-vue'
import { parse, compileScript } from '@vue/compiler-sfc'

const tick = () => new Promise(resolve => setImmediate(resolve))
const deferred = () => {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
const platformRows = ['boss', 'douyin', 'weibo', 'toutiao', 'baidu'].map(platform => ({
  platform, label: platform, available: true, requires_login: platform !== 'baidu',
  login: { state: 'logged_in' },
}))

// Real component setup and polling lifecycle; only the API and DOM are isolated.
async function overview() {
  const mounted = [], unmounted = [], requests = [], timers = []
  const document = new EventTarget(); document.hidden = false
  const context = vm.createContext({ document, AbortController,
    setTimeout: (...args) => { timers.push(args); return timers.length }, clearTimeout() {} })
  const request = (method, url, options) => {
    const pending = deferred(); requests.push({ method, url, options, ...pending }); return pending.promise
  }
  const api = { get: (url, options) => request('GET', url, options), post: url => request('POST', url) }
  const modules = new Map()
  const externals = {
    vue: { ...Vue, onMounted: fn => mounted.push(fn), onBeforeUnmount: fn => unmounted.push(fn) },
    'vue-router': { useRouter: () => ({ push() {} }) },
    '@element-plus/icons-vue': Icons,
    '../api': { default: api }, '../desktop': { selectPlatform() {} },
  }
  function synthetic(key, values) {
    if (!modules.has(key)) modules.set(key, new vm.SyntheticModule(Object.keys(values), function () {
      for (const [name, value] of Object.entries(values)) this.setExport(name, value)
    }, { context }))
    return modules.get(key)
  }
  const source = await fs.readFile(new URL('../src/components/CollectionOverview.vue', import.meta.url), 'utf8')
  const component = new vm.SourceTextModule(compileScript(parse(source).descriptor, { id: 'overview' }).content, { context })
  await component.link(async name => {
    if (externals[name]) return synthetic(name, externals[name])
    if (name.endsWith('.vue')) return synthetic(name, { default: {} })
    assert.equal(name, '../composables/usePolling')
    const polling = new vm.SourceTextModule(await fs.readFile(new URL('../src/composables/usePolling.js', import.meta.url), 'utf8'), { context })
    await polling.link(() => synthetic('vue', externals.vue)); return polling
  })
  await component.evaluate()
  const scope = Vue.effectScope()
  const bindings = scope.run(() => component.namespace.default.setup({}, { expose() {} }))
  for (const fn of mounted) fn()
  await tick()
  return { bindings, requests, timers, document, close() { for (const fn of unmounted) fn(); scope.stop() } }
}

test('all platform entries exist before status requests complete and after remount', async () => {
  for (let mount = 0; mount < 2; mount++) {
    const page = await overview()
    try {
      assert.deepEqual(Array.from(page.bindings.sources.value, row => row.platform), ['douyin', 'weibo', 'toutiao', 'baidu'])
      assert.equal(page.bindings.platformLoading.value, true)
      assert.equal(page.requests.length, 2)
      assert.equal(page.timers.length, 0)
    } finally { page.close() }
  }
})

test('platform status renders without waiting for company statistics; company failure preserves it', async () => {
  const page = await overview()
  try {
    page.requests.find(x => x.url === '/desktop/platforms').resolve({ items: platformRows })
    await tick()
    assert.equal(page.bindings.sources.value[1].login.state, 'logged_in')
    assert.equal(page.bindings.platformLoading.value, false)
    page.requests.find(x => x.url === '/company/brands').reject(new Error('database unavailable'))
    await tick()
    assert.equal(page.bindings.boss.value.login.state, 'logged_in')
    assert.equal(page.bindings.sources.value.length, 4)
    assert.match(page.bindings.error.value, /企业统计/)
    page.document.hidden = true; page.document.dispatchEvent(new Event('visibilitychange'))
    page.document.hidden = false; page.document.dispatchEvent(new Event('visibilitychange'))
    await tick()
    assert.equal(page.requests.length, 2, 'completed overview must stay manually refreshed')
    assert.equal(page.timers.length, 0)
  } finally { page.close() }
})

test('platform request failure keeps all entries and successful company statistics', async () => {
  const page = await overview()
  try {
    page.requests.find(x => x.url === '/desktop/platforms').reject(new Error('bridge unavailable'))
    page.requests.find(x => x.url === '/company/brands').resolve({ items: [{ last_job_count: 7 }] })
    await tick()
    assert.equal(page.bindings.sources.value.length, 4)
    assert.equal(page.bindings.jobs.value, 7)
    assert.equal(page.bindings.platformLoading.value, false)
    assert.match(page.bindings.error.value, /平台状态/)
  } finally { page.close() }
})

test('hidden or unmounted initial requests cannot publish stale statuses or cancellation errors', async () => {
  const page = await overview()
  try {
    page.document.hidden = true; page.document.dispatchEvent(new Event('visibilitychange'))
    assert.equal(page.requests[0].options.signal.aborted, true)
    page.requests[0].resolve({ items: platformRows })
    page.requests[1].reject(new Error('canceled'))
    await tick()
    assert.equal(page.bindings.boss.value.login, undefined)
    assert.equal(page.bindings.error.value, '')
    page.document.hidden = false; page.document.dispatchEvent(new Event('visibilitychange'))
    await tick()
    assert.equal(page.requests.length, 4, 'interrupted initial load resumes once visible')
    page.close()
    page.requests[2].reject(new Error('canceled'))
    page.requests[3].resolve({ items: [{ last_job_count: 99 }] })
    await tick()
    assert.equal(page.bindings.error.value, '')
    assert.equal(page.bindings.brands.value, null)
  } finally { page.close() }
})

test('explicit refresh checks sessions once, reloads both resources and clears recovered errors', async () => {
  const page = await overview()
  try {
    page.requests[0].resolve({ items: platformRows, storage_error: true })
    page.requests[1].reject(new Error('database unavailable'))
    await tick()
    assert.match(page.bindings.error.value, /登录记录保存异常/)
    const refresh = page.bindings.checkSessions()
    await page.bindings.checkSessions()
    assert.equal(page.requests.length, 3, 'repeated clicks cannot start concurrent session checks')
    assert.equal(page.requests[2].method, 'POST')
    assert.equal(page.requests[2].url, '/desktop/platforms/check')
    page.requests[2].resolve({})
    await tick()
    page.requests[3].resolve({ items: platformRows })
    page.requests[4].resolve({ items: [{ last_job_count: 7 }, { last_job_count: 3 }] })
    await refresh
    assert.equal(page.bindings.error.value, '')
    assert.equal(page.bindings.jobs.value, 10)
    assert.equal(page.bindings.checking.value, false)
    assert.equal(page.timers.length, 0)
    const failed = page.bindings.checkSessions()
    page.requests[5].reject(new Error('check failed'))
    await failed
    assert.equal(page.bindings.checking.value, false)
    assert.equal(page.requests.length, 6, 'failed session check must not trigger further work')
  } finally { page.close() }
})
