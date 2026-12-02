import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import * as Vue from 'vue'
import { renderToString } from '@vue/server-renderer'
import { parse,compileScript,compileTemplate } from '@vue/compiler-sfc'
import { loadPage } from './helpers/load-page.mjs'

// Render the real template without a browser. Table/drawer internals are outside
// this toolbar contract; existing tests cover their data and image behavior.
async function renderToolbar(platform) {
  const page=await loadPage('views/MediaData.vue',{route:Vue.reactive({path:'/opinion/'+platform,query:{}}),
    api:{async get(){return {items:[],total:0,page:1}}}})
  const source=await fs.readFile(new URL('../src/views/MediaData.vue',import.meta.url),'utf8')
  const descriptor=parse(source).descriptor,script=compileScript(descriptor,{id:'toolbar-test'})
  const template=compileTemplate({source:descriptor.template.content,filename:'MediaData.vue',id:'toolbar-test',
    compilerOptions:{bindingMetadata:script.bindings}})
  const context=vm.createContext({})
  const module=new vm.SourceTextModule(template.code,{context})
  await module.link(()=>new vm.SyntheticModule(Object.keys(Vue),function(){
    for(const [key,value] of Object.entries(Vue))this.setExport(key,value)
  },{context}));await module.evaluate()
  page.bindings.CollectionKeywordFilter.render=()=>Vue.h('select',{'aria-label':'采集关键词'})
  const app=Vue.createSSRApp({render:()=>module.namespace.render({},[],{},Vue.proxyRefs(page.bindings),{},{})})
  const wrapper=tag=>({setup(_props,{slots,attrs}){return ()=>Vue.h(tag,attrs,slots.default?.())}})
  for(const [name,tag] of Object.entries({'el-form':'form','el-form-item':'div','el-button':'button','el-checkbox':'label',
    'el-radio-group':'div','el-radio-button':'button','el-tag':'span'}))app.component(name,wrapper(tag))
  app.component('el-input',{setup(_props,{attrs}){return ()=>Vue.h('input',attrs)}})
  for(const name of ['el-table','el-table-column','el-descriptions','el-descriptions-item','el-drawer','el-pagination','el-alert'])app.component(name,()=>null)
  app.directive('loading',{})
  try{return await renderToString(app)}finally{page.close()}
}

test('all four data pages have one toolbar for keyword, search and refresh without CSV or duplicate switches',async()=>{
  for(const platform of ['baidu','weibo','douyin','toutiao']) {
    const html=await renderToolbar(platform)
    assert.ok(!html.includes('导出 CSV'),platform)
    assert.ok(!html.includes('包含相似内容') && !html.includes('包含已合并记录'),platform)
    const forms=[...html.matchAll(/<form\b[^>]*>([\s\S]*?)<\/form>/g)].map(match=>match[1])
    assert.ok(forms.some(form=>form.includes('采集关键词') && form.includes('搜索内容或作者') && form.includes('刷新')),platform)
  }
})
