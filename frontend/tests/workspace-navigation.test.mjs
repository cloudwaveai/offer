import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import { createRoutePrefetch } from '../src/api/routePrefetch.js'
import { parse, compileScript } from '@vue/compiler-sfc'
import { computed, reactive } from 'vue'

async function navigation(desktop = true) {
  const context = vm.createContext({ window: { __offerDesktop: desktop } })
  const prefetch = new vm.SyntheticModule(['createRoutePrefetch'], function () {
    this.setExport('createRoutePrefetch', createRoutePrefetch)
  }, { context })
  const nav = new vm.SourceTextModule(await fs.readFile(new URL('../src/nav.js', import.meta.url), 'utf8'), { context })
  await nav.link(() => prefetch)
  await nav.evaluate()
  return nav.namespace
}

test('the existing data workspaces and the new opinion workspace retain sidebar order', async () => {
  const nav = await navigation()
  const groups = nav.workspaceGroups || []
  assert.equal(groups.length, 3)
  assert.deepEqual(Array.from(groups, group => [group.label, Array.from(group.pages, page => page.label)]), [
    ['人才管理', ['候选人', '人员', '简历匹配']],
    ['企业监控', ['关注企业', '岗位', '变动文档']],
    ['舆情数据', ['抖音', '微博', '今日头条', '百度搜索']],
  ])
})

test('original routes remain registered and each child path highlights its workspace',async()=>{
  const nav=await navigation()
  const expected=[['data','/boss/data'],['people','/resume/people'],['inbox','/resume/inbox'],
    ['watch','/company/watch'],['jobs','/company/jobs'],['docs','/company/docs']]
  for(const [key,path] of expected){
    const page=nav.leafRoutes().find(page=>page.key===key)
    assert.equal(page.path,path)
    const group=nav.workspaceForPath(path)
    assert.equal(group.key,['data','people','inbox'].includes(key)?'talent':'company')
    assert.equal(group.pages.find(item=>item.path===path),page)
    assert.equal(nav.workspaceForPath(path+'/'),group)
  }
  for(const path of ['/collect','/settings','/media/baidu','/login'])assert.equal(nav.workspaceForPath(path),null)
  assert.equal(nav.defaultPath,'/collect')
  assert.deepEqual(Array.from(nav.workspaceGroups,group=>group.path),['/boss/data','/company/watch','/opinion/douyin'])
})

test('standalone web navigation uses the same two workspaces without desktop-only routes',async()=>{
  const nav=await navigation(false)
  assert.equal(nav.workspaceGroups.length,2)
  assert.ok(!nav.leafRoutes().some(route=>route.path.startsWith('/media/') || route.path==='/settings'))
  assert.equal(nav.workspaceForPath('/resume/inbox').key,'talent')
})

test('reselecting a workspace keeps its child page, company filters and hash',async()=>{
  const nav=await navigation()
  const company=nav.workspaceGroups.find(group=>group.key==='company')
  const route={path:'/company/jobs',fullPath:'/company/jobs?brand_id=existing&position_lv1=100000#details'}
  assert.equal(nav.workspaceDestination(company,route),route.fullPath)
  assert.equal(nav.workspaceDestination(company,{path:'/company/docs'}),'/company/docs')
  assert.equal(nav.workspaceDestination(nav.workspaceGroups[0],route),'/boss/data')
  assert.equal(nav.workspaceDestination(company,{path:'/collect'}),'/company/watch')
})

test('workspace tabs follow the existing deep link and only navigate when a tab is selected',async()=>{
  const route=reactive({path:'/company/jobs',query:{brand_id:'existing-company',position_lv1:'100000'}})
  const pushes=[]
  const nav=await navigation()
  const context=vm.createContext({})
  const imports={
    vue:{computed},
    'vue-router':{useRoute:()=>route,useRouter:()=>({push:location=>pushes.push(location)})},
    '../nav':{workspaceForPath:nav.workspaceForPath,prefetchRoute:nav.prefetchRoute},
  }
  const source=await fs.readFile(new URL('../src/components/WorkspaceTabs.vue',import.meta.url),'utf8')
  const compiled=compileScript(parse(source).descriptor,{id:'workspace-tabs-test'}).content
  const module=new vm.SourceTextModule(compiled,{context})
  await module.link(specifier=>{
    const values=imports[specifier]
    return new vm.SyntheticModule(Object.keys(values),function(){
      for(const [key,value] of Object.entries(values))this.setExport(key,value)
    },{context})
  })
  await module.evaluate()
  const bindings=module.namespace.default.setup({}, {expose(){}})
  assert.equal(bindings.active.value,'/company/jobs')
  assert.equal(bindings.group.value.key,'company')
  assert.deepEqual(pushes,[])
  assert.deepEqual(route.query,{brand_id:'existing-company',position_lv1:'100000'})
  bindings.active.value='/company/jobs'
  assert.deepEqual(pushes,[],'Selecting the current tab must retain filters without a redundant route push')
  bindings.active.value='/company/docs'
  assert.equal(pushes.length,1)
  assert.equal(pushes[0].path,'/company/docs')
  route.path='/resume/inbox'
  assert.equal(bindings.active.value,'/resume/inbox')
  assert.equal(bindings.group.value.key,'talent')
  route.path='/collect'
  assert.equal(bindings.group.value,null)
  bindings.active.value='/company/watch'
  assert.equal(pushes.length,1,'A stale tab change must not navigate after its group has disappeared')
})


test('opinion data routes reuse one view and identify each platform without replacing collection routes', async()=>{
  const nav=await navigation()
  const group=nav.workspaceGroups.find(group=>group.key==='opinion')
  assert.ok(group,'The sidebar needs a dedicated opinion data workspace')
  for(const platform of ['douyin','weibo','toutiao','baidu']){
    const path='/opinion/'+platform
    assert.equal(nav.workspaceForPath(path).key,'opinion')
    assert.ok(nav.leafRoutes().some(page=>page.path===path))
    assert.ok(nav.leafRoutes().some(page=>page.path==='/media/'+platform),'Original collection route remains available')
  }
  const route={path:'/opinion/baidu',fullPath:'/opinion/baidu?task_id=42#record'}
  assert.equal(nav.workspaceDestination(group,route),route.fullPath)
  assert.equal(nav.workspaceGroups.at(-1).key,'opinion')
  assert.equal(nav.navTree.at(-1).key,'desktop','Settings follows opinion data')
})
