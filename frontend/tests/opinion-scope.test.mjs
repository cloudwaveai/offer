import test from 'node:test'
import assert from 'node:assert/strict'
import { reactive } from 'vue'
import { loadComposable } from './helpers/load-composable.mjs'
import { deferred } from './helpers/load-page.mjs'

async function create(t, api, scope = reactive({ platform: 'weibo', keyword: '保险', page: 2 })) {
  const module = await loadComposable('useOpinionAnalysis.js'); t.after(module.close)
  return { view: module.exports.useOpinionAnalysis(api, () => scope), scope }
}
const plain = value => JSON.parse(JSON.stringify(value))

test('completed and queued records cannot enter a batch selection, including historical completed results', async t => {
  const { view } = await create(t, {})
  const rows = [{ id: 1, ai_analysis: { status: 'done', input_changed: true } },
    { id: 2, ai_analysis: { status: 'running' } }, { id: 3, ai_analysis: { status: 'pending' } },
    { id: 4, ai_analysis: { status: 'failed' } }, { id: 5, ai_analysis: { status: 'unanalysed' } },
    { id: 6, ai_analysis: { status: 'failed', has_completed: true } }]
  view.setSelection(rows)
  assert.deepEqual(plain(view.state.selectedIds), [4, 5])
})

test('batch selection deduplicates IDs; all selects the whole filtered scope; cancellation never queues a task', async t => {
  const calls = []
  const { view } = await create(t, { async post(path, body) {
    calls.push({ path, body }); return path.endsWith('/preview') ? { scope: body, total: body.post_ids?.length || 25, max_id: 90 } : { id: 'batch' }
  } })
  view.setSelection([{ id: 5 }, { id: 7 }, { id: 5 }])
  await view.openBackfill()
  assert.deepEqual(plain(calls.at(-1)), { path: '/desktop/media/analysis/backfill/preview', body: { platform: 'weibo', keyword: '保险', post_ids: [5, 7] } })
  view.state.backfill.open = false
  assert.equal(await view.submitBackfill(), null)
  assert.equal(calls.length, 1)
  await view.openBackfill(); await view.previewBackfill('all')
  assert.equal(view.state.backfill.preview.total, 25)
  assert.equal(calls.at(-1).body.post_ids, undefined)
  await view.submitBackfill()
  assert.deepEqual(plain(calls.at(-1)), { path: '/desktop/media/analysis/backfill', body: { platform: 'weibo', keyword: '保险', max_id: 90 } })
  assert.equal(view.state.backfill.open, false)
})

test('changing the filter clears old selection and invalidates an in-flight range preview', async t => {
  const wait = deferred(), calls = []
  const { view, scope } = await create(t, { async post(path, body) { calls.push({ path, body }); return wait.promise } })
  view.setSelection([{ id: 1 }]); const pending = view.openBackfill()
  scope.keyword = '其他保险'
  assert.deepEqual(plain(view.state.selectedIds), [])
  assert.equal(view.state.backfill.open, false)
  wait.resolve({ scope: { platform: 'weibo', keyword: '保险', post_ids: [1] }, total: 1, max_id: 1 })
  await pending
  assert.equal(view.state.backfill.preview, null)
  assert.equal(await view.submitBackfill(), null)
  assert.equal(calls.length, 1)
})

test('concurrency saves independently and a failed save preserves its previous value', async t => {
  const calls = []
  const { view } = await create(t, { async put(path, body) {
    calls.push({ path, body }); if (body.concurrency === 4) throw new Error('failed')
    return { auto_enabled: false, concurrency: body.concurrency, counts: {}, batches: [] }
  } })
  await view.setConcurrency(3)
  assert.equal(view.state.settings.concurrency, 3)
  assert.equal(view.state.settings.auto_enabled, false)
  await view.setConcurrency(4)
  assert.equal(view.state.settings.concurrency, 3)
  assert.ok(view.state.error)
  const count = calls.length
  await view.setConcurrency(null); await view.setConcurrency(5)
  assert.equal(calls.length, count)
})

test('failed or empty previews cannot submit and a failed queue write keeps the confirmed range', async t => {
  let mode = 'failed'
  const { view } = await create(t, { async post(path, body) {
    if (!path.endsWith('/preview') || mode === 'failed') throw new Error('failed')
    return { scope: body, max_id: 50, total: mode === 'empty' ? 0 : 3 }
  } })
  await view.openBackfill(); assert.equal(await view.submitBackfill(), null)
  mode = 'empty'; await view.previewBackfill(); assert.equal(await view.submitBackfill(), null)
  mode = 'valid'; await view.previewBackfill(); assert.equal(await view.submitBackfill(), null)
  assert.equal(view.state.backfill.open, true)
  assert.equal(view.state.backfill.preview.total, 3)
})
