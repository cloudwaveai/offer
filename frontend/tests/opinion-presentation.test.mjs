import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import * as Vue from 'vue'
import { renderToString } from '@vue/server-renderer'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { loadPage } from './helpers/load-page.mjs'

test('the outer judgement displays only its result, leaving explanation and review metadata for details', async () => {
  const props = { interactive: true, analysis: { status: 'done', result: { relevance: 'insurance', tone: 'negative',
    risk_level: 'medium', is_negative: true, needs_review: true, summary: '这段说明只应出现在详情中' } } }
  const page = await loadPage('components/OpinionJudgement.vue', { props })
  try {
    const source = await fs.readFile(new URL('../src/components/OpinionJudgement.vue', import.meta.url), 'utf8')
    const descriptor = parse(source).descriptor, script = compileScript(descriptor, { id: 'opinion-render' })
    const compiled = compileTemplate({ source: descriptor.template.content, filename: 'OpinionJudgement.vue', id: 'opinion-render', compilerOptions: { bindingMetadata: script.bindings } })
    const context = vm.createContext({}), module = new vm.SourceTextModule(compiled.code, { context })
    await module.link(() => new vm.SyntheticModule(Object.keys(Vue), function () {
      for (const [key, value] of Object.entries(Vue)) this.setExport(key, value)
    }, { context })); await module.evaluate()
    const wrapper = tag => ({ setup(_props, { attrs, slots }) { return () => Vue.h(tag, attrs, slots.default?.()) } })
    Object.assign(page.bindings.ElButton, wrapper('button'))
    Object.assign(page.bindings.ElText, wrapper('span'))
    const app = Vue.createSSRApp({ render: () => module.namespace.render({}, [], props, Vue.proxyRefs(page.bindings), {}, {}) })
    app.component('el-tag', wrapper('span')); app.component('el-text', wrapper('span'))
    const html = await renderToString(app), text = html.replace(/<[^>]*>/g, '').trim()
    assert.equal(text, '中风险')
  } finally { page.close() }
})
