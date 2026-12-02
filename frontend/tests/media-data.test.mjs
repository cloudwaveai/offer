import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import { computed, effectScope, nextTick, reactive, ref, watch } from 'vue'
import { parse, compileScript } from '@vue/compiler-sfc'

const flush = () => new Promise(resolve => setImmediate(resolve))
async function dataView(api, initial = 'weibo', task = null) {
  const mounted = [], unmounted = [], timers = new Map()
  const document = new EventTarget(); document.hidden = false
  let timerId = 0
  const context = vm.createContext({ AbortController, AbortSignal, document, Promise,
    setTimeout: callback => { timers.set(++timerId, callback); return timerId },
    clearTimeout: id => timers.delete(id) })
  const vue = new vm.SyntheticModule(['computed', 'reactive', 'watch', 'onMounted', 'onBeforeUnmount'], function () {
    for (const [key, value] of Object.entries({ computed, reactive, watch,
      onMounted: cb => mounted.push(cb), onBeforeUnmount: cb => unmounted.push(cb) })) this.setExport(key, value)
  }, { context })
  const modules = new Map()
  async function load(name) {
    if (modules.has(name)) return modules.get(name)
    const code = await fs.readFile(new URL(`../src/composables/${name}.js`, import.meta.url), 'utf8')
    const module = new vm.SourceTextModule(code, { context,
      identifier: new URL(`../src/composables/${name}.js`, import.meta.url).href }); modules.set(name, module)
    await module.link(path => path === 'vue' ? vue : load(path.replace('./', '')))
    return module
  }
  const module = await load('useMediaData'); await module.evaluate()
  const platform = ref(initial), taskId = ref(task), scope = effectScope()
  const result = scope.run(() => module.namespace.useMediaData(platform, api, taskId))
  for (const cb of mounted) cb()
  await flush()
  return { ...result, platform, taskId, document, timers,
    close() { for (const cb of unmounted) cb(); scope.stop() } }
}

function fixtures() {
  const calls = []
  return { calls, api: {
    async get(path, config = {}) {
      calls.push({ path, ...config, params: { ...config.params } })
      if (config.responseType === 'blob') return 'csv-fixture'
      return { items: [{ id: 1, platform: config.params.platform, content: '保存的正文' }], total: 41, page: config.params.page }
    },
    async post() { throw new Error('Reading saved data must not operate the collector') },
  } }
}

test('each platform reads persisted records without reading source login state or starting collection', async t => {
  for (const platform of ['douyin', 'weibo', 'toutiao', 'baidu']) {
    const { api, calls } = fixtures(), view = await dataView(api, platform)
    t.after(() => view.close())
    assert.equal(view.state.rows[0].platform, platform)
    assert.equal(view.state.rows[0].content, '保存的正文')
    assert.equal(calls.length, 1)
    assert.equal(calls[0].path, '/desktop/media/posts')
    assert.equal(calls[0].params.page_size, 10)
    assert.equal(view.state.total, 41)
  }
})

test('search and pagination retain the task scope and always request deduplicated records', async t => {
  const { api, calls } = fixtures(), view = await dataView(api, 'weibo', 42)
  t.after(() => view.close())
  await view.changePage(3)
  assert.equal(calls.at(-1).params.page, 3)
  view.state.input = ' 半糖 '; await view.filter()
  assert.equal(view.state.page, 1)
  assert.equal(calls.at(-1).params.q, '半糖')
  view.state.duplicates = true
  await view.changeFilters(); await view.changeSize(50)
  const params = calls.at(-1).params
  assert.equal(calls.at(-1).path, '/desktop/media/posts')
  assert.ok(!('sentiment' in params))
  assert.deepEqual(params, { platform: 'weibo', task_id: 42, q: '半糖', include_duplicates: false, page: 1, page_size: 50 })
  assert.equal(view.state.pageSize, 50)
})

test('the original collection keyword filters independently of content search and resets paging',async t=>{
  const {api,calls}=fixtures(),view=await dataView(api,'baidu');t.after(view.close)
  await view.changePage(3);view.state.keyword='环平保险';await view.changeFilters()
  assert.equal(view.state.page,1);assert.equal(calls.at(-1).params.keyword,'环平保险')
  view.state.input='正文';await view.filter()
  assert.equal(calls.at(-1).params.keyword,'环平保险');assert.equal(calls.at(-1).params.q,'正文')
  view.state.view='related-searches';await nextTick();await flush()
  assert.equal(calls.at(-1).params.keyword,'环平保险')
  view.state.keyword='';await view.changeFilters();assert.equal(calls.at(-1).params.keyword,undefined)
})

