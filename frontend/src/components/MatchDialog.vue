<script setup>
// 采集↔简历库 关联匹配弹窗(两个页面共用)。
// mode='person':给某简历库人员找采集库候选;mode='candidate':反向。
// 不打分、不调 AI:按命中项(姓/学校/公司/年龄...)列出,命中越多越可能同一人,人工点"关联"确认。
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  matchForPerson, matchForCandidate, createLink, deleteLink,
  linkedOfPerson, linkedOfCandidate,
  aiMatchForPerson, aiMatchForCandidate, matchCompare,
} from '../api'

const props = defineProps({
  modelValue: Boolean,          // 弹窗显隐(v-model)
  mode: String,                 // 'person' | 'candidate'
  personId: Number,             // mode=person 时:简历库人员 id
  personName: String,           // 展示用
  geekId: String,               // mode=candidate 时:采集候选人 geek_id
  candName: String,             // 展示用
})
// linked:关联关系变化(父页面据此刷新);view:查看对面完整信息(父页面负责跳转)
const emit = defineEmits(['update:modelValue', 'linked', 'view'])

// —— 比对面板:点「比对」打开左右两栏对照(锚点吻合/矛盾 + 两边完整原文)——
const compareVisible = ref(false)
const compareLoading = ref(false)
const compareData = ref({ left_name: '', right_name: '', anchors: [], left_full: [], right_full: [] })

// 比对需要 (geek_id, person_id) 一对。两种模式下各从 props/row 凑齐。
function compareRow(row) {
  const geekId = props.mode === 'person' ? row.geek_id : props.geekId
  const personId = props.mode === 'person' ? props.personId : row.person_id
  return { geekId, personId }
}
async function openCompare(row) {
  const { geekId, personId } = compareRow(row)
  compareVisible.value = true
  compareLoading.value = true
  try {
    compareData.value = await matchCompare(geekId, personId)
  } catch (e) {
    // 拦截器已提示
  } finally {
    compareLoading.value = false
  }
}
// 锚点状态对应的样式类(吻合绿/矛盾红/缺失灰)
function anchorClass(status) {
  return status === 'same' ? 'anc-same' : status === 'diff' ? 'anc-diff' : 'anc-miss'
}

const loading = ref(false)
const items = ref([])          // 匹配候选(按命中项排序)
const linked = ref([])         // 已关联清单(直接从关系表查,不走匹配)
const aiLoading = ref(false)   // AI 精判请求中
const aiDone = ref(false)      // 本次是否已做过 AI 精判(控制列显隐)

