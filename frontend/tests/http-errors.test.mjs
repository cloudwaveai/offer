import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'

test('API operation errors open a dismissible dialog; polling and duplicate errors do not spam it', async () => {
  let failure
  const alerts = [], tokens = new Map([['boss_token','current-token']])
  const window = new EventTarget(); window.__offerDesktop = true
  let unauthorized = 0; window.addEventListener('unauthorized', () => unauthorized++)
  const api = { interceptors: { request: { use() {} }, response: { use(_ok, reject) { failure = reject } } } }
  const imports = {
    axios: { default: { create: () => api, isCancel: error => !!error.canceled } },
    'element-plus': { ElMessageBox: { alert: (...args) => { alerts.push(args); return Promise.resolve() } } },
  }
  const context = vm.createContext({ window, Event, Blob, localStorage: {
    getItem: key => tokens.get(key), setItem: (key,value) => tokens.set(key,value), removeItem: key => tokens.delete(key),
  } })
  const source = await fs.readFile(new URL('../src/api/http.js', import.meta.url),'utf8')
  const module = new vm.SourceTextModule(source,{ context, identifier: new URL('../src/api/http.js',import.meta.url).href })
  await module.link(name => new vm.SyntheticModule(Object.keys(imports[name]),function () {
    for (const [key,value] of Object.entries(imports[name])) this.setExport(key,value)
  },{ context }))
  await module.evaluate()
  const error = { response: { status: 409, data: { detail: '配置保存失败' } }, config: {} }
  await assert.rejects(failure(error), received => received === error)
  assert.equal(alerts.length,1);assert.equal(alerts[0][0],'配置保存失败');assert.equal(alerts[0][1],'操作失败')
  assert.equal(alerts[0][2].confirmButtonText,'确定');assert.equal(alerts[0][2].closeOnClickModal,false)
  await assert.rejects(failure(error));assert.equal(alerts.length,1)
  await assert.rejects(failure({ response:{status:503,data:{detail:'后台检查失败'}},config:{silent:true} }))
  await assert.rejects(failure({ canceled:true }));assert.equal(alerts.length,1)
  await assert.rejects(failure({ response:{status:401},config:{} }))
  assert.equal(alerts.at(-1)[0],'登录已过期，请重新登录')
  assert.equal(tokens.has('boss_token'),false);assert.equal(unauthorized,1)
  for (const [error,message] of [
    [{code:'ETIMEDOUT',config:{}},'请求超时，请重试'],
    [{request:{},config:{}},'无法连接服务，请稍后重试'],
    [{response:{status:422,data:{detail:[{msg:'名称不能为空'}]}},config:{}},'名称不能为空'],
    [{response:{status:400,data:new Blob([JSON.stringify({detail:'文件格式错误'})])},config:{}},'文件格式错误'],
    [{response:{status:500,data:new Blob(['invalid'])},config:{}},'请求错误 500'],
  ]) {
    await assert.rejects(failure(error));assert.equal(alerts.at(-1)[0],message)
  }
})
