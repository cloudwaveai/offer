<script setup>
import { computed } from 'vue'
import api from '../api'
import { useSavedPostImages } from '../composables/useSavedPostImages'
const props = defineProps({ postId: { type: Number, required: true }, media: { type: Array, default: () => [] },
  taskId: { type: Number, default: null }, compact: Boolean })
const { state } = useSavedPostImages(computed(() => props.postId), computed(() => props.media), api, URL, computed(() => props.taskId))
const previews = computed(() => state.items.map(item => item.url).filter(Boolean))
const visibleItems = computed(() => props.compact
  ? [state.items.find(item => item.url) || state.items[0]].filter(Boolean) : state.items)
function unavailable(item) {
  if(item.status==='saved')return '本地图片不可用'
  return {not_visible:'本次未显示',not_matched:'未匹配可见图片',ambiguous_image:'图片归属不明确',not_observed:'未接收到图片',receive_pending:'图片仍在加载',
    body_unavailable:'响应读取失败',response_failed:'图片加载失败',file_limit:'图片超过大小上限',unsupported_image:'图片格式不支持',
    byte_budget:'图片容量达到上限',resource_limit:'图片数量达到上限',local_save_failed:'本地保存失败',
    capture_limit:'截图达到上限',capture_busy:'截图未完成',page_changed:'页面位置已变化',
    visible_capture_failed:'画面保存失败',visible_capture_timeout:'画面保存超时'}[item.reason] || '本次未保存图片'
}
</script>

<template>
  <div v-if="state.items.length" class="post-images" :class="{ compact }" v-loading="state.loading" @click.stop @dblclick.stop>
    <div v-for="(item, index) in visibleItems" :key="index" class="post-image">
    <el-image v-if="item.url" :src="item.url" fit="contain"
      :preview-src-list="previews" :initial-index="Math.max(0, previews.indexOf(item.url))" preview-teleported :alt="item.kind === 'video_preview' ? '视频封面或静帧' : `配图 ${index + 1}`">
      <template #error><span class="image-unavailable">{{ unavailable(item) }}</span></template>
    </el-image>
    <span v-else class="image-unavailable">{{ unavailable(item) }}</span>
    </div>
    <span v-if="compact && previews.length > 1" class="image-count">{{ previews.length }} 张</span>
    <span v-if="state.error" class="image-error" role="status">{{ state.error }}</span>
  </div>
</template>

<style scoped>
.post-images { display: grid; grid-template-columns: repeat(auto-fill, minmax(120px, 1fr)); gap: var(--s-3); margin-top: var(--s-4); }
.post-image { height: 160px; border-radius: var(--r-sm); background: var(--c-bg-elevated); overflow: hidden; }
.el-image { width: 100%; height: 100%; }
.image-unavailable { display: grid; place-items: center; height: 100%; color: var(--c-text-secondary); font-size: var(--t-sm); }
.image-error { grid-column: 1 / -1; color: var(--c-text-secondary); font-size: var(--t-sm); }
.post-images.compact { display: inline-flex; align-items: center; gap: var(--s-2); margin-top: var(--s-2); }
.compact .post-image { width: 96px; height: 64px; }
.image-count { color: var(--c-text-secondary); font-size: var(--t-xs); }
</style>
