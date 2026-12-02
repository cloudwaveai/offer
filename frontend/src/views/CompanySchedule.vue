<script setup>
// 企业监控 · 自动采集:配置定时遍历关注列表采集 + 变动群播报。
// 配置存后端数据库,本页可视化读写;改配置后端立即重载调度器。
import { ref, onMounted, computed } from 'vue'
const isDesktop = window.__offerDesktop === true
import { usePolling } from '../composables/usePolling'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Promotion, RefreshRight, View } from '@element-plus/icons-vue'
import {
  getCompanySchedule, saveCompanySchedule, runCompanyScheduleNow,
  getWatchBrands, getBroadcastLogs, resendBroadcast, testBroadcast,
  getScheduleOverview, getCollectNodes,
  getBotChats,
} from '../api'
import ScheduleOverview from '../components/ScheduleOverview.vue'
import CompanyNodePanel from '../components/CompanyNodePanel.vue'

const loading = ref(false)
const saving = ref(false)
const running = ref(false)
const nextRunAt = ref('')
// 关注企业里已开的分类轨道总数:估算一轮耗时、提示"空关注会跑空轮"
const trackCount = ref(0)

// 配置本体(默认值与后端 DEFAULT_CONFIG 对齐)
const cfg = ref({
  enabled: false,
  mode: 'daily',
  hour: 2,
  minute: 0,
  interval_days: 3,
  interval_hours: 12,
  broadcast: true,
  broadcast_doc: true,
  max_per_round: 50,
  broadcast_chats: '',
  stale_pending_minutes: 30,
  round_quiet_minutes: 8,
})

// 预计一轮耗时:每条任务≈采集(约1.5min)+任务级冷却(约1min)≈2.5min,串行。
// 只做量级提示,让用户判断 interval 别设得比一轮还短(否则任务堆积)。
const estimateText = computed(() => {
  const n = Math.min(trackCount.value, cfg.value.max_per_round || 50)
  if (!n) return ''
  const mins = Math.round(n * 2.5)
  if (mins < 60) return `约 ${mins} 分钟`
  return `约 ${(mins / 60).toFixed(1)} 小时`
})

// interval 周期是否可能短于一轮耗时(会导致任务堆积的危险配置)
const intervalTooShort = computed(() =>
  cfg.value.mode === 'interval' &&
  trackCount.value > 0 &&
  cfg.value.interval_hours * 60 < trackCount.value * 2.5)

// 每天几点的时间选择器绑定:cfg.hour/minute <-> Date 对象双向映射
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

// —— 仪表盘数据(概况/任务队列/节点/企业概览)——
const overview = ref({})
const nodes = ref([])           // 所有采集节点(子组件再过滤 company 能力)
const brands = ref([])          // 关注企业概览(复用 getWatchBrands)

// —— 播报群选择(实时拉机器人当前所在群,退了的群不会出现) ——
const botChats = ref([])        // [{chat_id,name,avatar}] 机器人当前所在的群
const chatsLoading = ref(false)
// 已勾选的群 chat_id 数组(与 cfg.broadcast_chats 逗号串双向同步)
const selectedChats = computed({
  get() {
    return (cfg.value.broadcast_chats || '')
      .split(',').map((s) => s.trim()).filter(Boolean)
  },
  set(arr) {
    cfg.value.broadcast_chats = (arr || []).join(',')
  },
})
// 已选但机器人已退出的失效群 id(不在实时群列表里)——前端标红提示清理
const staleChats = computed(() => {
  const live = new Set(botChats.value.map((c) => c.chat_id))
  return selectedChats.value.filter((id) => !live.has(id))
})
// 拉机器人当前所在群列表(打开配置区/点刷新时调)。失败静默,不挡主配置。
async function loadBotChats() {
  chatsLoading.value = true
  try {
    const res = await getBotChats()
    botChats.value = res.items || []
  } catch (e) {
    botChats.value = []
  } finally {
    chatsLoading.value = false
  }
}
// 全选机器人当前所在的全部群
function selectAllChats() {
  selectedChats.value = botChats.value.map((c) => c.chat_id)
}
// 全不选(空 = 语义上等于"发全部群")
function selectNoneChats() {
  selectedChats.value = []
}
// 一键清掉已失效的群(机器人已退出的),避免老配置里挂着发不出去的 id
function clearStaleChats() {
  const live = new Set(botChats.value.map((c) => c.chat_id))
  selectedChats.value = selectedChats.value.filter((id) => live.has(id))
  ElMessage.success('已清理失效群')
}
// 给一个 chat_id 找群名(展示已选里当前不在列表的失效群时用)
function chatName(id) {
  const hit = botChats.value.find((c) => c.chat_id === id)
  return hit ? hit.name : id
}

