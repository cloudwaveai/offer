<script setup>
import { ref, watch } from 'vue'
import api from '../api'
import { useLatestRequest } from '../composables/useLatestRequest'
const props = defineProps({ platform: { type: String, required: true }, modelValue: { type: String, default: '' } })
const emit = defineEmits(['update:modelValue', 'change'])
const options = ref([]), loading = ref(false), error = ref('')
const request = useLatestRequest()
async function loadKeywords(query = '') {
  const platform = props.platform
  loading.value = true; error.value = ''
  try {
    await request(config => api.get('/desktop/media/keywords', { ...config, silent: true,
      params: { platform, q: query.trim(), page: 1, page_size: 50 } }), result => {
      if (platform === props.platform) options.value = result.items
    }, () => { loading.value = false })
  } catch {
    if (platform === props.platform) { options.value = []; error.value = '关键词读取失败，请重新展开' }
  }
}
function open(visible) { if (visible) void loadKeywords() }
function choose(value) { const word = value || ''; emit('update:modelValue', word); emit('change', word) }
watch(() => props.platform, () => {
  options.value = []; error.value = ''; loading.value = false
  void request(async () => null, () => {})
})
</script>

<template>
  <el-select :model-value="modelValue" class="collection-keyword-filter" placeholder="采集关键词" aria-label="采集关键词"
    clearable filterable remote :remote-method="loadKeywords" :loading="loading" :no-data-text="error || '暂无采集关键词'"
    @visible-change="open" @change="choose">
    <el-option v-for="item in options" :key="item.keyword" :label="item.keyword" :value="item.keyword" />
  </el-select>
</template>

<style scoped>
.collection-keyword-filter { width: 180px; }
</style>
