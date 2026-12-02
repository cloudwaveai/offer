<script setup>
import { ElMessageBox } from 'element-plus'
import api from '../api'
import { useAiPrompts } from '../composables/useAiPrompts'
import SettingsPager from './SettingsPager.vue'

const { state, pagination, scenes, load, edit, save, bind, remove } = useAiPrompts(api)
async function removePrompt(item) {
  const active = state.bindings[item.scene] === item.id
  const effect = active ? '删除后该场景改用默认提示词。' + (item.scene === 'insurance_opinion' ? '自动检测开关不会改变。' : '') : ''
  try { await ElMessageBox.confirm(`删除“${item.name}”？${effect}`, '删除提示词', { type: 'warning' }) }
  catch { return }
  await remove(item)
}
</script>

<template>
  <section class="grp settings-list">
    <h3>提示词<span v-if="pagination.state.total" class="grp-n">共 {{ pagination.state.total }} 个</span></h3>
    <SettingsPager :pagination="pagination" :disabled="state.loading || state.saving">
      <template #actions>
      <el-button class="btn btn-sm" :loading="state.loading" :disabled="state.saving" @click="load">刷新</el-button>
      <el-button class="btn btn-sm" :disabled="state.loading || state.saving" @click="edit()">新建提示词</el-button>
      </template>
    <div v-loading="state.loading">
      <div v-for="item in state.items" :key="item.id" class="mrow">
        <div class="mid">
          <span class="mname">{{ item.name }}</span>
          <span class="mmeta">{{ scenes[item.scene] || item.scene }}</span>
        </div>
        <div class="mctl">
          <el-button class="btn btn-sm" :disabled="state.saving" @click="edit(item)">编辑</el-button>
          <el-button class="btn btn-sm" :disabled="state.saving || state.bindings[item.scene] === item.id" @click="bind(item)">{{ state.bindings[item.scene] === item.id ? '当前使用' : '设为使用' }}</el-button>
          <el-button class="btn btn-sm is-danger" :disabled="state.saving" @click="removePrompt(item)">删除</el-button>
        </div>
      </div>
      <p v-if="!state.items.length && !state.loading && !state.error" class="list-empty">暂无提示词</p>
    </div>
    </SettingsPager>
    <el-alert v-if="state.error && !state.open" :title="state.error" type="error" :closable="false" />
    <el-dialog v-model="state.open" :title="state.editing ? '编辑提示词' : '新建提示词'" width="520px" class="settings-editor" append-to-body
      :close-on-click-modal="false" :show-close="!state.saving" :close-on-press-escape="!state.saving">
      <el-form label-position="top" @submit.prevent="save">
        <el-form-item label="名称"><el-input v-model="state.form.name" maxlength="100" :disabled="state.saving" /></el-form-item>
        <el-form-item label="场景"><el-select v-model="state.form.scene" filterable allow-create default-first-option
          :disabled="state.saving" class="scene-select"><el-option v-for="(label, key) in scenes" :key="key" :label="label" :value="key" /></el-select></el-form-item>
        <el-form-item label="提示词"><el-input v-model="state.form.content" type="textarea" :rows="10" maxlength="20000" :disabled="state.saving" /></el-form-item>
        <el-alert v-if="state.error" :title="state.error" type="error" :closable="false" />
      </el-form>
      <template #footer><div class="set-pane settings-footer">
        <el-button class="btn btn-sm" :disabled="state.saving" @click="state.open = false">取消</el-button>
        <el-button class="btn btn-sm btn-primary" :loading="state.saving" @click="save">保存</el-button>
      </div></template>
    </el-dialog>
  </section>
</template>

<style scoped>
.scene-select { width: 100%; }
</style>