test('recognition filter uses server pagination, preserves content filters and is absent from related searches', async t => {
  const { api, calls } = fixtures(), view = await dataView(api, 'baidu'); t.after(view.close)
  await view.changePage(3)
  view.state.recognition = 'unrecognized'; view.state.keyword = '保险'; await view.changeFilters()
  assert.equal(calls.at(-1).params.recognition, 'unrecognized')
  assert.equal(calls.at(-1).params.page, 1)
  await view.changePage(2); assert.equal(calls.at(-1).params.recognition, 'unrecognized')
  view.state.view = 'related-searches'; await nextTick(); await flush()
  assert.equal(calls.at(-1).params.recognition, undefined)
  view.platform.value = 'weibo'; await nextTick(); await flush()
  assert.equal(view.state.recognition, 'all')
})

test('Baidu related searches retain their own query and task scope without post-only filters', async t => {
  const { api, calls } = fixtures(), view = await dataView(api, 'baidu', 7)
  t.after(() => view.close())
  view.state.view = 'related-searches'; await nextTick(); await flush()
  assert.equal(calls.at(-1).path, '/desktop/media/related-searches')
  assert.equal(calls.at(-1).params.task_id, 7)
  assert.ok(!('sentiment' in calls.at(-1).params))
  assert.ok(!('include_duplicates' in calls.at(-1).params))
})

test('switching platforms clears the old data and ignores its late list and detail responses', async t => {
  let resolveList, resolveDetail
  const requests = []
  const api = { get(path, config) {
    requests.push({ path, ...config })
    if (path.endsWith('/9')) return new Promise(resolve => { resolveDetail = resolve })
    if (config.params.platform === 'weibo') return new Promise(resolve => { resolveList = resolve })
    return Promise.resolve({ items: [{ id: 2, platform: 'baidu' }], total: 1, page: 1 })
  } }
  const view = await dataView(api)
  t.after(() => view.close())
  const detail = view.showDetail({ id: 9 })
  view.platform.value = 'baidu'; await nextTick()
  assert.equal(view.state.rows.length, 0)
  assert.equal(requests[0].signal.aborted, true)
  resolveDetail({ id: 9, content: 'old platform detail' }); await detail
  resolveList({ items: [{ id: 1, platform: 'weibo' }], total: 1, page: 1 }); await flush(); await flush()
  assert.equal(view.state.rows[0].platform, 'baidu')
  assert.equal(view.state.detail, null)
  assert.equal(view.state.detailOpen, false)
})

test('failed filtered queries do not leave old rows under the new filter', async t => {
  const { api } = fixtures(), view = await dataView(api)
  t.after(() => view.close())
  api.get = async () => { throw new Error('offline') }
  view.state.input = 'new query'; await view.filter()
  assert.equal(view.state.rows.length, 0)
  assert.equal(view.state.loaded, false)
  assert.ok(view.state.error)
})

test('pagination reflects the clamped page returned when data has fewer pages', async t => {
  const { api } = fixtures(), view = await dataView(api)
  t.after(() => view.close())
  api.get = async () => ({ items: [], total: 0, page: 1 })
  await view.changePage(3)
  assert.equal(view.state.page, 1)
  assert.equal(view.state.total, 0)
})

test('detail returns saved full content; opening its source happens only on explicit action', async t => {
  const { api } = fixtures(), opened = [], view = await dataView(api)
  t.after(() => view.close())
  api.get = async () => ({ id: 8, content: '已保存的完整正文', source_url: 'https://example.com/post' })
  api.post = async path => { opened.push(path) }
  await view.openOriginal()
  assert.deepEqual(opened, [])
  await view.showDetail({ id: 8 })
  assert.equal(view.state.detail.content, '已保存的完整正文')
  assert.equal(view.state.detailLoading, false)
  assert.deepEqual(opened, [])
  await view.openOriginal()
  assert.deepEqual(opened, ['/desktop/media/posts/8/open'])
  api.get = async () => { throw new Error('record unavailable') }
  await view.showDetail({ id: 9 })
  assert.equal(view.state.detailOpen, false)
  assert.equal(view.state.detailLoading, false)
})