async function fetchDashboard(options) {
  try {
    // 并行拉:概况 + 节点 + 企业概览(任务队列已移到采集中心统一队列,这里不再拉任务)
    const [ov, nd, br] = await Promise.allSettled([
      getScheduleOverview(options), isDesktop ? Promise.resolve({ items: [] }) : getCollectNodes(options), getWatchBrands(options),
    ])
    if (options.signal.aborted) return
    if (ov.status === 'fulfilled') overview.value = ov.value || {}
    if (nd.status === 'fulfilled') nodes.value = nd.value.items || []
    if (br.status === 'fulfilled') {
      brands.value = br.value.items || []
      trackCount.value = brands.value.reduce((sum, brand) => sum + (brand.enabled_positions || []).length, 0)
    }
  } catch (e) { /* 静默:轮询失败不打扰 */ }
}

// 企业概览:最近采集时间格式化 + 是否久未更新(超24h标提醒)
function brandStale(b) {
  if (!b.last_collect_at) return true
  const t = new Date(String(b.last_collect_at).replace(' ', 'T')).getTime()
  return Date.now() - t > 24 * 3600 * 1000
}

async function load() {
  loading.value = true
  try {
    const res = await getCompanySchedule()
    cfg.value = { ...cfg.value, ...(res.config || {}) }
    nextRunAt.value = res.next_run_at || ''
  } catch (e) {
    // 拦截器已弹错误提示;这里不吞,让用户知道加载失败(而非看到空配置以为正常)
    ElMessage.error('加载配置失败,请刷新重试')
  } finally {
    loading.value = false
  }
  loadTrackCount()
}

// 拉关注企业已开分类轨道总数(估算耗时/空关注提示用)。失败静默,不挡主配置。
async function loadTrackCount() {
  try {
    const res = await getWatchBrands()
    trackCount.value = (res.items || []).reduce(
      (sum, b) => sum + ((b.enabled_positions || []).length), 0)
  } catch (e) {
    trackCount.value = 0
  }
}

async function save() {
  // 开了自动采集却没有任何已开分类轨道:会跑空轮,提醒但不拦(用户可能稍后再配关注)
  if (cfg.value.enabled && trackCount.value === 0) {
    ElMessage.warning('已开启自动采集,但还没有企业开启分类监控,会跑空轮。请先到「关注企业」勾选分类。')
  }
  saving.value = true
  try {
    const res = await saveCompanySchedule(cfg.value)
    cfg.value = { ...cfg.value, ...(res.config || {}) }
    nextRunAt.value = res.next_run_at || ''
    ElMessage.success('配置已保存,调度已按新设置生效。')
  } catch (e) {
    ElMessage.error('保存失败,请重试')
  } finally {
    saving.value = false
  }
}

async function runNow() {
  running.value = true
  try {
    const res = await runCompanyScheduleNow()
    // 展示下发/跳过详情,让用户明确这轮实际排了多少任务
    const parts = [res.message || '已下发采集任务']
    ElMessage({ message: parts.join(''), type: res.dispatched ? 'success' : 'warning',
                duration: 5000 })
  } catch (e) {
    ElMessage.error('触发失败,请重试')
  } finally {
    running.value = false
  }
}

