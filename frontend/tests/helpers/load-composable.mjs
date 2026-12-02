import fs from 'node:fs/promises'
import vm from 'node:vm'
import * as Vue from 'vue'

export async function loadComposable(filename, storage = new Map()) {
  const mounted = [], unmounted = [], modules = new Map()
  const context = vm.createContext({ AbortController, URL, localStorage: {
    getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
  } })
  const vue = new vm.SyntheticModule(Object.keys(Vue), function () {
    for (const [key, value] of Object.entries({ ...Vue, onMounted: fn => mounted.push(fn), onBeforeUnmount: fn => unmounted.push(fn) })) this.setExport(key, value)
  }, { context })
  async function load(url) {
    if (modules.has(url.href)) return modules.get(url.href)
    const module = new vm.SourceTextModule(await fs.readFile(url, 'utf8'), { context, identifier: url.href })
    modules.set(url.href, module)
    await module.link(name => name === 'vue' ? vue : load(new URL(name.endsWith('.js') ? name : name + '.js', url)))
    return module
  }
  const module = await load(new URL('../../src/composables/' + filename, import.meta.url))
  await module.evaluate()
  return { exports: module.namespace, mount: async () => { for (const fn of mounted) await fn() },
    close: () => { for (const fn of unmounted) fn() } }
}
