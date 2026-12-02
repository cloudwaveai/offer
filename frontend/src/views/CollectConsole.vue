<script setup>
// 采集遥控台:网页下发采集任务,本地采集节点常驻轮询领取执行、回传数据。
// 本页不做采集动作(云端碰不到 BOSS 登录态),只写任务 + 轮询看进度。
import { ref } from 'vue'
import { usePolling } from '../composables/usePolling'
import { ElMessage } from 'element-plus'
import { Download, Clock } from '@element-plus/icons-vue'
import { createCollectTask, getCollectNodes, fetchCollectorPackage } from '../api'
import { FILTER_DIMENSIONS, emptyFilters } from '../collectFilters'
import SearchScheduleConfig from '../components/SearchScheduleConfig.vue'
import SearchPlanList from '../components/SearchPlanList.vue'

// 方案列表子组件 ref:用于"存为定时方案"时把当前表单条件带过去打开新建对话框
const planListRef = ref(null)

// 把当前下发表单的条件预填成一个新方案(不直接落库,弹对话框让用户确认命名再存)
function saveAsPlan() {
  if (!form.value.keyword.trim()) {
    ElMessage.warning('请先填写搜索关键词,再存为定时方案')
    return
  }
  const flt = {}
  for (const d of dimensions) {
    const v = filters.value[d.key]
    if (d.multi ? (v && v.length) : v) flt[d.key] = v
  }
  planListRef.value?.openCreateWith({
    name: '', keyword: form.value.keyword.trim(),
    target_count: form.value.target_count,
    auto_detail: form.value.auto_detail,
    unlimited_job: form.value.unlimited_job,
    target_node: form.value.target_node || '',
    filters: flt, enabled: true,
  })
}

// —— 下发表单 ——
// 关键词/翻页/抓详情是固定项;9 个筛选维度按 FILTER_DIMENSIONS 动态渲染,值放 filters。
const form = ref({
  keyword: '',
  // 目标净人数:结果驱动主参数。采够这么多【净数据入库】就停,或脏比例≥50%(最小起算24)
  // 熔断。取代旧"翻页数"——同筛选老出同一批人,改成按结果采、够数/超脏就停。
  target_count: 20,
  // 抓详情默认开启:列表摘要信息太薄,完整工作/项目/教育经历要点开候选人才拿得到。
  // 详情抓取全程复用同一条连接、只切监听目标、逐人之间有真人级长停顿(见 browser.py
  // _collect_details),不重建 iframe、不高频请求,风控风险可控。需要快采时再手动关。
  auto_detail: true,
  unlimited_job: true, // 搜索前点"不限职位",默认开(搜全量,不被限定在单一岗位)
  target_node: '',     // 派给哪个节点(空=不指定,任意有能力的节点领)
})
const filters = ref(emptyFilters())
const dimensions = FILTER_DIMENSIONS
const submitting = ref(false)
const downloading = ref(false) // 下载采集节点中
const isDesktop = window.__offerDesktop === true

// 下载采集节点 zip:后端打包,只含代码+空模板,不含密钥/登录态
async function downloadCollector() {
  downloading.value = true
  // 包约16MB,axios 要在内存里整包下完才触发保存,期间浏览器无原生进度条。
  // 先给个"正在下载"提示,避免用户以为没反应(下完前按钮也在转圈)。
  ElMessage.info('正在打包下载采集节点(约16MB),请稍候…')
  try {
    const blob = await fetchCollectorPackage()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'collector-node.zip'
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 10000)
    ElMessage.success('下载完成,解压后按说明填 config.toml')
  } catch (e) {
    // 拦截器已提示
  } finally {
    downloading.value = false
  }
}

// —— 节点列表 ——(任务队列已移到采集中心统一队列,本页只保留下发表单 + 节点)
const nodes = ref([])            // 所有采集节点(含在线状态、能力)

// 在线节点数(顶部概览用)
const onlineCount = () => nodes.value.filter((n) => n.online).length
// 招聘能力(recruit)的在线节点,供 search 任务派单下拉
const recruitNodes = () => nodes.value.filter(
  (n) => n.online && (n.caps || '').includes('recruit'))
