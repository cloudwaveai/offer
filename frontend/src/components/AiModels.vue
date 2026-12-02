<script setup>
import { ElMessageBox } from 'element-plus'
import api from '../api'
import { useAiModels } from '../composables/useAiModels'
import SettingsPager from './SettingsPager.vue'

const { state, pagination, fieldsForForm, load, edit, addDeepSeek, save, activate, remove } = useAiModels(api)
async function removeModel(item) {
  const extra = item.is_active ? '删除后将切换到其他可用配置；没有可用配置时 AI 将暂停。' : ''
  try { await ElMessageBox.confirm(`删除“${item.name}”？${extra}`, '删除模型', { type: 'warning' }) }
  catch { return }
  await remove(item)
}
</script>

<template>
  <section class="grp settings-list">
    <h3>大模型配置<span v-if="pagination.state.total" class="grp-n">共 {{ pagination.state.total }} 个</span></h3>
    <SettingsPager :pagination="pagination" :disabled="state.loading || state.saving">
      <template #actions>
        <el-button class="btn btn-sm" :loading="state.loading" :disabled="state.saving" @click="load">刷新</el-button>
        <el-button class="btn btn-sm" :disabled="state.loading || state.saving" @click="edit()">添加模型</el-button>
        <el-button class="btn btn-sm" :disabled="state.loading || state.saving" @click="addDeepSeek">DeepSeek官方</el-button>
      </template>
      <div v-loading="state.loading">
        <div v-for="item in state.items" :key="item.id" class="mrow" :class="{ off: !item.enabled }">
          <div class="mid">
            <span class="mname">{{ item.name }}<el-tag v-if="item.is_active" size="small">使用中</el-tag><el-tag v-if="!item.enabled" size="small" type="info">已停用</el-tag></span>
            <span class="mmeta">{{ item.model }} · {{ item.base_url }}</span>
            <span class="mmeta">{{ item.protocol === 'anthropic' ? 'Anthropic' : 'OpenAI' }}<template v-if="item.max_tokens"> · 输出 {{ item.max_tokens }} Token</template><template v-if="item.timeout"> · 超时 {{ item.timeout }} 秒</template></span>
            <span v-if="!item.key_set" class="mnote">API 密钥未配置</span>
          </div>
          <div class="mctl">
            <el-button class="btn btn-sm" :disabled="state.saving || state.loading || item.is_active || !item.ready" @click="activate(item)">{{ item.is_active ? '当前' : '设为当前' }}</el-button>
            <el-button class="btn btn-sm" :disabled="state.saving || state.loading" @click="edit(item)">编辑</el-button>
            <el-button class="btn btn-sm is-danger" :disabled="state.saving || state.loading" @click="removeModel(item)">删除</el-button>
          </div>
        </div>
        <p v-if="!state.items.length && !state.loading && !state.error" class="list-empty">暂无模型</p>
      </div>
    </SettingsPager>
    <el-alert v-if="state.error && !state.open" :title="state.error" type="error" :closable="false" />
    <el-dialog v-model="state.open" :title="state.editing ? '编辑模型' : '添加模型'" width="520px" class="settings-editor" append-to-body
      :close-on-click-modal="false" :close-on-press-escape="!state.saving" :show-close="!state.saving">
      <el-form label-position="top" @submit.prevent="save">
        <el-form-item v-for="field in fieldsForForm" :key="field.key" :label="field.label" :for="`model-${field.key}`">
          <el-select v-if="field.options" :id="`model-${field.key}`" v-model="state.form[field.key]" :disabled="state.saving"
            :filterable="field.allowCreate" :allow-create="field.allowCreate" :clearable="field.allowCreate" :default-first-option="field.allowCreate" placeholder="">
            <el-option v-for="option in field.options" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-input v-else :id="`model-${field.key}`" v-model="state.form[field.key]" :type="field.secret ? 'password' : (field.inputType || 'text')"
            :show-password="field.secret" :disabled="state.saving" :autocomplete="field.secret ? 'new-password' : 'off'"
            :placeholder="field.secret && state.keySet ? '已配置，留空保留' : ''" />
        </el-form-item>
        <el-form-item v-if="state.editing && state.keySet"><el-checkbox v-model="state.form.clear_key" :disabled="state.saving">清除已存密钥</el-checkbox></el-form-item>
        <el-form-item><el-checkbox v-model="state.form.enabled" :disabled="state.saving">启用</el-checkbox></el-form-item>
        <p v-if="state.error" class="settings-error" role="alert">{{ state.error }}</p>
        <button type="submit" hidden tabindex="-1">保存</button>
      </el-form>
      <template #footer><div class="set-pane settings-footer">
        <el-button class="btn btn-sm" :disabled="state.saving" @click="state.open = false">取消</el-button>
        <el-button class="btn btn-sm btn-primary" :loading="state.saving" @click="save">保存</el-button>
      </div></template>
    </el-dialog>
  </section>
</template>