// —— 播报记录 ——
const logs = ref([])
const logsLoading = ref(false)
const testing = ref(false)
const resendingId = ref(0)
const textDlg = ref(false)     // 查看全文弹窗
const curLog = ref(null)

// 来源类型 → 中文标签 + 标签色(前端展示用)
const SOURCE_MAP = {
  company: { label: '岗位变动', type: 'warning' },
  alert: { label: '告警', type: 'danger' },
  test: { label: '测试', type: 'info' },
  resend: { label: '重发', type: 'primary' },
}
function sourceLabel(s) { return (SOURCE_MAP[s] || { label: s }).label }
function sourceType(s) { return (SOURCE_MAP[s] || { type: 'info' }).type }

async function loadLogs() {
  logsLoading.value = true
  try {
    const res = await getBroadcastLogs()
    logs.value = res.items || []
  } catch (e) {
    // 拦截器已提示
  } finally {
    logsLoading.value = false
  }
}

async function doTest() {
  testing.value = true
  try {
    const res = await testBroadcast()
    ElMessage({ message: res.message, type: res.ok ? 'success' : 'warning',
                duration: 5000 })
    await loadLogs()
  } catch (e) {
    ElMessage.error('测试发送失败')
  } finally {
    testing.value = false
  }
}

async function doResend(row) {
  resendingId.value = row.id
  try {
    const res = await resendBroadcast(row.id)
    ElMessage({ message: res.message, type: res.ok ? 'success' : 'warning' })
    await loadLogs()
  } catch (e) {
    ElMessage.error('重发失败')
  } finally {
    resendingId.value = 0
  }
}

function viewText(row) {
  curLog.value = row
  textDlg.value = true
}

// 播报记录里的目标群 chat_id 串 → 群名(尽量显示名字,查不到的退回 id)
function logChatsLabel(raw) {
  const ids = (raw || '').split(',').map((s) => s.trim()).filter(Boolean)
  if (!ids.length) return '所有群'
  return ids.map((id) => chatName(id)).join('、')
}

const { refresh: loadDashboard } = usePolling(fetchDashboard, 0)
onMounted(() => { load(); loadLogs(); loadBotChats() })
</script>

