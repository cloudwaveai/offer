import test from 'node:test'
import assert from 'node:assert/strict'
import { ref, nextTick, effectScope } from 'vue'
import { loadComposable } from './helpers/load-composable.mjs'
const flush = () => new Promise(resolve => setImmediate(resolve))
const id = 'a'.repeat(64) + '.png'

async function fixture(t, api, media) {
  const loaded = await loadComposable('useSavedPostImages.js'), released = [], created = []
  const urls = { createObjectURL: blob => { created.push(blob); return 'blob:local-' + created.length }, revokeObjectURL: url => released.push(url) }
  const post = ref(17), images = ref(media), scope = effectScope()
  const result = scope.run(() => loaded.exports.useSavedPostImages(post, images, api, urls))
  t.after(() => { loaded.close(); scope.stop() })
  await flush()
  return { ...result, images, post, created, released, close: loaded.close }
}

test('pictures and saved video covers use local image blobs; video streams and remote URLs are never requested', async t => {
  const calls = []
  const view = await fixture(t, { async get(path, options) { calls.push({ path, options }); return 'local-bytes' } }, [
    { kind:'image', status:'saved', asset_id:id, urls:['https://wx1.sinaimg.cn/remote.png'] },
    { kind:'video_preview', status:'saved', asset_id:'b'.repeat(64)+'.jpg', stream_url:'https://outside.example/video.mp4' },
    { kind:'image', status:'not_received', urls:['https://outside.example/a.png'] },
    { kind:'video', status:'saved', source_url:'https://outside.example/video.mp4' },
  ])
  assert.equal(calls.length, 2)
  assert.equal(calls[0].path, '/desktop/media/posts/17/assets/' + id)
  assert.equal(calls[0].options.responseType, 'blob')
  assert.equal(calls[1].path, '/desktop/media/posts/17/assets/' + 'b'.repeat(64)+'.jpg')
  assert.ok(calls.every(call => call.path.startsWith('/desktop/media/posts/17/assets/')))
  assert.equal(view.state.items.length, 3)
  assert.equal(view.state.items[0].url, 'blob:local-1')
  assert.equal(view.state.items[1].url, 'blob:local-2')
  assert.equal(view.state.items[2].url, '')
})

test('closing or switching details revokes local URLs and ignores late responses', async t => {
  let finish
  const view = await fixture(t, { get: () => new Promise(resolve => { finish = resolve }) }, [{kind:'image',status:'saved',asset_id:id}])
  view.images.value=[]; await nextTick(); finish('late-bytes'); await flush()
  assert.equal(view.created.length,0)
  view.images.value=[{kind:'image',status:'saved',asset_id:id}]; await nextTick()
  finish('current-bytes'); await flush()
  assert.equal(view.state.items[0].url,'blob:local-1')
  view.close()
  assert.deepEqual(view.released,['blob:local-1'])
})

test('failed local images have a readable error and never fall back to their remote URLs', async t => {
  const calls=[]
  const view=await fixture(t,{async get(path){calls.push(path);throw Error('missing local file')}},[
    {kind:'image',status:'saved',asset_id:id,urls:['https://wx1.sinaimg.cn/a.png']},
    {kind:'image',status:'saved',asset_id:'../../settings.json'},
  ])
  assert.equal(calls.length,1)
  assert.equal(view.state.items[0].url,'')
  assert.match(view.state.error,/图片/)
  assert.equal(view.state.loading,false)
})
