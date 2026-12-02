import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createMediaLoader } from '../src/api/mediaLoader.js'
import { mapConcurrent } from '../src/api/parallel.js'

test('Baidu related searches keep their own cache and task filter',async()=>{
  const calls=[]
  const api={async get(path,config){calls.push([path,config]);return path.endsWith('sources')?{items:[{platform:'baidu',active_tasks:0}]}:{items:[],total:0}}}
  const loader=createMediaLoader(api,()=>0)
  await loader.load('baidu','related-searches',{task_id:12,page:1,page_size:20},{})
  assert.equal(calls.at(-1)[0],'/desktop/media/related-searches')
  assert.equal(calls.at(-1)[1].params.task_id,12)
  await loader.load('baidu','related-searches',{task_id:12,page:1,page_size:20},{})
  assert.equal(calls.filter(([p])=>p.endsWith('related-searches')).length,1)
  await loader.load('baidu','related-searches',{task_id:13,page:1,page_size:20},{})
  assert.equal(calls.at(-1)[1].params.task_id,13)
})

test('idle media screen makes 13 requests per minute instead of refetching all four resources 48 times', async () => {
  let now = 0
  const calls = []
  const api = { async get(path) {
    calls.push(path)
    return path.endsWith('sources') ? { items: [{ platform: 'weibo', active_tasks: 0 }] } : { items: [] }
  } }
  const loader = createMediaLoader(api, () => now)
  for (now = 0; now < 60000; now += 5000) await loader.load('weibo', 'posts', { page: 1 }, {})
  assert.equal(calls.length, 13)
  assert.equal(calls.filter(path => path.endsWith('posts')).length, 1)
  assert.ok(!calls.some(path => /tasks|plans/.test(path)))
  await loader.load('weibo', 'plans', {}, {})
  assert.equal(calls.at(-1), '/desktop/media/plans')
})

test('filter changes, explicit refresh and task completion invalidate cached results promptly', async () => {
  let active = 1, reads = 0
  const api = { async get(path) {
    return path.endsWith('sources') ? { items: [{ platform: 'weibo', active_tasks: active }] } : { items: [++reads] }
  } }
  const loader = createMediaLoader(api, () => 0)
  await loader.load('weibo', 'posts', { page: 1 }, {})
  await loader.load('weibo', 'posts', { page: 1 }, {})
  assert.equal(reads, 1)
  active = 0
  await loader.load('weibo', 'posts', { page: 1 }, {})
  assert.equal(reads, 2)
  await loader.load('weibo', 'posts', { page: 2 }, {})
  assert.equal(reads, 3)
  loader.invalidate()
  await loader.load('weibo', 'posts', { page: 2 }, {})
  assert.equal(reads, 4)
})

test('a late response from before invalidation cannot repopulate the cache', async () => {
  let finish, reads = 0
  const api = { async get(path) {
    if (path.endsWith('sources')) return { items: [{ platform: 'weibo' }] }
    if (++reads === 1) return new Promise(resolve => { finish = resolve })
    return { items: ['fresh'] }
  } }
  const loader = createMediaLoader(api, () => 0)
  const previous = loader.load('weibo', 'posts', {}, {})
  await new Promise(resolve => setImmediate(resolve))
  loader.invalidate()
  await loader.load('weibo', 'posts', {}, {})
  finish({ items: ['stale'] }); await previous
  assert.deepEqual((await loader.load('weibo', 'posts', {}, {})).data.items, ['fresh'])
  assert.equal(reads, 2)
})

test('company categories load with bounded concurrency while preserving original category priority', async () => {
  let active = 0, maximum = 0
  const result = await mapConcurrent([0, 1, 2, 3, 4, 5], 3, async value => {
    maximum = Math.max(maximum, ++active)
    await new Promise(resolve => setTimeout(resolve, value % 2 ? 1 : 5))
    active--; return value*2
  })
  assert.equal(maximum, 3)
  assert.deepEqual(result, [0, 2, 4, 6, 8, 10])
})

test('switching companies cancels unscheduled categories', async () => {
  const controller = new AbortController(), calls = []
  await assert.rejects(mapConcurrent([0, 1, 2, 3, 4], 2, async value => {
    calls.push(value); controller.abort(); return value
  }, { signal: controller.signal }), { name: 'AbortError' })
  assert.deepEqual(calls, [0])
})
