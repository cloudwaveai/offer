import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick } from 'vue'
import { loadPage, flush } from './helpers/load-page.mjs'

// Public ElTable selection contract: programmatic updates emit selection-change,
// while a user click additionally emits select/select-all. No DOM or browser.
function table() {
  const selected = new Map()
  return {
    get ids() { return [...selected.keys()].sort((a, b) => a - b) },
    clearSelection() { selected.clear() },
    toggleRowSelection(row, checked) { if (checked) selected.set(row.id, row); else selected.delete(row.id) },
    setScrollTop() {},
  }
}
const ids = value => Array.from(value).sort((a, b) => a - b)
const settle = async () => { await nextTick(); await flush(); await nextTick() }

for (const view of ['MediaData', 'MediaWorkspace']) {
  test(`${view} restores visible checkboxes after leaving the results table and keeps count and submitted IDs consistent`, async t => {
    const rows = [1, 2].map(id => ({ id, content: '保险内容', ai_analysis: { status: 'unanalysed' } })), calls = []
    const page = await loadPage(`views/${view}.vue`, { api: {
      async get(path) { return path.endsWith('/sources') ? { items: [{ platform: 'baidu', available: true, safety: {} }] }
        : { items: path.endsWith('/posts') ? structuredClone(rows) : [], total: 2, page: 1 } },
      async post(path, body) { calls.push({ path, body }); return path.endsWith('/preview') ? { scope: body, total: 2, max_id: 99 } : { total: 2, id: 'batch' } },
    } }); t.after(page.close)
    const bindings = page.bindings, ref = view === 'MediaData' ? bindings.dataTable : bindings.postTable
    const first = table()
    if (ref) ref.value = first
    bindings.opinion.setSelection(rows)
    await settle()
    if (view === 'MediaData') bindings.state.view = 'related-searches'
    else bindings.tab.value = 'related-searches'
    if (ref) ref.value = null
    await settle()
    const returned = table()
    if (ref) ref.value = returned
    if (view === 'MediaData') bindings.state.view = 'posts'
    else bindings.tab.value = 'posts'
    await settle()
    assert.deepEqual(ids(bindings.opinion.state.selectedIds), [1, 2])
    assert.deepEqual(returned.ids, [1, 2])
    await bindings.fillAnalyses()
    assert.deepEqual(ids(calls.at(-1).body.post_ids), returned.ids)
    await bindings.opinion.submitBackfill()
    assert.deepEqual(ids(calls.at(-1).body.post_ids), returned.ids)
  })

  test(`${view} merges page selections and reconciles refreshed statuses without ghost counts`, async t => {
    const records = [1, 2, 3, 4].map(id => ({ id, content: '保险内容', ai_analysis: { status: 'unanalysed' } }))
    const page = await loadPage(`views/${view}.vue`, { api: {
      async get(path, options = {}) {
        if (path.endsWith('/sources')) return { items: [{ platform: 'baidu', available: true, safety: {} }] }
        const n = options.params?.page || 1
        return { items: path.endsWith('/posts') ? structuredClone(records.slice((n - 1) * 2, n * 2)) : [], total: 4, page: n }
      },
    } }); t.after(page.close)
    const b = page.bindings, current = table()
    const tableRef = view === 'MediaData' ? b.dataTable : b.postTable
    const visible = () => view === 'MediaData' ? b.state.rows : b.posts.value
    tableRef.value = current; await settle()
    const go = async n => { if (view === 'MediaData') await b.changePage(n); else b.page.value = n; await settle() }
    b.selection.onSelect(visible()); await settle()
    assert.deepEqual(current.ids, [1, 2]); assert.deepEqual(ids(b.opinion.state.selectedIds), [1, 2])
    await go(2)
    assert.deepEqual(current.ids, []); assert.deepEqual(ids(b.opinion.state.selectedIds), [1, 2])
    b.selection.onSelect([visible()[0]]); await settle()
    assert.deepEqual(current.ids, [3]); assert.deepEqual(ids(b.opinion.state.selectedIds), [1, 2, 3])
    await go(1)
    assert.deepEqual(current.ids, [1, 2])
    b.selection.onSelect([visible()[1]]); await settle()
    assert.deepEqual(current.ids, [2]); assert.deepEqual(ids(b.opinion.state.selectedIds), [2, 3])
    b.selection.onSelect([]); await settle()
    assert.deepEqual(current.ids, []); assert.deepEqual(ids(b.opinion.state.selectedIds), [3])
    await go(2)
    assert.deepEqual(current.ids, [3])
    records[2].ai_analysis = { status: 'done', has_completed: true }
    await b.reload(); await settle()
    assert.deepEqual(current.ids, []); assert.deepEqual(ids(b.opinion.state.selectedIds), [])
    b.selection.onSelect([visible()[1]]); await settle()
    assert.deepEqual(current.ids, [4])
    if (view === 'MediaData') b.state.keyword = '其他关键词'
    else b.collectionKeyword.value = '其他关键词'
    await settle()
    assert.deepEqual(current.ids, []); assert.deepEqual(ids(b.opinion.state.selectedIds), [])
  })
}
