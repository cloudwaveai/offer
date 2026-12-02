<script setup>
import { ElMessage } from 'element-plus'
const props = defineProps({ controller: { type: Object, required: true } })
const labels = { weibo: '微博', baidu: '百度搜索', douyin: '抖音', toutiao: '今日头条' }
async function submit() {
  const result = await props.controller.submitBackfill()
  if (result) {
    if (result.total) ElMessage.success('已加入判定队列')
    else ElMessage.info('当前范围无需补齐')
  }
}
</script>
<template>
  <el-dialog v-model="controller.state.backfill.open" title="补齐判定" width="min(440px, 92vw)" class="settings-editor" append-to-body :close-on-click-modal="false"
    :close-on-press-escape="!controller.state.busy" :show-close="!controller.state.busy">
    <el-form label-position="top" size="small">
      <el-form-item label="范围">
        <el-radio-group :model-value="controller.state.backfill.mode" :disabled="controller.state.busy" size="small" @change="controller.previewBackfill">
          <el-radio value="selected" :disabled="!controller.state.selectedIds.length">已选 {{ controller.state.selectedIds.length }} 条</el-radio>
          <el-radio value="all">全部筛选结果</el-radio>
        </el-radio-group>
      </el-form-item>
      <el-descriptions :column="1" size="small" border label-width="96px">
        <el-descriptions-item label="平台" class-name="scope-value">{{ labels[controller.state.backfill.context.platform] || '全部平台' }}</el-descriptions-item>
        <el-descriptions-item v-if="controller.state.backfill.context.recognition && controller.state.backfill.context.recognition !== 'all'" label="识别状态">{{ controller.state.backfill.context.recognition === 'recognized' ? '已识别' : '未识别' }}</el-descriptions-item>
        <el-descriptions-item v-if="controller.state.backfill.context.keyword" label="采集关键词">{{ controller.state.backfill.context.keyword }}</el-descriptions-item>
        <el-descriptions-item v-if="controller.state.backfill.context.q" label="内容筛选">{{ controller.state.backfill.context.q }}</el-descriptions-item>
        <el-descriptions-item v-if="controller.state.backfill.context.task_id" label="采集任务">#{{ controller.state.backfill.context.task_id }}</el-descriptions-item>
      </el-descriptions>
      <div class="scope-summary" aria-live="polite">
        <span>待判定 <strong>{{ controller.state.backfill.loading ? '—' : controller.state.backfill.preview?.total ?? '—' }}</strong> 条</span>
        <span v-if="controller.state.backfill.preview?.skipped" class="scope-skipped">已跳过 {{ controller.state.backfill.preview.skipped }} 条</span>
      </div>
      <el-alert v-if="controller.state.error" :title="controller.state.error" type="error" :closable="false" />
    </el-form>
    <template #footer><div class="set-pane settings-footer">
      <el-button class="btn btn-sm" :disabled="controller.state.busy" @click="controller.state.backfill.open = false">取消</el-button>
      <el-button class="btn btn-sm btn-primary" :loading="controller.state.busy" :disabled="controller.state.backfill.loading || !controller.state.backfill.preview?.total" @click="submit">开始判定</el-button>
    </div></template>
  </el-dialog>
</template>
<style scoped>
.scope-summary { display: flex; flex-wrap: wrap; justify-content: space-between; gap: var(--s-2); padding-top: var(--s-3); font-size: var(--t-sm); }
.scope-summary strong { font-weight: 600; font-variant-numeric: tabular-nums; }
.scope-skipped { color: var(--c-text-tertiary); }
:deep(.el-descriptions__content) { overflow-wrap: anywhere; }
</style>