test('data workspaces no longer expose CSV downloads or request file blobs when refreshing', async t => {
  for(const platform of ['baidu','weibo','douyin','toutiao']) {
    const {api,calls}=fixtures(),view=await dataView(api,platform);t.after(view.close)
    assert.equal(view.exportData,undefined)
    await view.reload()
    assert.ok(calls.every(call=>!call.path.endsWith('/export') && call.responseType!=='blob'))
  }
})

test('data pages only refresh on user action and clean up on disposal', async () => {
  const { api, calls } = fixtures(), view = await dataView(api)
  assert.equal(view.timers.size, 0)
  view.document.hidden = true; view.document.dispatchEvent(new Event('visibilitychange'))
  await view.reload()
  assert.equal(calls.length, 1)
  assert.equal(view.timers.size, 0, 'Hidden views must not keep scheduling local queries')
  view.document.hidden = false; view.document.dispatchEvent(new Event('visibilitychange'))
  await flush()
  assert.equal(calls.length, 2, 'the explicit reload requested while hidden is completed on return')
  await view.reload()
  assert.equal(calls.length, 3)
  view.close()
  assert.equal(view.timers.size, 0)
})

test('Baidu hit history is loaded locally with paging and cleared when changing platform', async t => {
  const { api, calls } = fixtures()
  const original=api.get
  api.get=async (path,config={}) => {
    if(path==='/desktop/media/posts/1')return {id:1,platform:'baidu',dedup:{seen_count:25}}
    if(path.endsWith('/occurrences')){
      calls.push({path,params:config.params})
      return {items:[{id:21,keyword:'保险',content:'当时摘要',position:3}],total:25,page:config.params.page}
    }
    return original(path,config)
  }
  const view=await dataView(api,'baidu');t.after(view.close)
  await view.showDetail({id:1});await view.loadOccurrences(2)
  assert.equal(view.state.hits[0].keyword,'保险');assert.equal(view.state.hits[0].content,'当时摘要')
  assert.equal(view.state.hitsPage,2);assert.equal(view.state.hitsTotal,25)
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))),{path:'/desktop/media/posts/1/occurrences',params:{page:2,page_size:10}})
  view.platform.value='weibo';await nextTick();await flush()
  assert.equal(view.state.hits.length,0);assert.equal(view.state.hitsLoaded,false)
})

test('a delayed old hit query cannot overwrite another article and failed reads can retry', async t => {
  const {api}=fixtures(),view=await dataView(api,'baidu');t.after(view.close)
  view.state.detail={id:1,dedup:{seen_count:1}}
  let finish
  api.get=path => path.endsWith('/occurrences')
    ? new Promise(resolve=>{finish=resolve})
    : Promise.resolve({id:2,platform:'baidu',dedup:{seen_count:1}})
  const pending=view.loadOccurrences(1)
  await view.showDetail({id:2})
  finish({items:[{id:1,content:'旧文章'}],total:1,page:1})
  await pending
  assert.equal(view.state.detail.id,2)
  assert.equal(view.state.hits.length,0)
  assert.equal(view.state.hitsLoading,false)
  api.get=async () => {throw new Error('local read failed')}
  await view.loadOccurrences(1)
  assert.equal(view.state.hits.length,0)
  assert.equal(view.state.hitsLoading,false)
  assert.match(view.state.hitsError,/重试/)
  api.get=async () => ({items:[{id:2,content:'当前文章'}],total:1,page:1})
  await view.loadOccurrences(1)
  assert.equal(view.state.hits[0].content,'当前文章')
  assert.equal(view.state.hitsError,'')
  assert.equal(view.state.hitsLoaded,true)
})

