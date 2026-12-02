<script setup>
import { computed, onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ChannelRail from './components/ChannelRail.vue'
import TopBar from './components/TopBar.vue'
import WorkspaceTabs from './components/WorkspaceTabs.vue'
import { desktopState, authUser, showWorkspace } from './desktop'
import api from './api'
import { usePolling } from './composables/usePolling'

const desktop = window.__offerDesktop === true
const route = useRoute()
const rail = ref(null), top = ref(null)
const external = computed(() => desktop && desktopState.active !== 'manage')
let observer, unsubscribe
usePolling(async options => { authUser.value = await api.get('/desktop/auth/me', options) }, 60000,
  { immediate: false, enabled: () => desktop })
function layout() {
  window.offerDesktop?.layout({ railWidth: rail.value?.offsetWidth || 0, headerHeight: top.value?.offsetHeight || 0 })
}
watch(() => route.fullPath, showWorkspace)
onMounted(() => {
  unsubscribe = window.offerDesktop?.onState(state => Object.assign(desktopState, state))
  observer = new ResizeObserver(layout)
  if (rail.value) observer.observe(rail.value)
  if (top.value) observer.observe(top.value)
  layout()
})
onBeforeUnmount(() => { observer?.disconnect(); unsubscribe?.(); showWorkspace() })
</script>

<template>
  <div class="app-layout" :class="{ desktop, external }">
    <aside ref="rail" class="rail"><ChannelRail /></aside>
    <div class="main">
      <header v-show="external" ref="top" class="topbar"><TopBar /></header>
      <WorkspaceTabs v-if="!external" />
      <main class="body"><router-view v-if="!external" /></main>
    </div>
  </div>
</template>

<style scoped>
.app-layout { display: grid; grid-template-columns: var(--w-rail) minmax(0, 1fr); height: 100%; background: var(--c-bg-canvas); }
.rail { min-height: 0; background: var(--c-bg-panel); }
.main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.topbar { flex: 0 0 auto; background: var(--c-bg-canvas); }
.body { flex: 1; min-height: 0; min-width: 0; overflow: auto; position: relative; background: var(--c-bg-canvas); }
</style>
