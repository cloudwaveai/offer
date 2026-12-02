import test from 'node:test'
import assert from 'node:assert/strict'
import { loadComposable } from './helpers/load-composable.mjs'

async function models() {
  const calls = []
  const database = Array.from({ length: 6 }, (_, id) => ({ id: String(id), name: `配置${id}`, model: `model${id}`,
    protocol: 'anthropic', base_url: 'https://ai.example/v1', max_tokens: 8192, timeout: 120,
    enabled: true, key_set: true, ready: true, is_active: id === 0 }))
  const api = {
    async get(path, options) {
      calls.push({ method: 'get', path, params: options.params })
      const size = options.params.page_size
      const page = Math.min(options.params.page, Math.max(1, Math.ceil(database.length / size)))
      return { items: structuredClone(database.slice((page - 1) * size, page * size)), total: database.length, page }
    },
    async post(path, body) {
      calls.push({ method: 'post', path, body })
      if (path.endsWith('/activate')) {
        for (const row of database) row.is_active = row.id === path.split('/').at(-2)
      } else database.push({ id: 'created', ...body, key_set: !!body.api_key, api_key: undefined })
    },
    async put(path, body) { calls.push({ method: 'put', path, body }); Object.assign(database.find(row => row.id === path.split('/').at(-1)), body) },
    async delete(path) { calls.push({ method: 'delete', path }); database.splice(database.findIndex(row => row.id === path.split('/').at(-1)), 1) },
  }
  const module = await loadComposable('useAiModels.js')
  const view = module.exports.useAiModels(api)
  await module.mount()
  return { ...view, fields: module.exports.MODEL_FIELDS, calls, api, database, close: module.close }
}

test('model paging loads bounded rows and deleting the last row goes to the last available page', async t => {
  const view = await models(); t.after(view.close)
  assert.equal(view.state.items.length, 5)
  await view.pagination.go(2)
  assert.equal(view.state.items[0].id, '5')
  await view.remove(view.state.items[0])
  assert.equal(view.pagination.state.page, 1)
  assert.equal(view.pagination.state.total, 5)
  await view.pagination.onSize(10)
  assert.deepEqual(JSON.parse(JSON.stringify(view.calls.at(-1).params)), { page: 1, page_size: 10 })
})

test('new model inputs are blank, protocols and presets match the requested options, and unrelated settings are never written', async t => {
  const view = await models(); t.after(view.close)
  view.edit()
  for (const key of ['name', 'model', 'base_url', 'api_key', 'max_tokens', 'timeout']) assert.equal(view.state.form[key], '')
  assert.deepEqual(Array.from(view.fields.find(field => field.key === 'protocol').options, row => row.label), ['OpenAI', 'Anthropic'])
  assert.deepEqual(Array.from(view.fields.find(field => field.key === 'max_tokens').options, row => [row.label, row.value]),
    [['128K', '128000'], ['256K', '256000'], ['512K', '512000'], ['1M', '1000000']])
  assert.equal(await view.save(), false)
  Object.assign(view.state.form, { name: '新配置', model: 'my-model', base_url: 'https://new.example', api_key: 'fixture' })
  for (const value of ['128000', '256000', '512000', '1000000', '16384', '']) {
    view.state.form.max_tokens = value
    assert.equal(await view.save(), true)
    const write = view.calls.filter(call => call.method === 'post').at(-1)
    assert.equal(write.path, '/desktop/ai-models')
    assert.equal(write.body.max_tokens, value ? Number(value) : null)
    assert.deepEqual(Object.keys(write.body).sort(), ['api_key', 'base_url', 'clear_key', 'enabled', 'max_tokens', 'model', 'name', 'protocol', 'timeout'])
  }
})

test('editing keeps saved values separate, leaves key blank, and switching selects the clicked model', async t => {
  const view = await models(); t.after(view.close)
  const original = view.state.items[0]
  view.edit(original); view.state.form.model = 'unsaved'; view.state.open = false
  assert.equal(original.model, 'model0')
  view.edit(original)
  assert.equal(view.state.form.model, 'model0')
  assert.equal(view.state.form.api_key, '')
  assert.equal(view.state.form.max_tokens, '8192')
  assert.equal(view.state.keySet, true)
  view.state.form.model = 'updated-model'
  assert.equal(await view.save(), true)
  assert.equal(view.state.items[0].model, 'updated-model')
  assert.equal(view.state.open, false)
  await view.activate(view.state.items[1])
  assert.equal(view.state.items[1].is_active, true)
  assert.equal(view.state.items[0].is_active, false)
  assert.equal(view.calls.find(call => call.path.endsWith('/activate')).path, '/desktop/ai-models/1/activate')
})

