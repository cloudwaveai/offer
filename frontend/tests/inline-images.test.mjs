import test from 'node:test'
import assert from 'node:assert/strict'
import { reactive, nextTick } from 'vue'
import { loadPage, flush } from './helpers/load-page.mjs'

test('inline thumbnail remains accessible when the first image is unavailable and uses the selected task', async t => {
  const calls=[], asset='a'.repeat(64)+'.png'
  const props=reactive({postId:17,taskId:12,compact:true,media:[
    {kind:'image',status:'not_received'}, {kind:'video_preview',status:'saved',asset_id:asset},
  ]})
  const page=await loadPage('components/SavedPostImages.vue',{props,api:{async get(path,config){calls.push({path,config});return new Blob(['local-image'])}}})
  t.after(page.close)
  assert.equal(page.bindings.visibleItems.value.length,1)
  assert.ok(page.bindings.visibleItems.value[0].url.startsWith('blob:'))
  assert.equal(page.bindings.visibleItems.value[0].asset_id,asset)
  assert.equal(calls[0].config.params.task_id,12)
  props.taskId=13;await nextTick();await flush()
  assert.equal(calls.at(-1).config.params.task_id,13)
  assert.equal(page.bindings.previews.value.length,1)
})

test('missing media distinguishes visibility, pending response, read errors and collection limits without claiming a cause for old records',async t=>{
  const page=await loadPage('components/SavedPostImages.vue',{props:{postId:17,media:[],compact:true}});t.after(page.close)
  assert.equal(page.bindings.unavailable({status:'not_received',reason:'not_visible'}),'本次未显示')
  assert.equal(page.bindings.unavailable({status:'not_received',reason:'receive_pending'}),'图片仍在加载')
  assert.equal(page.bindings.unavailable({status:'unavailable',reason:'body_unavailable'}),'响应读取失败')
  assert.equal(page.bindings.unavailable({status:'not_received',reason:'resource_limit'}),'图片数量达到上限')
  assert.equal(page.bindings.unavailable({status:'not_received'}),'本次未保存图片')
})
