<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { workspaceForPath, prefetchRoute } from '../nav'

const route = useRoute()
const router = useRouter()
const group = computed(() => workspaceForPath(route.path))
const active = computed({
  get: () => route.path.replace(/\/+$/, ''),
  set: path => {
    if (path === active.value || !group.value?.pages.some(page => page.path === path)) return
    return router.push({ path })
  },
})
</script>

<template>
  <nav v-if="group" class="workspace-tabs" :aria-label="group.label">
    <el-tabs v-model="active">
      <el-tab-pane v-for="page in group.pages" :key="page.key" :name="page.path" :label="page.label">
        <template #label><span @pointerenter="prefetchRoute(page.path)">{{ page.label }}</span></template>
      </el-tab-pane>
    </el-tabs>
  </nav>
</template>

<style scoped>
.workspace-tabs { flex: 0 0 auto; padding: var(--s-3) var(--gutter) 0; }
</style>
