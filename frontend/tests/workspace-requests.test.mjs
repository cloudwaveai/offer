import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick } from 'vue'
import { loadPage, flush, deferred } from './helpers/load-page.mjs'

test('each media tab clears stale data on read failure and can recover on explicit refresh', async t => {
  let fail = false
  const api = { async get(url, config) {
    if (fail) throw new Error('local service unavailable')
    return url.endsWith('/sources') ? { items: [{ platform: 'baidu', available: true, active_tasks: 0 }] }
      : { items: [{ id: 1, content: 'saved row' }], total: 1, page: config.params.page || 1 }
  } }
  const page = await loadPage('views/MediaWorkspace.vue', { api }); t.after(page.close)
  const b = page.bindings
  for (const [tab, rows, total] of [['posts', 'posts', 'total'], ['tasks', 'tasks', 'taskTotal'],
    ['related-searches', 'related', 'relatedTotal'], ['plans', 'plans', null]]) {
    b.tab.value = tab; await nextTick(); await flush()
    assert.equal(b[rows].value.length, 1)
    fail = true; await b.reload()
    assert.equal(b[rows].value.length, 0, `${tab} must not show old rows as current results`)
    if (total) assert.equal(b[total].value, 0)
    assert.equal(b.disabled.value, true)
    assert.match(b.error.value, /无法读取/)
    fail = false; await b.reload()
    assert.equal(b[rows].value[0].content, 'saved row')
    assert.equal(b.error.value, '')
    assert.equal(b.loaded.value, true)
  }
  assert.equal(page.timers.size, 0)
})

test('cancelled media responses cannot publish rows or re-enable collection', async t => {
  const reads = []
  const api = { async get(url, config) {
    if (url.endsWith('/sources')) return { items: [{ platform: 'baidu', available: true, active_tasks: 0 }] }
    const pending = deferred(); reads.push({ ...pending, signal: config.signal }); return pending.promise
  } }
  const page = await loadPage('views/MediaWorkspace.vue', { api }); t.after(page.close)
  const b = page.bindings
  const reload = b.refresh({ cancel: true })
  assert.equal(reads[0].signal.aborted, true)
  reads[0].resolve({ items: [{ id: 1, content: 'cancelled row' }], total: 1, page: 1 }); await flush()
  assert.equal(b.posts.value.length, 0)
  assert.equal(b.loaded.value, false)
  reads[1].resolve({ items: [{ id: 2, content: 'latest row' }], total: 1, page: 1 }); await reload
  assert.equal(b.posts.value[0].id, 2)
})

function queueApi() {
  const calls = []
  let fail = false
  const namedApi = {
    async getCollectTasks(params) {
      calls.push({ ...params })
      if (fail) throw new Error('offline')
      return { items: [{ id: params.page }], total: 100, page: params.page,
        summary: { pending: 0, running: 0, done: 100, failed: 0 } }
    },
    deleteCollectTask: async () => {}, cancelCollectTask: async () => {}, getTaskCandidates: async () => ({ items: [] }),
  }
  return { namedApi, calls, fail: value => { fail = value } }
}

test('task queue displays failed reads and recovers without leaving stale tasks', async t => {
  const fixture = queueApi(), page = await loadPage('components/CollectTaskQueue.vue', fixture); t.after(page.close)
  const b = page.bindings
  assert.equal(b.tasks.value[0].id, 1)
  fixture.fail(true); await b.refresh()
  assert.equal(b.tasks.value.length, 0)
  assert.match(b.error.value, /任务.*读取失败/)
  fixture.fail(false); await b.refresh()
  assert.equal(b.tasks.value[0].id, 1)
  assert.equal(b.error.value, '')
})

test('changing queue page size resets to page one with only one target read', async t => {
  const fixture = queueApi(), page = await loadPage('components/CollectTaskQueue.vue', fixture); t.after(page.close)
  const b = page.bindings
  b.page.value = 3; await nextTick(); await flush()
  const before = fixture.calls.length
  b.pageSize.value = 20; await nextTick(); await flush(); await flush()
  assert.deepEqual(fixture.calls.slice(before), [{ page: 1, size: 20 }])
  assert.equal(page.timers.size, 0)
})

test('late task candidates cannot overwrite the currently opened task', async t => {
  const fixture = queueApi(), reads = []
  fixture.namedApi.getTaskCandidates = (id, options) => {
    const pending = deferred(); reads.push({ id, options, ...pending }); return pending.promise
  }
  const page = await loadPage('components/CollectTaskQueue.vue', fixture); t.after(page.close)
  const b = page.bindings
  const first = b.viewCandidates({ id: 1 }), second = b.viewCandidates({ id: 2 })
  reads[1].resolve({ items: [{ geek_id: 'new-task' }] }); await second
  reads[0].resolve({ items: [{ geek_id: 'old-task' }] }); await first
  assert.equal(b.candTask.value.id, 2)
  assert.equal(b.candList.value[0].geek_id, 'new-task')
  assert.equal(b.candLoading.value, false)
})
