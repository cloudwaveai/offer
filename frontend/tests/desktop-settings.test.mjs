import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import vm from 'node:vm'
import { parse,compileScript } from '@vue/compiler-sfc'
import { computed,ref } from 'vue'

async function settings(tab, customValues, failSave = false) {
  const route={query:tab?{tab}:{}}
  const mounted=[],writes=[]
  const api={async get(path){return path.endsWith('ai-access')?{enabled:false,task_control:false,running:false}:
    {values:customValues ?? {ai_api_format:'anthropic',deepseek_base_url:'https://ai.example/v1',deepseek_model:'configured-model',deepseek_api_key:'',
      deepseek_max_tokens:8192,deepseek_timeout_seconds:300,ai_summary_prompt:'保留工作经历',
      ocr_service_url:'http://127.0.0.1:8085',feishu_app_id:'existing',leak_keywords:'existing'},configured:{}}},
    async post(path,payload){writes.push({path,payload});if(failSave)throw new Error('unavailable');return{success:true}},
    async put(path,payload){writes.push({path,payload});return{...payload,running:payload.enabled}}}
  const imports={vue:{computed,ref,onMounted:callback=>mounted.push(callback)},
    'vue-router':{useRoute:()=>route,useRouter:()=>({replace(){}})},
    'element-plus':{ElMessage:{success(){}}},'../api':{default:api},'../components/AiPrompts.vue':{default:{}},'../components/AiModels.vue':{default:{}},
    '../components/OpinionAnalysisSettings.vue':{default:{}}}
  const context=vm.createContext({})
  const source=await fs.readFile(new URL('../src/views/DesktopSettings.vue',import.meta.url),'utf8')
  const code=compileScript(parse(source).descriptor,{id:'desktop-settings-test'}).content
  const module=new vm.SourceTextModule(code,{context})
  await module.link(name=>new vm.SyntheticModule(Object.keys(imports[name]),function(){
    for(const [key,value] of Object.entries(imports[name]))this.setExport(key,value)
  },{context}))
  await module.evaluate()
  const bindings=module.namespace.default.setup({}, {expose(){}})
  for(const mount of mounted)await mount()
  return{bindings,writes}
}

test('settings expose AI and local AI access; retired tabs fall back to AI',async()=>{
  for(const tab of [undefined,'ocr','feishu','checks','data']){
    const {bindings}=await settings(tab)
    assert.deepEqual(Array.from(bindings.sections,section=>section.key),['ai','prompts','opinion','access'])
    assert.equal(bindings.active.value,'ai')
  }
  const {bindings}=await settings('access')
  assert.equal(bindings.active.value,'access')
})

test('opinion detection has its own settings destination and entering it never changes enablement',async()=>{
  const {bindings,writes}=await settings('opinion')
  assert.equal(bindings.active.value,'opinion')
  assert.equal(bindings.sections.find(item=>item.key==='opinion').label,'舆情检测')
  assert.equal(writes.length,0)
})

test('operations are disabled when queries are off, including stale client flags',async()=>{
  const {bindings,writes}=await settings('access')
  await bindings.setAccess(true,true)
  assert.equal(bindings.aiAccess.value.task_control,true)
  await bindings.setAccess(false,true)
  assert.equal(writes.at(-1).payload.enabled,false)
  assert.equal(writes.at(-1).payload.task_control,false)
  assert.equal(bindings.aiAccess.value.task_control,false)
  await bindings.setAccess(true,false)
  assert.equal(bindings.aiAccess.value.task_control,false)
})

