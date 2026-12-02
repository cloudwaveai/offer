import fs from 'node:fs/promises'
import vm from 'node:vm'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import * as Vue from 'vue'
import * as Icons from '@element-plus/icons-vue'
import { parse, compileScript } from '@vue/compiler-sfc'

export const flush = () => new Promise(resolve => setImmediate(resolve))
export function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

// Run the real component setup, watches and request hooks without a browser.
export async function loadPage(relative, { api = {}, namedApi = {}, props = {}, emit = () => {}, route = Vue.reactive({ path: '/media/baidu', query: {} }) } = {}) {
  const mounted = [], unmounted = [], timers = new Map()
  const document = new EventTarget(); document.hidden = false
  const context = vm.createContext({ document, window: { __offerDesktop: true }, AbortController, AbortSignal,
    URL, setTimeout: fn => { const id = timers.size + 1; timers.set(id, fn); return id },
    clearTimeout: id => timers.delete(id) })
  const externals = {
    vue: { ...Vue, onMounted: fn => mounted.push(fn), onBeforeUnmount: fn => unmounted.push(fn), onUnmounted: fn => unmounted.push(fn) },
    'vue-router': { useRoute: () => route, useRouter: () => ({ push() {}, replace() {} }) },
    '@element-plus/icons-vue': Icons,
    'element-plus': { ElButton: {}, ElText: {}, ElMessage: { success() {}, warning() {} }, ElMessageBox: { confirm: async () => {}, alert: async () => {} } },
  }
  const modules = new Map(), root = fileURLToPath(new URL('../../src/', import.meta.url))
  function synthetic(key, values) {
    if (!modules.has(key)) modules.set(key, new vm.SyntheticModule(Object.keys(values), function () {
      for (const [name, value] of Object.entries(values)) this.setExport(name, value)
    }, { context }))
    return modules.get(key)
  }
  async function load(filename, entry = false) {
    if (modules.has(filename)) return modules.get(filename)
    if (filename.endsWith('.vue') && !entry) return synthetic(filename, { default: {} })
    if (filename === path.join(root, 'api.js')) return synthetic(filename, { default: api, ...namedApi })
    const source = await fs.readFile(filename, 'utf8')
    const code = filename.endsWith('.vue') ? compileScript(parse(source).descriptor, { id: 'request-test' }).content : source
    const module = new vm.SourceTextModule(code, { context, identifier: filename }); modules.set(filename, module)
    await module.link((name, parent) => {
      if (externals[name]) return synthetic(name, externals[name])
      if (!name.startsWith('.')) throw new Error(`Unexpected dependency: ${name}`)
      let target = path.resolve(path.dirname(parent.identifier), name)
      if (!path.extname(target)) target += '.js'
      return load(target)
    })
    return module
  }
  const module = await load(path.join(root, relative), true); await module.evaluate()
  const scope = Vue.effectScope()
  const bindings = scope.run(() => module.namespace.default.setup(props, { expose() {}, emit }))
  for (const fn of mounted) fn()
  await flush()
  return { bindings, document, timers, route, close() { for (const fn of unmounted) fn(); scope.stop() } }
}
