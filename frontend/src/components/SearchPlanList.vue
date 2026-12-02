<script setup>
// 候选人 search 线 · 搜索方案列表:管理"要定时轮采的搜索条件"。
// 表格展示方案(名/关键词/筛选摘要/单方案开关),支持新建、编辑、删除。
// 单方案开关直接改 enabled;编辑走对话框(复用筛选维度下拉)。
import { ref, onMounted, defineExpose } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Edit, Delete } from '@element-plus/icons-vue'
import {
  getSearchPlans, createSearchPlan, updateSearchPlan, deleteSearchPlan,
} from '../api'
import { FILTER_DIMENSIONS, emptyFilters } from '../collectFilters'

const plans = ref([])
const loading = ref(false)
const dimensions = FILTER_DIMENSIONS

// —— 编辑对话框 ——
const dlgVisible = ref(false)
const editing = ref(null)   // 正在编辑的方案 id;null=新建
const saving = ref(false)
const form = ref(defaultForm())

function defaultForm() {
  return {
    name: '', keyword: '', target_count: 20,
    auto_detail: true, unlimited_job: true, target_node: '',
    filters: emptyFilters(), enabled: true,
  }
}

async function load() {
  loading.value = true
  try {
    const r = await getSearchPlans()
    plans.value = r.items || []
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
}

// 筛选摘要:把已选维度拼成一行短文,列表直观看条件
function filterSummary(flt) {
  if (!flt) return '不限'
  const parts = []
  for (const d of dimensions) {
    const v = flt[d.key]
    if (d.multi ? (v && v.length) : v) {
      parts.push(d.multi ? v.join('/') : v)
    }
  }
  return parts.length ? parts.join(' · ') : '不限'
}

function openCreate() {
  editing.value = null
  form.value = defaultForm()
  dlgVisible.value = true
}

// 用当前采集表单的条件预填新建(供父组件"存为定时方案"调用)
function openCreateWith(preset) {
  editing.value = null
  form.value = { ...defaultForm(), ...preset,
                 filters: { ...emptyFilters(), ...(preset.filters || {}) } }
  dlgVisible.value = true
}

function openEdit(row) {
  editing.value = row.id
  form.value = {
    name: row.name || '', keyword: row.keyword || '',
    target_count: row.target_count || 20,
    auto_detail: !!row.auto_detail, unlimited_job: !!row.unlimited_job,
    target_node: row.target_node || '',
    filters: { ...emptyFilters(), ...(row.filters || {}) },
    enabled: !!row.enabled,
  }
  dlgVisible.value = true
}

async function submit() {
  if (!form.value.keyword.trim()) {
    ElMessage.warning('请填写搜索关键词')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateSearchPlan(editing.value, form.value)
      ElMessage.success('方案已更新')
    } else {
      await createSearchPlan(form.value)
      ElMessage.success('方案已新建')
    }
    dlgVisible.value = false
    await load()
  } catch (e) {
    // 拦截器已提示
  } finally {
    saving.value = false
  }
}

// 单方案开关:直接改 enabled(其余字段原样回传)
async function toggleEnabled(row) {
  try {
    await updateSearchPlan(row.id, { ...row, enabled: row.enabled })
  } catch (e) {
    row.enabled = !row.enabled  // 回滚 UI
  }
}

