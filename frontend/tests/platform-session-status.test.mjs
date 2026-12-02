import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import { computed } from 'vue'
import { parse, compileScript } from '@vue/compiler-sfc'

test('cookie-only state never claims a valid login and confirmed logout is explicit', async () => {
  const source = await fs.readFile(new URL('../src/components/PlatformSessionStatus.vue',import.meta.url),'utf8')
  const context = vm.createContext({})
  const module = new vm.SourceTextModule(compileScript(parse(source).descriptor,{id:'platform-status'}).content,{context})
  await module.link(() => new vm.SyntheticModule(['computed'],function () { this.setExport('computed',computed) },{context}))
  await module.evaluate()
  for (const [state,expected] of [['saved','未确认登录'],['unknown','未确认登录'],['logged_out','未登录'],['logged_in','已登录'],['verification','需验证']]) {
    const result=module.namespace.default.setup({login:{state},requiresLogin:true},{expose(){}})
    assert.equal(result.label.value,expected)
  }
  const anonymous=module.namespace.default.setup({login:{state:'unknown'},requiresLogin:false},{expose(){}})
  assert.equal(anonymous.label.value,'可免登录')
})
