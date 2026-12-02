import test from 'node:test'
import assert from 'node:assert/strict'
import { loadComposable } from './helpers/load-composable.mjs'

async function prompts() {
  const calls = []
  const database = { items: [], bindings: {}, scenes: { resume_summary: '简历总结', person_match: '人员比对' } }
  const api = {
    async get(path, options) {
      const size = options.params.page_size
      const page = Math.min(options.params.page, Math.max(1, Math.ceil(database.items.length / size)))
      return { ...structuredClone(database), items: structuredClone(database.items.slice((page - 1) * size, page * size)),
        total: database.items.length, page, page_size: size }
    },
    async post(path, body) { calls.push({ method: 'post', path, body }); database.items.push({ id: 'one', ...body }) },
    async put(path, body) {
      calls.push({ method: 'put', path, body })
      if (path.includes('/bindings/')) {
        const scene = decodeURIComponent(path.split('/').at(-1))
        if (body.prompt_id) database.bindings[scene] = body.prompt_id
        else delete database.bindings[scene]
      } else database.items = database.items.map(item => ({ ...item, ...body }))
    },
    async delete(path) { calls.push({ method: 'delete', path }); database.items = []; database.bindings = {} },
  }
  const module = await loadComposable('useAiPrompts.js')
  const result = module.exports.useAiPrompts(api)
  await module.mount()
  return { ...result, calls, api, database, close: module.close }
}

test('new templates have blank fields and create/edit use the actual scene and content', async t => {
  const view = await prompts(); t.after(view.close)
  view.edit()
  assert.deepEqual(JSON.parse(JSON.stringify(view.state.form)), { name: '', scene: '', content: '' })
  assert.equal(await view.save(), false)
  assert.equal(view.calls.length, 0)
  view.state.form = { name: ' 简历精简 ', scene: 'resume_summary', content: ' 保留时间和岗位 ' }
  assert.equal(await view.save(), true)
  assert.deepEqual(JSON.parse(JSON.stringify(view.calls[0])), { method: 'post', path: '/desktop/ai-prompts',
    body: { name: '简历精简', scene: 'resume_summary', content: '保留时间和岗位' } })
  assert.equal(view.state.items[0].content, '保留时间和岗位')
  view.edit(view.state.items[0]); view.state.form.content = '保留项目成果'
  await view.save()
  assert.equal(view.calls.at(-1).method, 'put')
  assert.equal(view.calls.at(-1).path, '/desktop/ai-prompts/one')
  assert.equal(view.state.items[0].content, '保留项目成果')
})

test('scene selection and deletion use the corresponding template without changing detection settings', async t => {
  const view = await prompts(); t.after(view.close)
  view.edit(); view.state.form = { name: '自定义', scene: '其他场景', content: '要求' }; await view.save()
  const item = view.state.items[0]
  assert.equal(view.scenes.value['其他场景'], '其他场景')
  await view.bind(item)
  assert.equal(view.state.bindings['其他场景'], 'one')
  assert.equal(view.calls.at(-1).path, '/desktop/ai-prompts/bindings/' + encodeURIComponent('其他场景'))
  const second = { ...item, id: 'two', name: '另一套提示词' }
  view.database.items.push(second)
  await view.bind(second)
  assert.equal(view.state.bindings['其他场景'], 'two')
  assert.equal(view.calls.at(-1).body.prompt_id, 'two')
  assert.ok(view.calls.every(call => call.path.startsWith('/desktop/ai-prompts')))
  await view.remove(item)
  assert.equal(view.calls.at(-1).path, '/desktop/ai-prompts/one')
  assert.equal(view.state.items.length, 0)
})

test('selecting the current prompt cannot clear the binding or turn off detection', async t => {
  const view = await prompts(); t.after(view.close)
  const item = { id: 'active', name: '保险行业研判', scene: 'insurance_opinion', content: '按原文判断' }
  view.database.items = [item]; view.database.bindings = { insurance_opinion: item.id }
  await view.load()
  await view.bind(item)
  assert.equal(view.state.bindings.insurance_opinion, 'active')
  assert.equal(view.calls.length, 0)
})

test('failed saves retain the form and prevent overlapping writes', async t => {
  const view = await prompts(); t.after(view.close)
  view.edit(); view.state.form = { name: '保留', scene: 'person_match', content: '未保存内容' }
  let fail
  view.api.post = () => new Promise((_, reject) => { fail = reject })
  const first = view.save()
  assert.equal(await view.save(), false)
  fail(new Error('disk failure'))
  assert.equal(await first, false)
  assert.equal(view.state.open, true)
  assert.equal(view.state.form.content, '未保存内容')
  assert.equal(view.state.saving, false)
  assert.ok(view.state.error)
})

test('read, binding and deletion failures do not report a saved configuration', async t => {
  const view = await prompts(); t.after(view.close)
  view.api.get = async () => { throw new Error('corrupt') }
  await view.load(); assert.ok(view.state.error); assert.equal(view.state.loading, false)
  view.api.put = async () => { throw new Error('failed') }
  await view.bind({ id: 'one', scene: 'resume_summary' }, true)
  assert.ok(view.state.error); assert.equal(view.state.saving, false)
  view.api.delete = async () => { throw new Error('failed') }
  await view.remove({ id: 'one' })
  assert.ok(view.state.error); assert.equal(view.state.saving, false)
})

test('prompt paging preserves scene bindings and deleting the last page falls back', async t => {
  const view = await prompts(); t.after(view.close)
  view.database.items = Array.from({ length: 6 }, (_, id) => ({ id: String(id), name: `提示词${id}`, scene: 'resume_summary', content: '要求' }))
  view.database.bindings = { resume_summary: '0' }
  await view.load(); assert.equal(view.state.items.length, 5)
  await view.pagination.go(2)
  assert.equal(view.state.items[0].id, '5')
  assert.equal(view.state.bindings.resume_summary, '0')
  view.api.delete = async () => { view.database.items.pop() }
  await view.remove(view.state.items[0])
  assert.equal(view.pagination.state.page, 1)
  assert.equal(view.pagination.state.total, 5)
  assert.equal(view.state.items[0].content, '要求')
})
