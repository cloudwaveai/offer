import test from 'node:test'
import assert from 'node:assert/strict'
import { loadComposable } from './helpers/load-composable.mjs'

test('settings pagination uses 5/10/20 independently, remembers size, and resets to page one', async () => {
  const storage = new Map([['models', '10'], ['prompts', 'invalid']])
  const module = await loadComposable('useSettingsPagination.js', storage)
  const requests = []
  const pager = module.exports.useSettingsPagination('models', async () => requests.push([pager.state.page, pager.state.size]))
  assert.equal(pager.state.size, 10)
  pager.apply({ total: 25, page: 1 })
  await pager.go(3); assert.deepEqual(requests.at(-1), [3, 10])
  await pager.onSize(20); assert.deepEqual(requests.at(-1), [1, 20])
  assert.equal(storage.get('models'), '20')
  const prompts = module.exports.useSettingsPagination('prompts', async () => {})
  assert.equal(prompts.state.size, 5)
  await prompts.onSize(7); assert.equal(prompts.state.size, 5)
  pager.apply({ total: 0, page: 1 }); await pager.go(999)
  assert.equal(pager.state.page, 1)
  const blocked = module.exports.useSettingsPagination('blocked', async () => {}, {
    getItem() { throw new Error('denied') }, setItem() { throw new Error('denied') },
  })
  await blocked.onSize(10); assert.equal(blocked.state.size, 10)
})
