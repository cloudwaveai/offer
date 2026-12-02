import test from 'node:test'
import assert from 'node:assert/strict'
import { reactive,nextTick } from 'vue'
import { loadPage,flush,deferred } from './helpers/load-page.mjs'

test('keyword choices use the current platform local API and selection/clear emit the exact source keyword',async t=>{
  const calls=[],events=[],props=reactive({platform:'baidu',modelValue:''})
  const page=await loadPage('components/CollectionKeywordFilter.vue',{props,emit:(...args)=>events.push(args),
    api:{async get(path,config){calls.push({path,...config});return {items:[{keyword:'环平保险'},{keyword:'叮咚保险'}]}}}});t.after(page.close)
  assert.equal(calls.length,0)
  await page.bindings.loadKeywords(' 保险 ')
  assert.equal(calls[0].path,'/desktop/media/keywords')
  assert.equal(calls[0].params.platform,'baidu');assert.equal(calls[0].params.q,'保险');assert.equal(calls[0].params.page_size,50)
  assert.equal(page.bindings.options.value[1].keyword,'叮咚保险')
  page.bindings.choose('环平保险');page.bindings.choose(undefined)
  assert.deepEqual(events,[['update:modelValue','环平保险'],['change','环平保险'],['update:modelValue',''],['change','']])
})

test('old platform responses are cancelled and cannot overwrite the new keyword list; failures remain visible',async t=>{
  const old=deferred(),props=reactive({platform:'baidu',modelValue:''});let request
  const page=await loadPage('components/CollectionKeywordFilter.vue',{props,api:{get(_path,config){request=config;return old.promise}}});t.after(page.close)
  const reading=page.bindings.loadKeywords();props.platform='weibo';await nextTick()
  assert.equal(request.signal.aborted,true)
  old.resolve({items:[{keyword:'过期词'}]});await reading;await flush()
  assert.equal(page.bindings.options.value.length,0);assert.equal(page.bindings.loading.value,false)
  const failed=await loadPage('components/CollectionKeywordFilter.vue',{props,api:{async get(){throw Error('offline')}}});t.after(failed.close)
  await failed.bindings.loadKeywords()
  assert.ok(failed.bindings.error.value);assert.equal(failed.bindings.options.value.length,0)
})

test('the collection workspace sends the keyword to result reads and resets both result pagers',async t=>{
  const calls=[]
  const page=await loadPage('views/MediaWorkspace.vue',{api:{async get(path,config={}){
    calls.push({path,params:config.params});return path.endsWith('/sources')?{items:[{platform:'baidu'}]}:{items:[],total:0,page:config.params?.page || 1}
  }}});t.after(page.close)
  const scrolls=[];page.bindings.workspaceRoot.value={closest:()=>({scrollTo:value=>scrolls.push(value)})}
  page.bindings.page.value=3;page.bindings.relatedPage.value=2
  page.bindings.collectionKeyword.value='环平保险';page.bindings.filterKeyword();await flush();await flush()
  assert.equal(page.bindings.page.value,1);assert.equal(page.bindings.relatedPage.value,1)
  assert.equal(scrolls[0].top,0)
  assert.equal(calls.filter(call=>call.path.endsWith('/posts')).at(-1).params.keyword,'环平保险')
  page.bindings.tab.value='related-searches';await nextTick();await flush();await flush()
  assert.equal(calls.filter(call=>call.path.endsWith('/related-searches')).at(-1).params.keyword,'环平保险')
  assert.equal(page.bindings.exportCsv,undefined)
  assert.ok(calls.every(call=>!call.path.endsWith('/export')))
})
