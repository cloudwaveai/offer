import test from 'node:test'
import assert from 'node:assert/strict'
import { collectionOptions, defaultMediaOptions } from '../src/mediaOptions.js'

test('Baidu creates page-only requests and converts legacy plans without changing them',()=>{
  assert.deepEqual(defaultMediaOptions('baidu'),{max_pages:1,strict_entity:false,aliases:[]})
  const legacy={max_items:1,max_scrolls:2,strict_entity:true,aliases:['别名'],sort:0}
  assert.deepEqual(collectionOptions('baidu',legacy),{max_pages:3,strict_entity:true,aliases:['别名']})
  assert.equal(legacy.max_items,1);assert.equal(legacy.max_scrolls,2)
  assert.deepEqual(collectionOptions('baidu',{max_pages:4,max_items:1,max_scrolls:0}),{max_pages:4,strict_entity:false,aliases:[]})
})

test('Other platforms retain their row and scroll limits',()=>{
  const defaults=defaultMediaOptions('weibo')
  assert.equal(defaults.max_items,40);assert.equal(defaults.max_scrolls,2)
  assert.deepEqual(collectionOptions('weibo',defaults),defaults)
})
