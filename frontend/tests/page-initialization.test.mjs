// Execute real page setup functions without mounting DOM, browser or platform requests.
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import * as Vue from 'vue'
import * as Icons from '@element-plus/icons-vue'
import * as Elements from 'element-plus'
import { parse, compileScript } from '@vue/compiler-sfc'

async function initialize(name) {
  const mounted = [], unmounted = [], failures = [], reads = [], mediaQueries = []
  const route = Vue.reactive({ path: name === 'MediaData' ? '/opinion/baidu' : name === 'MediaWorkspace' ? '/media/baidu' : '/collect', query: {}, fullPath: '/collect' })
  const document = new EventTarget(); document.hidden = false
  const context = vm.createContext({ window: { __offerDesktop: true }, document, AbortController, AbortSignal,
    URL, URLSearchParams, localStorage: { getItem() { return '' } }, setTimeout() { return 1 }, clearTimeout() {},
    setInterval() { return 1 }, clearInterval() {}, console: { warn() {}, error: error => failures.push(error) } })
  const fixture = { items: [], total: 0, success: true, fields: [], summary: {}, values: {}, configured: {}, brands: [], plans: [], jobs: [], nodes: [] }
  const records = {
    getCandidates: { total: 1, items: [{ geek_id: 'candidate-one', name: '候选人', city: '杭州' }] },
    getPersons: { total: 1, items: [{ id: 1, name: '人员', resume_file: '', resume_summary_status: 'none' }] },
    getInbox: { total: 1, items: [{ id: 2, orig_filename: 'resume.pdf', match_status: 'none', candidates: [] }] },
    getWatchBrands: { items: [{ brand_id: 'brand-one', brand_name: '企业', enabled_positions: [{ code: '__ALL__', name: '全部' }] }] },
    getCompanyJobs: { jobs: [{ job_id: 'job-one', job_name: '运营', has_jd: true }], expired: [] },
    getWeekDocs: { items: [{ week_start: '2026-11-23', url: 'https://example.com/document' }] },
    getCompanySchedule: { config: { enabled: false, interval_days: 3 }, next_run_at: '2026-11-27T02:00:00' },
  }
  const api = { get: async (url,options={}) => {
    reads.push(url)
    if(options.params?.page_size)mediaQueries.push({url,params:options.params})
    if (url.endsWith('ai-access')) return { enabled: false, task_control: false }
    if (url.endsWith('/sources')) return { items: [{ platform: 'baidu', available: true }] }
    if (url.endsWith('/posts')) return { total: 1, page: 1, items: [{ id: 3, content: '已保存内容' }] }
    return structuredClone(fixture)
  } }
  for (const method of ['post', 'put', 'delete']) api[method] = async url => {
    reads.push(method.toUpperCase() + ' ' + url)
    throw new Error('Page initialization cannot mutate data')
  }
  const vue = { ...Vue, onMounted: callback => mounted.push(callback),
    onBeforeUnmount: callback => unmounted.push(callback), onUnmounted: callback => unmounted.push(callback) }
  const externals = {
    vue, 'vue-router': { useRoute: () => route, useRouter: () => ({ push() {}, replace() {} }) },
    '@element-plus/icons-vue': Icons,
    'element-plus': { ...Elements, ElMessage: { success() {}, warning() {}, error() {}, info() {} }, ElMessageBox: { confirm: async () => {} } },
  }
  const modules = new Map()
  function synthetic(key, values) {
    if (!modules.has(key)) modules.set(key, new vm.SyntheticModule(Object.keys(values), function () {
      for (const [name, value] of Object.entries(values)) this.setExport(name, value)
    }, { context }))
    return modules.get(key)
  }
  const root = fileURLToPath(new URL('../src/', import.meta.url))
  const apiSource = await fs.readFile(path.join(root, 'api.js'), 'utf8')
  const apiNames = [...apiSource.matchAll(/export const (\w+)\s*=/g)].map(match => match[1])
  const apiValues = { default: api, getToken: () => '', setToken() {}, clearToken() {}, ...Object.fromEntries(apiNames.map(key => [key, async () => {
    reads.push(key)
    assert.ok(key.startsWith('get'), `Initialization must not mutate business data: ${key}`)
    return structuredClone(records[key] || fixture)
  }])) }
  async function load(filename, asPage = false) {
    if (modules.has(filename)) return modules.get(filename)
    if (filename.endsWith('.vue') && !asPage) return synthetic(filename, { default: {} })
    if (filename === path.join(root, 'api.js')) return synthetic(filename, apiValues)
    const source = await fs.readFile(filename, 'utf8')
    const code = filename.endsWith('.vue') ? compileScript(parse(source).descriptor, { id: name }).content : source
    const module = new vm.SourceTextModule(code, { context, identifier: filename }); modules.set(filename, module)
    await module.link(async (specifier, parent) => {
      if (externals[specifier]) return synthetic(specifier, externals[specifier])
      assert.ok(specifier.startsWith('.'), `Unhandled import ${specifier}`)
      let target = path.resolve(path.dirname(parent.identifier), specifier)
      if (!path.extname(target)) target += '.js'
      return load(target)
    })
    return module
  }
  const module = await load(path.join(root, 'views', name + '.vue'), true)
  await module.evaluate()
  const scope = Vue.effectScope()
  try {
    const bindings = scope.run(() => module.namespace.default.setup({}, { expose() {} }))
    for (const callback of mounted) await callback()
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(failures, [])
    assert.ok(reads.every(key => key.startsWith('get') || key.startsWith('/desktop/')), 'Opening a page must not submit business actions')
    if (['BossData', 'ResumePeople', 'ResumeInbox'].includes(name)) {
      assert.equal(bindings.total.value, 1)
      assert.equal(bindings.list.value.length, 1)
      if (name === 'BossData') assert.equal(bindings.list.value[0].geek_id, 'candidate-one')
      if (name === 'ResumePeople') assert.equal(bindings.list.value[0].id, 1)
      if (name === 'ResumeInbox') assert.equal(bindings.list.value[0].orig_filename, 'resume.pdf')
    } else if (name === 'CompanyWatch') assert.equal(bindings.brands.value[0].brand_id, 'brand-one')
    else if (name === 'CompanyJobs') assert.equal(bindings.jobs.value[0].job_id, 'job-one')
    else if (name === 'CompanyDocs') assert.equal(bindings.docs.value[0].week_start, '2026-11-23')
    else if (name === 'MediaData') assert.equal(bindings.state.rows[0].content, '已保存内容')
    else if (name === 'MediaWorkspace') {
      assert.equal(bindings.posts.value[0].content, '已保存内容')
      assert.equal(mediaQueries.find(x=>x.url.endsWith('/posts')).params.page_size,10)
      for(const tab of ['tasks','related-searches']) {
        bindings.tab.value=tab;await Vue.nextTick();await new Promise(resolve=>setImmediate(resolve))
        assert.equal(mediaQueries.find(x=>x.url.endsWith('/'+tab)).params.page_size,10)
      }
    }
    else if (name === 'DesktopSettings') assert.equal(bindings.aiAccess.value.task_control, false)
    else if (name === 'CollectCenter') { assert.equal(bindings.active.value, 'overview'); assert.deepEqual(reads, []) }
    else if (name === 'CollectConsole') { assert.equal(bindings.form.value.keyword, ''); assert.deepEqual(reads, []) }
    else if (name === 'CompanySchedule') assert.equal(bindings.nextRunAt.value, '2026-11-27T02:00:00')
  } finally { for (const callback of unmounted) callback(); scope.stop() }
}

for (const name of ['BossData', 'ResumePeople', 'ResumeInbox', 'CompanyWatch', 'CompanyJobs', 'CompanyDocs',
  'DesktopSettings', 'MediaData', 'MediaWorkspace', 'CollectCenter', 'CollectConsole', 'CompanySchedule']) {
  test(`${name} initializes with real setup and local API contract fixtures`, () => initialize(name))
}