test('related term history is paged within its search context and task filter',async t=>{
  const {api,calls}=fixtures(),original=api.get
  api.get=async(path,config={})=>{
    if(path==='/desktop/media/related-searches/occurrences') {
      calls.push({path,params:config.params})
      const total=16,start=(config.params.page-1)*config.params.page_size
      return {items:Array.from({length:Math.min(config.params.page_size,Math.max(0,total-start))},(_,i)=>({task_id:10,page_offset:20,term:'保险客服',position:start+i+1})),total,page:config.params.page}
    }
    return original(path,config)
  }
  const view=await dataView(api,'baidu',10);t.after(view.close)
  assert.equal(typeof view.showRelatedDetail,'function')
  await view.showRelatedDetail({keyword:'环平保险',term:'保险客服',seen_count:16})
  assert.equal(view.state.relatedOpen,true);assert.equal(view.state.hitsTotal,16)
  assert.equal(view.state.hits.length,10)
  await view.loadRelatedOccurrences(2)
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1).params)),{keyword:'环平保险',term:'保险客服',task_id:10,page:2,page_size:10})
  assert.equal(view.state.hitsPage,2);assert.equal(view.state.hits.length,6);assert.equal(view.state.hits[0].position,11)
  await view.changeRelatedSize(20)
  assert.equal(view.state.hitsPage,1);assert.equal(view.state.hits.length,16)
  assert.equal(calls.at(-1).params.page_size,20)
  view.platform.value='weibo';await nextTick();await flush()
  assert.equal(view.state.relatedOpen,false);assert.equal(view.state.relatedDetail,null);assert.equal(view.state.hits.length,0)
})

test('a late related-term history cannot replace a newly selected term',async t=>{
  const {api}=fixtures(),original=api.get;let finish
  api.get=(path,config={})=>{
    if(path.endsWith('/related-searches/occurrences')) {
      if(config.params.keyword==='旧搜索')return new Promise(resolve=>{finish=resolve})
      return Promise.resolve({items:[{term:'新词'}],total:1,page:1})
    }
    return original(path,config)
  }
  const view=await dataView(api,'baidu');t.after(view.close)
  assert.equal(typeof view.showRelatedDetail,'function')
  const first=view.showRelatedDetail({keyword:'旧搜索',term:'旧词'})
  await view.showRelatedDetail({keyword:'新搜索',term:'新词'})
  finish({items:[{term:'旧词'}],total:9,page:1});await first
  assert.equal(view.state.hits[0].term,'新词');assert.equal(view.state.hitsTotal,1)
})

test('MediaData renders the actual data feature bindings and passes the current platform and task filter', async () => {
  const context = vm.createContext({ Number, URL }), route = reactive({ path: '/opinion/weibo', query: { task_id: '12' } })
  const feature = { state: {}, reload() {}, filter() {}, changePage() {}, changeSize() {}, changeFilters() {},
    showDetail() {}, openOriginal() {} }
  let selected, task
  const imports = { vue: { computed, ref, watch, nextTick }, 'vue-router': { useRoute: () => route, useRouter: () => ({}) },
    '../components/SavedPostImages.vue': { default: {} },
    '../components/CollectionKeywordFilter.vue': { default: {} },
    '../components/RecognitionFilter.vue': { default: {} },
    '../components/OpinionJudgement.vue': { default: {} }, '../components/OpinionAnalysisDetail.vue': { default: {} },
    '../components/OpinionBackfillDialog.vue': { default: {} },
    'element-plus': { ElMessageBox: { alert: async () => {} } },
    '../composables/useOpinionAnalysis': { useOpinionAnalysis: () => ({ state: { busy: false }, openBackfill: async () => null, bindSelection: () => ({ onSelect() {} }) }) },
    '@element-plus/icons-vue': { Refresh: {} }, '../api': { default: {} },
    '../composables/useMediaData': { useMediaData: (platform, _api, taskId) => { selected = platform; task = taskId; return feature } } }
  const source = await fs.readFile(new URL('../src/views/MediaData.vue', import.meta.url), 'utf8')
  const compiled = compileScript(parse(source).descriptor, { id: 'media-data-test' }).content
  const module = new vm.SourceTextModule(compiled, { context })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]), function () {
    for (const [key, value] of Object.entries(imports[name])) this.setExport(key, value)
  }, { context }))
  await module.evaluate()
  const bindings = module.namespace.default.setup({}, { expose() {} })
  assert.equal(bindings.state, feature.state)
  assert.equal(bindings.hasPublishedAt?.value, true)
  assert.equal(selected.value, 'weibo'); assert.equal(task.value, 12)
  route.path = '/opinion/baidu'; route.query.task_id = '../invalid'
  assert.equal(selected.value, 'baidu'); assert.equal(task.value, null)
  assert.equal(bindings.hasPublishedAt?.value, false)
  assert.equal(bindings.excerpt({ title: '文章标题', content: '文章标题\n正文摘要' }), '正文摘要')
  assert.equal(bindings.excerpt({ title: '只有标题', content: '只有标题' }), '')
  assert.equal(bindings.excerpt({ title: '文章标题', content: '另一段正文' }), '另一段正文')
})
