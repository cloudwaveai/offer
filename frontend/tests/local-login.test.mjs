import { test } from 'node:test'
import assert from 'node:assert/strict'
import { loadPage } from './helpers/load-page.mjs'

test('local desktop login shows restart state without starting external OAuth', async () => {
  const calls = []
  const page = await loadPage('Login.vue', {
    api: { get: async path => {
      calls.push(path)
      assert.equal(path, '/desktop/auth/status')
      return { mode: 'local', feishu_ready: false }
    } },
    namedApi: { login() {}, setToken() {}, clearToken() {} },
  })
  try {
    assert.equal(page.bindings.localMode.value, true)
    assert.equal(page.bindings.oaError.value, '')
    assert.equal(page.bindings.oaReady.value, false)
    assert.deepEqual(calls, ['/desktop/auth/status'])
  } finally { page.close() }
})