// 能力标签 → 中文
function capsText(caps) {
  const map = { recruit: '招聘', company: '企业监控' }
  return (caps || '').split(',').filter(Boolean)
    .map((c) => map[c.trim()] || c.trim()).join(' / ')
}

// 下发一条采集任务
async function submit() {
  if (!form.value.keyword.trim()) {
    ElMessage.warning('请填写搜索关键词')
    return
  }
  submitting.value = true
  try {
    // 固定项 + 9 个筛选维度;空值(''/[])一律不传,让后端/节点当未选处理
    const payload = {
      keyword: form.value.keyword.trim(),
      target_count: form.value.target_count,
      auto_detail: form.value.auto_detail,
      unlimited_job: form.value.unlimited_job,
      target_node: form.value.target_node || '',  // 空=不指定
    }
    for (const d of dimensions) {
      const v = filters.value[d.key]
      if (d.multi ? (v && v.length) : v) payload[d.key] = v
    }
    await createCollectTask(payload)
    ElMessage.success(isDesktop ? '任务已加入队列，软件会自动采集' : '任务已下发,本地节点在线时会自动采集')
    await refresh()
  } catch (e) {
    // 错误提示已由 api 拦截器统一弹出
  } finally {
    submitting.value = false
  }
}

// 拉节点状态(轮询调用)。任务队列已移到采集中心统一队列,这里只管节点。
async function loadNodes(options) {
  try {
    const n = await getCollectNodes(options)
    if (!options.signal.aborted) nodes.value = n.items || []
  } catch (e) {
    // 静默:轮询失败不打扰,下次再试
  }
}

// 时间戳截到分钟,列表更清爽
function fmtTime(t) {
  if (!t) return '-'
  return String(t).replace('T', ' ').slice(5, 16)
}

const { refresh } = isDesktop ? { refresh: async () => {} } : usePolling(loadNodes, 0)
</script>

