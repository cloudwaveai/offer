import test from 'node:test'
import assert from 'node:assert/strict'
import { nextTick } from 'vue'
import { loadPage,flush } from './helpers/load-page.mjs'

test('new result and related-search pages reset the actual table viewport after data arrives',async t=>{
  const page=await loadPage('views/MediaData.vue',{api:{async get(_path,{params}){
    return {items:[{id:params.page}],page:params.page,total:30}
  }}});t.after(page.close)
  const calls=[];if(page.bindings.dataTable)page.bindings.dataTable.value={setScrollTop:value=>calls.push(value),clearSelection(){},toggleRowSelection(){}}
  await page.bindings.changePage(2);await nextTick();await flush()
  assert.equal(page.bindings.state.page,2);assert.deepEqual(calls,[0])
  page.bindings.state.view='related-searches';await nextTick();await flush();await nextTick()
  assert.equal(page.bindings.state.page,1);assert.deepEqual(calls,[0,0])
})