// AI 精判:对当前同姓候选做语义判定,回填档位/分/理由并按 AI 结果重排。
// 较慢(调云端),点按钮才触发;失败或没配 key 会降级(items 无 ai 字段)。
async function runAiJudge(force = false) {
  aiLoading.value = true
  try {
    const resp = props.mode === 'person'
      ? await aiMatchForPerson(props.personId, force)
      : await aiMatchForCandidate(props.geekId, force)
    items.value = resp.items || []
    syncLinkedFlag()
    aiDone.value = true
    if (items.value.length && !items.value.some((x) => x.ai)) {
      ElMessage.warning('AI 精判未生效(可能未配置或调用失败),仍按规则排序')
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    aiLoading.value = false
  }
}

// 档位对应的标签色
function verdictType(v) {
  if (v === '高度可能') return 'success'
  if (v === '可能') return 'warning'
  if (v === '排除') return 'info'
  return 'primary'   // 存疑
}

// 拉匹配候选(后端按命中项数量降序返回)
async function load() {
  loading.value = true
  try {
    const resp = props.mode === 'person'
      ? await matchForPerson(props.personId)
      : await matchForCandidate(props.geekId)
    items.value = resp.items || []
    // 后端已把历史 AI 精判缓存回填进 items[].ai。只要有任一条判过,就展开 AI 列 +
    // 亮出"重新精判"按钮——已精判的记录直接看到历史档位,不用再点一次"AI 精判"。
    if (items.value.some((x) => x.ai)) {
      aiDone.value = true
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
}

// 拉已关联清单(打开即查,不受匹配算法影响)
async function loadLinked() {
  try {
    const resp = props.mode === 'person'
      ? await linkedOfPerson(props.personId)
      : await linkedOfCandidate(props.geekId)
    linked.value = resp.items || []
  } catch (e) {
    // 拦截器已提示
  }
}

// 匹配候选里已在关联清单中的,标记 linked 让其显示"解除"
function syncLinkedFlag() {
  const keys = new Set(linked.value.map((x) =>
    props.mode === 'person' ? x.geek_id : x.person_id))
  for (const it of items.value) {
    it.linked = keys.has(props.mode === 'person' ? it.geek_id : it.person_id)
  }
}

// 弹窗打开时:先查已关联,再拉匹配候选
watch(() => props.modelValue, async (v) => {
  if (v) {
    items.value = []
    linked.value = []
    aiDone.value = false
    await loadLinked()
    await load()
    syncLinkedFlag()
  }
})

function close() {
  emit('update:modelValue', false)
}

// 从任意一行取 geek_id / person_id(候选表和已关联表的行结构一致)
function rowKeys(row) {
  return {
    geek_id: props.mode === 'person' ? row.geek_id : props.geekId,
    person_id: props.mode === 'person' ? props.personId : row.person_id,
  }
}

// 确认/解除关联(候选表格里的行)。person 模式 row 是采集候选人,candidate 模式 row 是人员
async function toggleLink(row) {
  const { geek_id, person_id } = rowKeys(row)
  try {
    if (row.linked) {
      await deleteLink({ geek_id, person_id })
      row.linked = false
      ElMessage.success('已解除关联')
    } else {
      await createLink({ geek_id, person_id })
      row.linked = true
      ElMessage.success('已关联')
    }
    await loadLinked()      // 刷新已关联清单
    syncLinkedFlag()
    emit('linked')
  } catch (e) {
    // 拦截器已提示
  }
}

// 解除"已关联"清单里的一条
async function unlink(row) {
  const { geek_id, person_id } = rowKeys(row)
  try {
    await deleteLink({ geek_id, person_id })
    ElMessage.success('已解除关联')
    await loadLinked()
    syncLinkedFlag()
    emit('linked')
  } catch (e) {
    // 拦截器已提示
  }
}
</script>

<template>
  <el-dialog :model-value="modelValue" @update:model-value="close"
    :title="mode === 'person' ? `为「${personName}」找采集候选` : `为「${candName}」找简历库候选`"
    width="720px" class="match-dialog" destroy-on-close>
    <!-- 已关联清单:打开即显示当前互相绑定了谁,可直接解除。不受匹配算法影响。 -->
    <div v-if="linked.length" class="linked-box">
      <div class="linked-title">已关联 {{ linked.length }} 项</div>
      <div v-for="row in linked" :key="mode === 'person' ? row.geek_id : row.person_id"
        class="linked-row">
        <span class="linked-name">{{ row.name || '-' }}</span>
        <span class="linked-info">
          {{ mode === 'person'
            ? ([row.school, row.company, row.city].filter(Boolean).join(' / ') || '-')
            : (row.department || '-') }}
        </span>
        <el-button size="small" text type="primary" @click="openCompare(row)">比对</el-button>
        <el-button size="small" type="info" plain @click="unlink(row)">解除</el-button>
      </div>
    </div>

    <div class="match-toolbar">
      <span class="match-hint">
        同姓即列出,命中项越多排越前(一边资料常不全,不苛求全部吻合)。是否关联由你确认。
      </span>
      <el-button size="small" type="primary" :loading="aiLoading"
        :disabled="!items.length" @click="runAiJudge(false)">
        AI 精判
      </el-button>
      <el-button v-if="aiDone" size="small" type="warning" plain :loading="aiLoading"
        :disabled="!items.length" @click="runAiJudge(true)"
        title="无视缓存,强制重新判定这批候选">
        重新精判
      </el-button>
    </div>

    <el-table :data="items" v-loading="loading || aiLoading" class="el-table-v" max-height="380"
      empty-text="没找到同姓候选">
      <!-- AI 精判后才出现:档位标签 + 相似度分 + 理由 -->
      <el-table-column v-if="aiDone" label="AI 判定" width="150">
        <template #default="{ row }">
          <template v-if="row.ai">
            <el-tag :type="verdictType(row.ai.verdict)" size="small" effect="dark">
              {{ row.ai.verdict }} {{ row.ai.score }}
            </el-tag>
            <div class="ai-reason">{{ row.ai.reason }}</div>
          </template>
          <span v-else class="m-info">-</span>
        </template>
      </el-table-column>
      <el-table-column label="姓名" width="92">
        <template #default="{ row }">
          <span class="m-name">{{ mode === 'person' ? row.name : (row.name || '-') }}</span>
        </template>
      </el-table-column>
      <el-table-column label="关键信息" min-width="180">
        <template #default="{ row }">
          <span class="m-info" v-if="mode === 'person'">
            {{ [row.school, row.company, row.city].filter(Boolean).join(' / ') || '-' }}
          </span>
          <span class="m-info" v-else>{{ row.department || '-' }}</span>
        </template>
      </el-table-column>
      <el-table-column label="命中项" min-width="180">
        <template #default="{ row }">
          <span class="m-hit" v-for="h in row.hits" :key="h">{{ h }}</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="130" align="center" fixed="right">
        <template #default="{ row }">
          <el-button size="small" text type="primary" @click="openCompare(row)">比对</el-button>
          <el-button size="small" :type="row.linked ? 'info' : 'primary'"
            :plain="row.linked" @click="toggleLink(row)">
            {{ row.linked ? '解除' : '关联' }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>

    <!-- 比对面板:嵌套弹窗,左采集 / 右简历库,顶部锚点对照 + 下方两栏完整原文 -->
    <el-dialog v-model="compareVisible" width="880px" top="5vh" destroy-on-close
      append-to-body title="资料比对" class="compare-dialog">
      <div v-loading="compareLoading">
        <!-- 锚点对照:逐项吻合(绿)/矛盾(红)/缺失(灰) -->
        <table class="anc-table">
          <thead>
            <tr>
              <th class="anc-h">项</th>
              <th>采集:{{ compareData.left_name || '-' }}</th>
              <th>简历库:{{ compareData.right_name || '-' }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="a in compareData.anchors" :key="a.label" :class="anchorClass(a.status)">
              <td class="anc-h">{{ a.label }}</td>
              <td>{{ a.left }}</td>
              <td>{{ a.right }}</td>
            </tr>
          </tbody>
        </table>
        <!-- 两栏完整原文 -->
        <div class="cmp-cols">
          <div class="cmp-col">
            <div class="cmp-col-title">采集候选人</div>
            <div v-for="(b, i) in compareData.left_full" :key="'l' + i" class="cmp-block">
              <div class="cmp-bt">{{ b.title }}</div>
              <div v-for="(x, j) in b.items" :key="j" class="cmp-line">{{ x }}</div>
            </div>
            <div v-if="!compareData.left_full.length" class="cmp-empty">无采集详情</div>
          </div>
          <div class="cmp-col">
            <div class="cmp-col-title">简历库归纳</div>
            <div v-for="(b, i) in compareData.right_full" :key="'r' + i" class="cmp-block">
              <div class="cmp-bt">{{ b.title }}</div>
              <div v-for="(x, j) in b.items" :key="j" class="cmp-line">{{ x }}</div>
            </div>
            <div v-if="!compareData.right_full.length" class="cmp-empty">无归纳内容</div>
          </div>
        </div>
      </div>
    </el-dialog>
  </el-dialog>
</template>

<style scoped>
.match-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.match-hint { font-size: 12px; color: var(--muted); flex: 1; }
/* AI 理由:档位标签下方小灰字 */
.ai-reason {
  font-size: 11px;
  color: var(--muted);
  margin-top: 3px;
  line-height: 1.3;
}
/* 已关联块:淡绿底,和候选表格区分开 */
.linked-box {
  background: var(--accent-soft);
  border-radius: 6px;
  padding: 8px 12px;
  margin-bottom: 12px;
}
.linked-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
  margin-bottom: 6px;
}
.linked-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 3px 0;
}
.linked-name { font-weight: 600; min-width: 64px; }
.linked-info { flex: 1; font-size: 12px; color: var(--muted); }
.m-name { font-weight: 600; }
.m-info { font-size: 12px; color: var(--muted); }
/* 命中项:小灰绿片,一行内平铺 */
.m-hit {
  display: inline-block;
  font-size: 11px;
  color: var(--accent);
  background: var(--accent-soft);
  border-radius: 4px;
  padding: 1px 6px;
  margin: 0 4px 3px 0;
}
/* —— 比对面板 —— */
.anc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
  margin-bottom: 14px;
}
.anc-table th, .anc-table td {
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
  word-break: break-all;
}
.anc-table th { background: #f5f7fa; font-weight: 600; }
.anc-table .anc-h { width: 84px; font-weight: 600; color: #606266; white-space: nowrap; }
/* 吻合绿 / 矛盾红 / 缺失灰 */
.anc-same td { background: #f0f9eb; }
.anc-diff td { background: #fef0f0; }
.anc-miss td { background: #fafafa; color: #909399; }
.cmp-cols { display: flex; gap: 14px; }
.cmp-col {
  flex: 1;
  min-width: 0;
  max-height: 52vh;
  overflow-y: auto;
  border: 1px solid var(--el-border-color-lighter, #ebeef5);
  border-radius: 6px;
  padding: 10px 12px;
}
.cmp-col-title {
  font-weight: 600;
  font-size: 13px;
  color: var(--accent);
  margin-bottom: 8px;
  position: sticky;
  top: 0;
  background: #fff;
  padding-bottom: 4px;
}
.cmp-block { margin-bottom: 12px; }
.cmp-bt {
  font-size: 12px;
  font-weight: 600;
  color: #303133;
  margin-bottom: 4px;
}
.cmp-line {
  font-size: 12px;
  color: #606266;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  margin-bottom: 3px;
}
.cmp-empty { color: #909399; font-size: 12px; padding: 20px 0; text-align: center; }
</style>