async function remove(row) {
  try {
    await ElMessageBox.confirm(
      `确定删除方案「${row.name || row.keyword}」?删除后不再参与定时轮采。`,
      '删除方案', { type: 'warning' })
  } catch { return }
  try {
    await deleteSearchPlan(row.id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    // 拦截器已提示
  }
}

onMounted(load)
// 暴露给父组件:刷新 + 用预设条件打开新建
defineExpose({ load, openCreateWith })
</script>

<template>
  <section class="card table-card plan-card">
    <div class="card-head">
      <span class="card-title">搜索方案</span>
      <span class="count-badge">{{ plans.length }} 个</span>
      <el-button class="new-btn" size="small" type="primary" :icon="Plus"
        @click="openCreate">新建方案</el-button>
    </div>
    <el-table :data="plans" v-loading="loading" class="el-table-v"
      empty-text="还没有搜索方案。新建方案并启用后,定时器会到点自动采集。">
      <el-table-column label="方案名" min-width="130">
        <template #default="{ row }">
          <span class="plan-name">{{ row.name || '(未命名)' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="关键词" min-width="120">
        <template #default="{ row }">
          <span class="kw-cell">{{ row.keyword }}</span>
        </template>
      </el-table-column>
      <el-table-column label="筛选条件" min-width="220">
        <template #default="{ row }">
          <span class="flt-cell">{{ filterSummary(row.filters) }}</span>
        </template>
      </el-table-column>
      <el-table-column label="目标人数" width="90" align="center">
        <template #default="{ row }">{{ row.target_count }}</template>
      </el-table-column>
      <el-table-column label="定时" width="80" align="center">
        <template #default="{ row }">
          <el-switch v-model="row.enabled" @change="toggleEnabled(row)" />
        </template>
      </el-table-column>
      <el-table-column label="操作" width="130" align="right">
        <template #default="{ row }">
          <el-button size="small" text :icon="Edit" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" text type="danger" :icon="Delete"
            @click="remove(row)">删</el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 新建/编辑对话框 -->
    <el-dialog v-model="dlgVisible" :title="editing ? '编辑方案' : '新建方案'"
      width="640px" append-to-body>
      <el-form :model="form" label-position="top" @submit.prevent>
        <div class="dlg-primary">
          <el-form-item label="方案名" class="fi-name">
            <el-input v-model="form.name" placeholder="便于识别,如「Java后端-北京」" />
          </el-form-item>
          <el-form-item label="搜索关键词" class="fi-kw">
            <el-input v-model="form.keyword" placeholder="必填" />
          </el-form-item>
          <el-form-item label="目标人数" class="fi-num">
            <el-input-number v-model="form.target_count" :min="1" :max="100" />
          </el-form-item>
        </div>
        <div class="dlg-switches">
          <el-form-item label="抓取详情">
            <el-switch v-model="form.auto_detail" />
          </el-form-item>
          <el-form-item label="不限职位">
            <el-switch v-model="form.unlimited_job" />
          </el-form-item>
        </div>
        <div class="form-section-label">筛选条件<span class="opt-hint">(可选,不选即不限)</span></div>
        <div class="dlg-filter-grid">
          <el-form-item v-for="d in dimensions" :key="d.key" :label="d.label">
            <el-select v-model="form.filters[d.key]" :multiple="d.multi" clearable
              collapse-tags collapse-tags-tooltip placeholder="不限" style="width: 100%">
              <el-option v-for="opt in d.options" :key="opt" :label="opt" :value="opt" />
            </el-select>
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="dlgVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped src="../views/page.css"></style>
<style scoped>
.plan-card { margin-top: 16px; }
.new-btn { margin-left: auto; }
.plan-name { font-weight: 500; color: #374151; }
.kw-cell { font-weight: 500; color: #4b5563; }
.flt-cell { font-size: 12px; color: var(--muted); }
.dlg-primary { display: flex; gap: 16px; flex-wrap: wrap; align-items: flex-end; }
.fi-name { flex: 1 1 200px; }
.fi-kw { flex: 1 1 180px; }
.fi-num { flex: 0 0 auto; }
.dlg-switches { display: flex; gap: 32px; margin-top: 4px; }
.form-section-label {
  margin: 16px 0 12px; padding-top: 14px; border-top: 1px solid var(--line);
  font-size: 13px; font-weight: 600; color: #4b5563;
}
.opt-hint { font-weight: 400; font-size: 12px; color: var(--muted); margin-left: 6px; }
.dlg-filter-grid {
  display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 4px 16px;
}
.dlg-filter-grid .el-form-item { margin-bottom: 10px; }
</style>
