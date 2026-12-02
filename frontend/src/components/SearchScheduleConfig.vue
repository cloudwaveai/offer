<script setup>
// 候选人 search 线 · 定时采集配置卡:总开关 + 频率(daily/every_days/interval)+
// 时刻/间隔 + 单轮上限。存后端立即重载调度器。附概况数字 + 下次运行 + 立即跑一轮。
import { ref, onMounted, computed } from 'vue'
const isDesktop = window.__offerDesktop === true
import { usePolling } from '../composables/usePolling'
import { ElMessage } from 'element-plus'
import { Promotion } from '@element-plus/icons-vue'
import {
  getSearchSchedule, saveSearchSchedule, runSearchScheduleNow,
  getSearchScheduleOverview,
} from '../api'

const loading = ref(false)
const saving = ref(false)
const running = ref(false)
const nextRunAt = ref('')
const overview = ref({})

// 配置本体(默认值对齐后端 DEFAULT_CONFIG)
const cfg = ref({
  enabled: false,
  mode: 'daily',
  hour: 3,
  minute: 0,
  interval_days: 1,
  interval_hours: 12,
  max_per_round: 20,
  stale_pending_minutes: 30,
})

// 每天几点:cfg.hour/minute <-> Date 双向映射
const dailyTime = computed({
  get() {
    const d = new Date()
    d.setHours(cfg.value.hour || 0, cfg.value.minute || 0, 0, 0)
    return d
  },
  set(v) {
    if (!v) return
    cfg.value.hour = v.getHours()
    cfg.value.minute = v.getMinutes()
  },
})

async function load() {
  loading.value = true
  try {
    const r = await getSearchSchedule()
    if (r.config) cfg.value = { ...cfg.value, ...r.config }
    nextRunAt.value = r.next_run_at || ''
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
}

async function loadOverview(options) {
  try {
    const data = await getSearchScheduleOverview(options)
    if (options.signal.aborted) return
    overview.value = data
    nextRunAt.value = overview.value.next_run_at || nextRunAt.value
  } catch (e) {
    // 静默
  }
}

async function save() {
  saving.value = true
  try {
    const r = await saveSearchSchedule(cfg.value)
    if (r.config) cfg.value = { ...cfg.value, ...r.config }
    nextRunAt.value = r.next_run_at || ''
    ElMessage.success('已保存,定时设置立即生效')
  } catch (e) {
    // 拦截器已提示
  } finally {
    saving.value = false
  }
}

async function runNow() {
  running.value = true
  try {
    const r = await runSearchScheduleNow()
    ElMessage[r.success ? 'success' : 'warning'](r.message || '已触发')
    await refreshOverview()
  } catch (e) {
    // 拦截器已提示
  } finally {
    running.value = false
  }
}

const { refresh: refreshOverview } = usePolling(loadOverview, 0)
onMounted(load)
</script>

<template>
  <section class="card sched-card">
    <div class="card-head">
      <span class="card-title">定时轮采</span>
      <span class="next-run" v-if="cfg.enabled && nextRunAt">
        下次运行 {{ nextRunAt }}
      </span>
      <span class="next-run off" v-else>未启用</span>
    </div>

    <!-- 概况数字条 -->
    <div class="ov-row">
      <div class="ov-item">
        <span class="ov-num">{{ overview.enabled_plans || 0 }}</span>
        <span class="ov-label">启用方案</span>
      </div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.total_plans || 0 }}</span>
        <span class="ov-label">方案总数</span>
      </div>
      <div v-if="!isDesktop" class="ov-item">
        <span class="ov-num">{{ overview.online_recruit_nodes || 0 }}</span>
        <span class="ov-label">在线招聘节点</span>
      </div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.pending_tasks || 0 }}</span>
        <span class="ov-label">排队中</span>
      </div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.today_tasks || 0 }}</span>
        <span class="ov-label">今日下发</span>
      </div>
    </div>

    <el-form :model="cfg" label-position="top" class="sched-form" @submit.prevent>
      <div class="form-row">
        <el-form-item label="定时采集总开关">
          <el-switch v-model="cfg.enabled" />
          <span class="field-hint">开启后按下方频率自动遍历启用的搜索方案下发采集</span>
        </el-form-item>
        <el-form-item label="频率模式">
          <el-select v-model="cfg.mode" style="width: 160px">
            <el-option label="每天固定时刻" value="daily" />
            <el-option label="每N天固定时刻" value="every_days" />
            <el-option label="每N小时" value="interval" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="cfg.mode !== 'interval'" label="每天几点">
          <el-time-picker v-model="dailyTime" format="HH:mm" style="width: 130px" />
        </el-form-item>
        <el-form-item v-if="cfg.mode === 'every_days'" label="每几天">
          <el-input-number v-model="cfg.interval_days" :min="1" :max="90" />
        </el-form-item>
        <el-form-item v-if="cfg.mode === 'interval'" label="每几小时">
          <el-input-number v-model="cfg.interval_hours" :min="1" :max="168" />
        </el-form-item>
      </div>
      <div class="form-row">
        <el-form-item label="单轮最多下发">
          <el-input-number v-model="cfg.max_per_round" :min="1" :max="200" />
          <span class="field-hint">一轮最多下发多少条任务,超出下轮再发(防风控)</span>
        </el-form-item>
        <el-form-item label="陈旧任务作废(分钟)">
          <el-input-number v-model="cfg.stale_pending_minutes" :min="5" :max="1440" />
          <span class="field-hint">{{ isDesktop ? '任务排队超过此时长后自动作废' : 'pending 超此时长无节点领取则自动作废' }}</span>
        </el-form-item>
      </div>
      <div class="form-footer">
        <span class="footer-tip">
          任务间自动冷却 90~180 秒模拟真人,建议排在凌晨低峰跑。
        </span>
        <el-button :loading="running" :icon="Promotion" @click="runNow">立即跑一轮</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存设置</el-button>
      </div>
    </el-form>
  </section>
</template>

<style scoped src="../views/page.css"></style>
<style scoped>
.sched-card { margin-top: 16px; }
.next-run { margin-left: auto; font-size: 12px; color: var(--accent); }
.next-run.off { color: #9ca3af; }
.ov-row { display: flex; gap: 28px; padding: 8px 0 16px; flex-wrap: wrap; }
.ov-item { display: flex; flex-direction: column; }
.ov-num { font-size: 22px; font-weight: 600; color: #374151; font-variant-numeric: tabular-nums; }
.ov-label { font-size: 12px; color: var(--muted); margin-top: 2px; }
.sched-form .form-row { display: flex; gap: 24px; flex-wrap: wrap; align-items: flex-end; }
.sched-form .el-form-item { margin-bottom: 14px; }
.field-hint { font-size: 12px; color: var(--muted); margin-left: 10px; }
.form-footer {
  display: flex; align-items: center; justify-content: flex-end; gap: 12px;
  margin-top: 8px; padding-top: 14px; border-top: 1px solid var(--line); flex-wrap: wrap;
}
.footer-tip { font-size: 12px; color: var(--muted); flex: 1; min-width: 200px; }
</style>
