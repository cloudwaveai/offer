import test from 'node:test'
import assert from 'node:assert/strict'
import { reactive, nextTick } from 'vue'
import { loadPage, deferred } from './helpers/load-page.mjs'

const overview = enabled => ({ auto_enabled: enabled, model_ready: true, counts: {}, batches: [] })

test('opinion settings only change their own switch without creating collection or backfill tasks', async t => {
  const calls = []
  const page = await loadPage('components/OpinionAnalysisSettings.vue', { api: {
    async get(path) { calls.push({ path }); return overview(false) },
    async put(path, body) { calls.push({ path, body }); return overview(body.auto_enabled) },
    async post(path, body) { calls.push({ path, body }); return { id: 'batch', total: 50 } },
  } })
  t.after(page.close)
  assert.equal(page.bindings.state.settings.auto_enabled, false)
  await page.bindings.setAuto(true)
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), { path: '/desktop/media/analysis/settings', body: { auto_enabled: true } })
  assert.equal(calls.length, 2)
  assert.ok(calls.every(row => row.path === '/desktop/media/analysis/settings'))
  assert.equal(page.timers.size, 0)
  assert.ok(calls.every(row => row.path.startsWith('/desktop/media/analysis/')))
})

test('failed automatic setting save preserves the previous state', async t => {
  const page = await loadPage('components/OpinionAnalysisSettings.vue', { api: {
    async get() { return overview(false) }, async put() { throw new Error('unavailable') },
  } })
  t.after(page.close)
  await page.bindings.setAuto(true)
  assert.equal(page.bindings.state.settings.auto_enabled, false)
  assert.ok(page.bindings.state.error)
})

test('both data and collection views preview exact local filters and require confirmation before queuing', async t => {
  for (const relative of ['views/MediaData.vue', 'views/MediaWorkspace.vue']) {
    const calls = []
    const route = reactive({ path: relative.includes('MediaData') ? '/opinion/weibo' : '/media/weibo', query: { task_id: '15' } })
    const page = await loadPage(relative, { route, api: {
      async get(path) { return path.endsWith('/sources') ? { items: [{ platform: 'weibo', available: true, safety: {} }] } : { items: [], total: 0, page: 1 } },
      async post(path, body) { calls.push({ path, body }); return path.endsWith('/preview') ? { scope: body, max_id: 99, total: 50 } : { id: 'batch', total: 50 } },
    } })
    t.after(page.close)
    if (relative.includes('MediaData')) { page.bindings.state.keyword = '叮咚保险'; page.bindings.state.query = '理赔'; page.bindings.state.recognition = 'unrecognized' }
    else { page.bindings.collectionKeyword.value = '叮咚保险'; page.bindings.query.value = '理赔'; page.bindings.taskFilter.value = 15; page.bindings.recognition.value = 'unrecognized' }
    await page.bindings.fillAnalyses()
    assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), { path: '/desktop/media/analysis/backfill/preview', body: { platform: 'weibo', task_id: 15, keyword: '叮咚保险', q: '理赔', recognition: 'unrecognized' } })
    assert.equal(calls.length,1)
    await page.bindings.opinion.submitBackfill()
    assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), { path: '/desktop/media/analysis/backfill', body: { platform: 'weibo', task_id: 15, keyword: '叮咚保险', q: '理赔', recognition: 'unrecognized', max_id: 99 } })
  }
})

test('manual judgement and manual result refresh preserve the post and historical task scope', async t => {
  const calls = [], events = []
  const props = reactive({ record: { id: 5, ai_analysis: { status: 'unanalysed' } }, taskId: 15 })
  const done = { status: 'done', result: { risk_level: 'medium', summary: '理赔争议', reason: '待核实', evidence: ['理赔未解决'], actions: [] }, model: {} }
  const page = await loadPage('components/OpinionAnalysisDetail.vue', { props, emit: (...args) => events.push(args), api: {
    async post(path, body) { calls.push({ path, body }); return { ai_analysis: { status: 'pending' } } },
    async get(path, options) { calls.push({ path, params: options.params }); return { ai_analysis: done } },
  } })
  t.after(page.close)
  assert.equal(calls.length, 0)
  await page.bindings.act()
  assert.equal(page.bindings.analysis.value.status, 'pending')
  await page.bindings.act()
  assert.equal(page.bindings.analysis.value.status, 'done')
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    { path: '/desktop/media/analysis/posts/5', body: { force: true, task_id: 15 } },
    { path: '/desktop/media/posts/5', params: { task_id: 15 } },
  ])
  assert.equal(events.length, 2); assert.equal(page.timers.size, 0)
})

test('a late judgement submission cannot replace a different record after navigation', async t => {
  const wait = deferred(), props = reactive({ record: { id: 1 }, taskId: 15 })
  const page = await loadPage('components/OpinionAnalysisDetail.vue', { props, api: { post: () => wait.promise } })
  t.after(page.close)
  const pending = page.bindings.act()
  props.record = { id: 2, ai_analysis: { status: 'failed', error: 'second record' } }; await nextTick()
  wait.resolve({ ai_analysis: { status: 'pending' } }); await pending
  assert.equal(page.bindings.analysis.value.status, 'failed')
  assert.equal(page.bindings.analysis.value.error, 'second record')
})

test('insufficient information, unrelated content and failures are not displayed as a healthy assessment', async t => {
  const props = reactive({ analysis: { status: 'failed' }, interactive: false })
  const page = await loadPage('components/OpinionJudgement.vue', { props }); t.after(page.close)
  assert.equal(page.bindings.label.value, '分析失败'); assert.equal(page.bindings.type.value, 'danger')
  props.analysis = { status: 'done', result: { relevance: 'uncertain', tone: 'uncertain', risk_level: 'none', needs_review: true } }
  assert.equal(page.bindings.label.value, '信息不足'); assert.equal(page.bindings.type.value, 'warning')
  props.analysis = { status: 'done', result: { relevance: 'unrelated', tone: 'neutral', risk_level: 'none' } }
  assert.equal(page.bindings.label.value, '与保险无关')
  props.analysis = { status: 'done', result: { relevance: 'insurance', tone: 'negative', risk_level: 'high' } }
  assert.equal(page.bindings.label.value, '高风险')
  assert.equal(page.timers.size, 0)
})

test('every detected risk level is red, while the no-risk result remains neutral', async t => {
  const props = reactive({ analysis: { status: 'done', result: { relevance: 'insurance', tone: 'negative', risk_level: 'low', is_negative: true } } })
  const page = await loadPage('components/OpinionJudgement.vue', { props }); t.after(page.close)
  for (const level of ['low', 'medium', 'high']) {
    props.analysis.result.risk_level = level
    assert.equal(page.bindings.type.value, 'danger', level)
  }
  props.analysis.result = { relevance: 'insurance', tone: 'neutral', risk_level: 'none', is_negative: false }
  assert.equal(page.bindings.label.value, '未发现负面')
  assert.notEqual(page.bindings.type.value, 'danger')
})