<template>
  <div class="page">
    <div class="page-title">自动采集</div>

    <!-- 概况数字卡 -->
    <ScheduleOverview :overview="overview" />

    <!-- 任务队列已移到「采集中心」页顶部的统一队列,这里只保留节点状态面板 -->
    <CompanyNodePanel v-if="!isDesktop" :nodes="nodes" />

    <!-- 企业采集概览:每个关注企业的岗位数/最近采集/是否久未更新 -->
    <div class="card table-card">
      <div class="card-head">
        <span class="card-title">企业采集概览</span>
        <span class="status-word">共 {{ brands.length }} 个关注企业</span>
      </div>
      <el-table :data="brands" style="width: 100%" max-height="320">
        <el-table-column label="企业" min-width="180">
          <template #default="{ row }">
            <span class="brand-name">{{ row.brand_name || row.brand_id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="监控分类" min-width="140">
          <template #default="{ row }">
            <span class="muted-text">
              {{ (row.enabled_positions || []).map(p => p.name).join('、') || '未开分类' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="岗位数" width="80" align="center">
          <template #default="{ row }">{{ row.last_job_count || 0 }}</template>
        </el-table-column>
        <el-table-column label="最近采集" width="160">
          <template #default="{ row }">
            <span :class="brandStale(row) ? 'stale-text' : 'muted-text'">
              {{ row.last_collect_at ? String(row.last_collect_at).replace('T',' ').slice(0,16) : '尚未采集' }}
            </span>
          </template>
        </el-table-column>
        <template #empty>
          <div class="empty">还没关注任何企业。到「关注企业」页添加并勾选分类。</div>
        </template>
      </el-table>
    </div>

    <div class="card" v-loading="loading">
      <div class="card-head">
        <span class="card-title">定时采集配置</span>
        <div class="head-actions">
          <span v-if="cfg.enabled && nextRunAt" class="status-word">
            下次运行:{{ nextRunAt }}
          </span>
          <el-button :icon="Refresh" circle size="small" @click="load" />
        </div>
      </div>

      <el-form label-width="120px" class="sched-form">
        <el-form-item label="自动采集">
          <el-switch v-model="cfg.enabled" />
          <span class="form-tip inline">
            开启后按下方频率到点遍历「关注企业」里已开分类的轨道,逐个下发采集任务。
          </span>
        </el-form-item>

        <el-form-item label="频率">
          <el-radio-group v-model="cfg.mode">
            <el-radio value="daily">每天固定时刻</el-radio>
            <el-radio value="every_days">每隔几天</el-radio>
            <el-radio value="interval">每隔几小时</el-radio>
          </el-radio-group>
          <span class="form-tip inline">
            当前 {{ trackCount }} 个分类轨道,预计一轮耗时 {{ estimateText || '—' }}。
          </span>
        </el-form-item>

        <el-form-item v-if="cfg.mode === 'daily'" label="每天几点">
          <el-time-picker v-model="dailyTime" format="HH:mm"
            placeholder="选择时间" style="width: 160px" />
          <span class="form-tip inline">建议凌晨低峰期,减少对账号的影响。</span>
        </el-form-item>

        <el-form-item v-else-if="cfg.mode === 'every_days'" label="每隔几天">
          <el-input-number v-model="cfg.interval_days" :min="1" :max="90"
            :step="1" />
          <span class="form-tip inline">天,在下方时刻那一刻跑(1~90 天)。</span>
          <div style="width:100%;margin-top:8px">
            <span style="margin-right:8px;color:#606266">采集时刻</span>
            <el-time-picker v-model="dailyTime" format="HH:mm"
              placeholder="选择时间" style="width: 160px" />
            <span class="form-tip inline">建议凌晨低峰期。首次以「今天该时刻」为锚点顺延。</span>
          </div>
        </el-form-item>

        <el-form-item v-else label="间隔小时">
          <el-input-number v-model="cfg.interval_hours" :min="1" :max="168"
            :step="1" />
          <span class="form-tip inline">每隔这么多小时跑一轮(1~168 小时)。</span>
        </el-form-item>

        <el-form-item v-if="intervalTooShort" label=" ">
          <el-alert type="warning" :closable="false" show-icon
            title="间隔可能短于一轮耗时,任务会堆积。建议调大间隔或减少监控分类。" />
        </el-form-item>

        <el-divider />

        <el-form-item label="变动播报">
          <el-switch v-model="cfg.broadcast" />
          <span class="form-tip inline">
            采完对比上一批,有新增/下架/改动发飞书群;下架比例异常会改发告警提醒复核。
          </span>
        </el-form-item>

        <el-form-item v-if="cfg.broadcast" label="播报群">
          <div class="chats-box">
            <div class="chats-head">
              <span class="chats-count">
                机器人当前所在 {{ botChats.length }} 个群 ·
                已启用 {{ selectedChats.length || '全部' }}
              </span>
              <el-button link type="primary" size="small"
                @click="selectAllChats">全选</el-button>
              <el-button link type="primary" size="small"
                @click="selectNoneChats">全不选(=发全部)</el-button>
              <el-button :icon="Refresh" size="small" @click="loadBotChats"
                :loading="chatsLoading">刷新</el-button>
            </div>

            <!-- 群复选框列表:实时拉取,退过的群不出现;勾一个即只发选中的群 -->
            <div class="chats-list" v-loading="chatsLoading">
              <el-checkbox-group v-model="selectedChats">
                <el-checkbox v-for="c in botChats" :key="c.chat_id"
                  :value="c.chat_id" class="chat-item">
                  {{ c.name }}
                </el-checkbox>
              </el-checkbox-group>
              <div v-if="!botChats.length && !chatsLoading" class="chats-empty">
                没拉到群。请确认机器人已被拉进群,且应用有「获取群列表」权限。
              </div>
            </div>
            <div class="form-tip">
              一个都不勾 = 发到机器人所在的全部群;勾选后只发选中的群。退过的群不会显示。
            </div>

            <!-- 失效群提醒:配置里选过但机器人已退出的群,发不出去,标红提示清理 -->
            <el-alert v-if="staleChats.length" type="warning" :closable="false"
              show-icon style="margin-top: 8px">
              <template #title>
                有 {{ staleChats.length }} 个已选群机器人已退出(发不出去):
                <span v-for="id in staleChats" :key="id" class="stale-chat">
                  {{ chatName(id) }}
                </span>
                <el-button link type="primary" size="small"
                  @click="clearStaleChats">一键清理</el-button>
              </template>
            </el-alert>
          </div>
        </el-form-item>

        <!-- 播报固定为"整轮汇总→简要提醒+飞书文档"(已去掉旧的按分类发/整轮卡片单选)。
             同企业多个分类的变动聚合成一条,采完静默一段再发,避免拆成多条。 -->
        <el-form-item v-if="cfg.broadcast" label="汇总静默(分钟)">
          <el-input-number v-model="cfg.round_quiet_minutes" :min="2" :max="60"
            :step="1" />
          <span class="form-tip inline">
            同企业最后一个分类采完后,再等这么久没有新分类入库就发汇总(建议 ≥ 任务冷却上限约 3 分钟)。
          </span>
        </el-form-item>

        <el-form-item v-if="cfg.broadcast" label="追写飞书文档">
          <el-switch v-model="cfg.broadcast_doc" />
          <span class="form-tip inline">
            开(推荐):整轮变动按周追写进同一份飞书文档(最新在顶、带时间戳),群里只发精简提醒+链接。
            关:直接每企业发一张完整变动卡片。需飞书应用开通文档权限,未开通会自动降级发卡片。
          </span>
        </el-form-item>

        <el-divider>高级(一般不用改)</el-divider>

        <el-form-item label="单轮任务上限">
          <el-input-number v-model="cfg.max_per_round" :min="1" :max="500" :step="10" />
          <span class="form-tip inline">一轮最多下发这么多任务,超出的下轮再发(防一次灌爆)。</span>
        </el-form-item>

        <el-form-item label="待领超时(分钟)">
          <el-input-number v-model="cfg.stale_pending_minutes" :min="5" :max="1440"
            :step="5" />
          <span class="form-tip inline">任务超这么久没被节点领走就作废(防节点离线恢复后狂采陈旧需求)。</span>
        </el-form-item>

        <el-form-item>
          <el-button type="primary" :loading="saving" @click="save">保存配置</el-button>
          <el-button :icon="Promotion" :loading="running" @click="runNow">
            立即跑一轮
          </el-button>
        </el-form-item>
      </el-form>

      <div class="tip note">
        提示:采集任务由本地采集节点轮询领取执行,任务之间自动冷却 1~3 分钟(防风控)。
        「立即跑一轮」会把所有关注企业的已开分类各排一条任务进队列,节点逐条慢采。
      </div>
    </div>

    <!-- 播报记录:历史播报列表 + 重发 + 测试发送 -->
    <div class="card table-card" style="margin-top: 16px;">
      <div class="card-head">
        <span class="card-title">播报记录</span>
        <div class="head-actions">
          <span class="status-word">共 {{ logs.length }} 条</span>
          <el-button :icon="Refresh" circle size="small" @click="loadLogs" />
          <el-button type="primary" :icon="Promotion" size="small"
            :loading="testing" @click="doTest">测试发送</el-button>
        </div>
      </div>

      <el-table v-loading="logsLoading" :data="logs" style="width: 100%">
        <el-table-column label="时间" width="170">
          <template #default="{ row }">
            <span class="muted-text">{{ row.created_at }}</span>
          </template>
        </el-table-column>
        <el-table-column label="类型" width="90">
          <template #default="{ row }">
            <el-tag :type="sourceType(row.source)" size="small" effect="plain">
              {{ sourceLabel(row.source) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="来源" min-width="160">
          <template #default="{ row }">
            <span>{{ row.source_name || '—' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="发送结果" width="120" align="center">
          <template #default="{ row }">
            <span v-if="row.ok" class="ok-text">成功 · {{ row.sent_count }} 群</span>
            <span v-else class="fail-text">失败</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" align="right">
          <template #default="{ row }">
            <el-tooltip content="查看全文" placement="top">
              <el-button link type="info" :icon="View" @click="viewText(row)" />
            </el-tooltip>
            <el-tooltip content="重发" placement="top">
              <el-button link type="primary" :icon="RefreshRight"
                :loading="resendingId === row.id" @click="doResend(row)" />
            </el-tooltip>
          </template>
        </el-table-column>
        <template #empty>
          <div class="empty">还没有播报记录。有岗位变动时会自动播报,也可点右上「测试发送」验证配置。</div>
        </template>
      </el-table>
    </div>

    <!-- 查看播报全文 -->
    <el-dialog v-model="textDlg" title="播报内容" width="520px">
      <div v-if="curLog" class="log-detail">
        <div class="log-meta">
          <span>{{ curLog.created_at }}</span>
          <span>目标群:{{ logChatsLabel(curLog.target_chats) }}</span>
        </div>
        <pre class="log-text">{{ curLog.text }}</pre>
      </div>
    </el-dialog>
  </div>
</template>

<style src="./page.css"></style>
<style scoped>
.sched-form { max-width: 640px; margin-top: 8px; }
.form-tip { font-size: 12px; color: #a8abb2; line-height: 1.4; }
.form-tip.inline { margin-left: 12px; }
.tip { font-size: 12px; color: #909399; }
.tip.note {
  margin-top: 12px; padding: 10px 14px; background: #f7f8fa;
  border-radius: 6px; line-height: 1.6;
}
.muted-text { font-size: 12px; color: #909399; }
.ok-text { font-size: 12px; color: #16a34a; }
.fail-text { font-size: 12px; color: #dc2626; }
/* 播报群选择区 */
.chats-box { width: 100%; }
.chats-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.chats-count { font-size: 13px; color: #606266; margin-right: 4px; }
.chats-list {
  margin-top: 8px; padding: 10px 12px; border: 1px solid #ebeef5;
  border-radius: 6px; background: #fafafa; max-height: 220px; overflow-y: auto;
}
.chats-list :deep(.el-checkbox-group) {
  display: flex; flex-direction: column; gap: 6px;
}
.chat-item { margin-right: 0; height: auto; }
.chats-empty { font-size: 12px; color: #909399; padding: 6px 0; }
.stale-chat {
  display: inline-block; margin: 0 4px; padding: 0 6px;
  background: #fef0f0; color: #dc2626; border-radius: 4px; font-size: 12px;
}
.log-detail { display: flex; flex-direction: column; gap: 10px; }
.log-meta {
  display: flex; justify-content: space-between; gap: 12px;
  font-size: 12px; color: #909399;
}
.log-text {
  margin: 0; padding: 12px; background: #f7f8fa; border-radius: 6px;
  font-size: 13px; line-height: 1.6; white-space: pre-wrap; word-break: break-word;
  max-height: 420px; overflow-y: auto; font-family: inherit;
}
/* 仪表盘:任务队列(主)+ 节点(侧)并排 */
.dash-row { display: flex; gap: 16px; margin: 16px 0; align-items: flex-start; }
.dash-col-main { flex: 1 1 60%; min-width: 0; }
.dash-col-side { flex: 1 1 40%; min-width: 0; }
.dash-row :deep(.card) { margin: 0; }
.brand-name { font-size: 13px; color: #303133; font-weight: 500; }
.stale-text { font-size: 12px; color: #d97706; }
@media (max-width: 900px) {
  .dash-row { flex-direction: column; }
  .dash-col-main, .dash-col-side { flex: 1 1 100%; width: 100%; }
}
</style>