test('invalid numeric input and failed writes keep drafts and block overlapping mutations', async t => {
  const view = await models(); t.after(view.close)
  view.edit(view.state.items[0]); view.state.form.max_tokens = '128K'
  assert.equal(await view.save(), false)
  view.state.form.max_tokens = '512000'; view.state.form.model = 'keep-draft'
  let fail
  view.api.put = () => new Promise((_, reject) => { fail = reject })
  const saving = view.save()
  assert.equal(await view.save(), false)
  const before = view.calls.length
  await view.remove(view.state.items[0]); await view.activate(view.state.items[1]); view.edit()
  assert.equal(view.calls.length, before)
  fail(new Error('disk failed'))
  assert.equal(await saving, false)
  assert.equal(view.state.open, true)
  assert.equal(view.state.form.model, 'keep-draft')
  assert.equal(view.state.items[0].model, 'model0')
  assert.equal(view.state.saving, false)
})

test('read, activation and delete failures report errors without applying fabricated data', async t => {
  const view = await models(); t.after(view.close)
  view.api.post = async () => { throw new Error('failed') }
  await view.activate(view.state.items[1]); assert.equal(view.state.items[0].is_active, true); assert.ok(view.state.error)
  view.api.delete = async () => { throw new Error('failed') }
  await view.remove(view.state.items[0]); assert.equal(view.state.items.length, 5); assert.ok(view.state.error)
  view.api.get = async () => { throw new Error('failed') }
  await view.load(); assert.equal(view.state.items.length, 0); assert.equal(view.state.loading, false); assert.ok(view.state.error)
})

test('DeepSeek official shortcut starts an isolated draft without changing or copying the active model', async t => {
  const view = await models(); t.after(view.close)
  const before = JSON.stringify(view.database), calls = view.calls.length
  view.edit(view.state.items[0]); view.state.form.api_key = 'unsaved-secret'
  view.addDeepSeek()
  assert.equal(view.state.editing, null)
  assert.equal(view.state.keySet, false)
  assert.equal(view.state.form.name, 'DeepSeek官方')
  assert.equal(view.state.form.protocol, 'openai')
  assert.equal(view.state.form.base_url, 'https://api.deepseek.com')
  assert.equal(view.state.form.model, 'deepseek-flash')
  assert.equal(view.state.form.api_key, '')
  assert.equal(view.state.form.max_tokens, '')
  assert.equal(view.calls.length, calls)
  assert.equal(JSON.stringify(view.database), before)
  view.state.saving = true; view.state.form.name = 'saving'
  view.addDeepSeek(); assert.equal(view.state.form.name, 'saving')
})

test('official DeepSeek model choices and output cap follow the provider without affecting other endpoints', async t => {
  const view = await models(); t.after(view.close)
  view.addDeepSeek()
  assert.deepEqual(Array.from(view.fieldsForForm.value.find(f => f.key === 'model').options, row => row.value), ['deepseek-flash', 'deepseek-v4-pro'])
  assert.deepEqual(Array.from(view.fieldsForForm.value.find(f => f.key === 'max_tokens').options, row => row.value), ['128000', '256000', '393216'])
  const calls = view.calls.length
  view.state.form.max_tokens = '512000'
  assert.equal(await view.save(), false)
  assert.match(view.state.error, /393216/)
  assert.equal(view.calls.length, calls)
  view.state.form.max_tokens = '393216'
  assert.equal(await view.save(), true)
  assert.equal(view.calls.findLast(call => call.method === 'post').body.max_tokens, 393216)
  view.state.form.base_url = 'https://api.deepseek.com.gateway.example/v1'
  assert.equal(view.fieldsForForm.value.find(f => f.key === 'model').options, undefined)
  view.state.form.max_tokens = '1000000'
  assert.equal(await view.save(), true)
  view.edit()
  assert.equal(view.state.form.model, '')
})
