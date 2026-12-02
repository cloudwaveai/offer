import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRoutePrefetch } from '../src/api/routePrefetch.js'

test('hover and keyboard focus share a single route-module load before navigation', async () => {
  let finish, loads = 0
  const prefetch = createRoutePrefetch([{ path: '/people', component: () => {
    loads++; return new Promise(resolve => { finish = resolve })
  } }])
  const hover = prefetch('/people'), focus = prefetch('/people')
  await Promise.resolve()
  assert.equal(loads, 1)
  finish({ default: {} })
  assert.deepEqual(await Promise.all([hover, focus]), [true, true])
  assert.equal(await prefetch('/people'), true)
  assert.equal(loads, 1)
})

test('a module failure can be retried and does not prevent another page from loading', async () => {
  let loads = 0
  const prefetch = createRoutePrefetch([
    { path: '/people', component: async () => { if (++loads === 1) throw new Error('offline'); return {} } },
    { path: '/jobs', component: async () => ({}) },
  ])
  assert.equal(await prefetch('/people'), false)
  assert.equal(await prefetch('/jobs'), true)
  assert.equal(await prefetch('/people'), true)
  assert.equal(loads, 2)
  assert.equal(await prefetch('/missing'), false)
})
