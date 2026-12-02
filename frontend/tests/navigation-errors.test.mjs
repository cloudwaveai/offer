import test from 'node:test'
import assert from 'node:assert/strict'
import { installNavigationErrors, reloadNavigation } from '../src/api/navigationErrors.js'

test('failed lazy navigation offers the failed route without reloading the app automatically', () => {
  let fail, finish
  const state = { target: '', message: '' }
  installNavigationErrors({ onError: cb => { fail = cb }, afterEach: cb => { finish = cb } }, state)
  fail(new Error('Failed to fetch dynamically imported module'), { fullPath: '/boss/data?q=existing' })
  assert.equal(state.target, '/boss/data?q=existing')
  assert.equal(state.message, '页面加载失败，请重新加载界面')
  finish({}, {}, new Error('cancelled'))
  assert.ok(state.message)
  const visits = []
  reloadNavigation(state, { replace: path => visits.push(path) })
  assert.deepEqual(visits, ['/boss/data?q=existing'])
  finish({}, {}, undefined)
  assert.equal(state.message, '')
})

test('reload is restricted to local application routes', () => {
  const visits = []
  for (const target of ['https://example.com', '//example.com', '', 'javascript:alert(1)', '/\\example.com', '/\n/example.com']) {
    reloadNavigation({ target }, { replace: path => visits.push(path) })
  }
  assert.deepEqual(visits, ['/', '/', '/', '/', '/', '/'])
})
