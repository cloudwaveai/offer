import test from 'node:test'
import assert from 'node:assert/strict'
import { createOALogin } from '../src/api/oaLogin.js'

test('OA login consumes only a successful identity result and cancels late responses', async () => {
  let timer, finish, authenticated = 0, busy
  const api = { post: async () => ({ state: 'state-1', url: 'https://accounts.feishu.cn/auth' }),
    get: () => new Promise(resolve => { finish = resolve }), delete: async () => {} }
  const login = createOALogin({ api, open() {}, setBusy: v => { busy = v }, setError() {},
    authenticated: () => { authenticated++ }, schedule: cb => { timer = cb; return 1 }, unschedule() {} })
  await login.start(); assert.equal(busy, true)
  const waiting = timer(); login.cancel(); finish({ status: 'ok', token: 'late-token' }); await waiting
  assert.equal(authenticated, 0); assert.equal(busy, false)
  await login.start(); const success = timer(); finish({ status: 'ok', token: 'valid-token', user: { id: 1 } }); await success
  assert.equal(authenticated, 1); assert.equal(busy, false)
})

test('OA pending flow stops at its deadline without another request', async () => {
  let now = 0, timer, reads = 0, error
  const api = { post: async () => ({ state: 'state-2', url: 'https://accounts.feishu.cn/auth' }),
    get: async () => { reads++; return { status: 'pending' } }, delete: async () => {} }
  const login = createOALogin({ api, open() {}, setBusy() {}, setError: v => { error = v }, authenticated() {},
    now: () => now, schedule: cb => { timer = cb; return 1 }, unschedule() {} })
  await login.start(); now = 180001; await timer()
  assert.equal(reads, 0); assert.match(error, /超时/)
})