<template>
  <div class="content-inner">
    <!-- 下发任务 -->
    <section class="card collect-card">
      <div class="card-head">
        <span class="card-title">{{ isDesktop ? '采集任务' : '下发采集任务' }}</span>
        <!-- 节点概览:在线数;悬浮/下方列表看每个节点 -->
        <span v-if="!isDesktop" class="node-pill" :class="onlineCount() ? 'online' : 'offline'">
          <span class="node-dot"></span>
          {{ onlineCount() ? `${onlineCount()} 个节点在线` : '无节点在线' }}
        </span>
        <!-- 下载采集节点:采集靠本地节点执行,离线时先下载安装 -->
        <el-button class="dl-node" size="small" :icon="Download"
          v-if="!isDesktop" :loading="downloading" @click="downloadCollector">下载采集节点</el-button>
      </div>

      <!-- @submit.prevent:拦掉原生表单提交,回车只走 @keyup.enter 下发,不刷新整页 -->
      <el-form :model="form" class="collect-form" label-position="top" @submit.prevent>
        <!-- 主字段行:关键词占宽,目标人数/抓详情跟随,视觉重心 -->
        <div class="form-primary">
          <el-form-item label="搜索关键词" class="fi-keyword">
            <el-input v-model="form.keyword" size="large"
              @keyup.enter="submit" />
          </el-form-item>
          <el-form-item label="目标人数" class="fi-pages">
            <el-input-number v-model="form.target_count" :min="1" :max="100" size="large"
              controls-position="right" />
          </el-form-item>
          <el-form-item label="抓取详情" class="fi-detail">
            <div class="detail-switch">
              <el-switch v-model="form.auto_detail" />
              <span class="field-hint">点开抓工作/项目/教育经历,更全但更慢</span>
            </div>
          </el-form-item>
          <el-form-item label="不限职位" class="fi-detail">
            <div class="detail-switch">
              <el-switch v-model="form.unlimited_job" />
              <!-- 默认开:搜全量。关掉时会沿用 BOSS 当前职位类别,定向搜某类岗位才关 -->
              <span class="field-hint">默认开,搜全量;关掉则限定在某职位类别</span>
            </div>
          </el-form-item>
          <el-form-item v-if="!isDesktop" label="派给节点" class="fi-detail">
            <!-- 多节点管理:指定哪台机执行。不选=任意在线招聘节点领 -->
            <el-select v-model="form.target_node" clearable placeholder="不指定"
              style="width: 160px">
              <el-option v-for="n in recruitNodes()" :key="n.node_id"
                :label="n.hostname || n.node_id" :value="n.node_id" />
            </el-select>
          </el-form-item>
        </div>

        <!-- 筛选维度:自适应网格,9 个下拉紧凑排布 -->
        <div class="form-section-label">筛选条件<span class="opt-hint">(可选,不选即不限)</span></div>
        <div class="filter-grid">
          <el-form-item v-for="d in dimensions" :key="d.key" :label="d.label">
            <el-select v-model="filters[d.key]" :multiple="d.multi" clearable
              collapse-tags collapse-tags-tooltip placeholder="不限" style="width: 100%">
              <el-option v-for="opt in d.options" :key="opt" :label="opt" :value="opt" />
            </el-select>
          </el-form-item>
        </div>

        <!-- 底部操作条:提示 + 下发按钮 -->
        <div class="form-footer">
          <span class="footer-tip">
            {{ isDesktop ? '任务已加入队列，登录招聘账号后由软件自动采集。' : '下发后进入队列,本地采集节点(先起浏览器登录 BOSS 并运行守护)自动领取执行。' }}
          </span>
          <!-- 存为定时方案:把当前条件保存成方案,交给下方定时器到点自动轮采 -->
          <el-button size="large" :icon="Clock" @click="saveAsPlan">存为定时方案</el-button>
          <el-button type="primary" size="large" :loading="submitting" @click="submit">
            {{ isDesktop ? '开始采集' : '下发任务' }}
          </el-button>
        </div>
      </el-form>
    </section>

    <!-- 任务队列已移到「采集中心」页顶部的统一队列(两条采集线合并展示),本页不再单列 -->

    <!-- 定时轮采:配置卡(总开关/频率/时间)+ 搜索方案列表(要轮采哪些条件) -->
    <SearchScheduleConfig />
    <SearchPlanList ref="planListRef" />

    <!-- 采集节点列表:多节点管理,看每台机在线状态 + 能力 -->
    <section v-if="!isDesktop" class="card table-card">
      <div class="card-head">
        <span class="card-title">采集节点</span>
        <span class="count-badge">{{ onlineCount() }}/{{ nodes.length }} 在线</span>
      </div>
      <el-table :data="nodes" class="el-table-v"
        :empty-text="isDesktop ? '采集服务正在启动' : '还没有节点上报。下载采集节点、填好 config.toml 并运行守护后,这里会出现。'">
        <el-table-column label="节点" min-width="160">
          <template #default="{ row }">
            <span class="node-name">{{ row.hostname || row.node_id }}</span>
            <span class="node-id-sub">{{ row.node_id }}</span>
          </template>
        </el-table-column>
        <el-table-column label="能力" width="160">
          <template #default="{ row }">
            <el-tag size="small" effect="plain">{{ capsText(row.caps) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <span class="task-status" :class="row.online ? 'st-done' : 'st-pending'">
              <span class="st-dot"></span>{{ row.online ? '在线' : '离线' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="最后心跳" width="120" align="right">
          <template #default="{ row }">
            <span class="time-cell">{{ fmtTime(row.last_seen) }}</span>
          </template>
        </el-table-column>
      </el-table>
    </section>

  </div>
</template>

<style src="./page.css"></style>
<style scoped>
/* 下载采集节点按钮:紧跟指示灯右侧 */
.dl-node { margin-left: 10px; }

/* ===== 节点在线指示灯:胶囊 pill ===== */
.node-pill {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 4px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1.6;
}
.node-pill .node-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.node-pill.online {
  color: var(--accent);
  background: var(--accent-soft);
}
.node-pill.online .node-dot {
  background: var(--accent);
  /* 在线态呼吸脉冲:淡淡外扩,克制不刺眼 */
  box-shadow: 0 0 0 0 rgba(47, 111, 79, 0.4);
  animation: node-pulse 2s ease-out infinite;
}
.node-pill.offline {
  color: #8a94a6;
  background: #f2f3f5;
}
.node-pill.offline .node-dot {
  background: #c0c4cc;
}
@keyframes node-pulse {
  0% { box-shadow: 0 0 0 0 rgba(47, 111, 79, 0.35); }
  70% { box-shadow: 0 0 0 5px rgba(47, 111, 79, 0); }
  100% { box-shadow: 0 0 0 0 rgba(47, 111, 79, 0); }
}

/* ===== 下发表单 ===== */
.collect-form :deep(.el-form-item__label) {
  font-size: 12px;
  color: var(--muted);
  font-weight: 500;
  padding-bottom: 4px;
}

/* 主字段行:关键词占主宽,翻页/抓详情跟随 */
.form-primary {
  display: flex;
  gap: 18px;
  align-items: flex-end;
  flex-wrap: wrap;
}
.form-primary .el-form-item { margin-bottom: 0; }
.fi-keyword { flex: 1 1 260px; min-width: 220px; }
.fi-keyword :deep(.el-input) { width: 100%; }
.fi-pages { flex: 0 0 auto; }
.fi-detail { flex: 0 0 auto; }
.detail-switch { display: flex; align-items: center; height: 40px; }

/* 分节标题:分隔主字段与筛选网格 */
.form-section-label {
  margin: 20px 0 12px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  font-size: 13px;
  font-weight: 600;
  color: #4b5563;
}
.opt-hint { font-weight: 400; font-size: 12px; color: var(--muted); margin-left: 6px; }

/* 筛选网格:自适应多列,紧凑 */
.filter-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
  gap: 4px 16px;
}
.filter-grid .el-form-item { margin-bottom: 12px; }

/* 底部操作条:提示靠左,按钮靠右 */
.form-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  flex-wrap: wrap;
}
.footer-tip { font-size: 12px; color: var(--muted); line-height: 1.6; flex: 1; min-width: 220px; }
.form-footer .el-button { min-width: 108px; }

/* ===== 任务队列表格 ===== */
/* 分页条:靠右,与表格留点间距 */
.task-pager { display: flex; justify-content: flex-end; margin-top: 12px; }
.kw-cell { font-weight: 500; color: #374151; }
/* 节点列表:名称 + 灰色小字 node_id */
.node-name { font-weight: 500; color: #374151; }
.node-id-sub { display: block; font-size: 11px; color: #c0c4cc; font-family: monospace; }
.param-cell { font-size: 12px; color: var(--muted); }
.result-cell { font-size: 12px; color: #4b5563; }
.time-cell { font-size: 12px; color: #9ca3af; font-variant-numeric: tabular-nums; }
.ingest-num { font-weight: 600; color: var(--accent); font-variant-numeric: tabular-nums; }
.ingest-num.zero { color: #c0c4cc; font-weight: 400; }
/* 入库数可点:下划线提示,鼠标手形 */
.ingest-num.clickable { cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.ingest-num.clickable:hover { filter: brightness(1.15); }

/* 采集人弹窗:姓名可跳详情 + 在库/已删标签 */
.cand-name.linkable { color: var(--accent); cursor: pointer; }
.cand-name.linkable:hover { text-decoration: underline; }
.cand-lib { font-size: 12px; color: #1f9254; }
.cand-lib.gone { color: #c0c4cc; }

/* 状态:圆点 + 文字,各态配色;采集中脉冲 */
.task-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 500;
}
.task-status .st-dot { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.task-status.st-pending { color: #8a94a6; }
.task-status.st-pending .st-dot { background: #c0c4cc; }
.task-status.st-running { color: #2f7ac9; }
.task-status.st-running .st-dot {
  background: #2f7ac9;
  animation: node-pulse-blue 1.4s ease-out infinite;
}
.task-status.st-done { color: #1f9254; }
.task-status.st-done .st-dot { background: #1f9254; }
.task-status.st-failed { color: #d64545; }
.task-status.st-failed .st-dot { background: #d64545; }
@keyframes node-pulse-blue {
  0% { box-shadow: 0 0 0 0 rgba(47, 122, 201, 0.4); }
  70% { box-shadow: 0 0 0 4px rgba(47, 122, 201, 0); }
  100% { box-shadow: 0 0 0 0 rgba(47, 122, 201, 0); }
}
</style>
