<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { Monitor, Setting, User, OfficeBuilding, DataAnalysis } from '@element-plus/icons-vue'
import { leafRoutes, navTree, prefetchRoute, workspaceGroups, workspaceForPath, workspaceDestination } from '../nav'
import { desktopState, showWorkspace } from '../desktop'
import UserMenu from './UserMenu.vue'
const desktop = window.__offerDesktop === true
const route = useRoute()
const external = computed(() => desktop && desktopState.active !== 'manage')
const activeGroup = computed(() => workspaceForPath(route.path)?.key)
const views = workspaceGroups
const settingsViews = leafRoutes(navTree.filter(group => group.key === 'desktop'))
const icons = { talent: User, company: OfficeBuilding, opinion: DataAnalysis }
</script>

<template>
  <nav class="rail" :class="{ external }" aria-label="主导航">
    <UserMenu />
    <div class="rail-sep"></div>
    <router-link to="/collect" class="nav" :class="{ 'is-active': external }" @click="showWorkspace" @pointerenter="prefetchRoute('/collect')" @focus="prefetchRoute('/collect')">
      <el-icon class="nav-icon"><Monitor /></el-icon><span class="nav-name">采集</span>
    </router-link>
    <router-link v-for="view in views" :key="view.key" :to="workspaceDestination(view, route)" class="nav" :class="{ 'is-active': !external && activeGroup === view.key }" :aria-current="!external && activeGroup === view.key ? 'page' : undefined" :title="view.label" @click="showWorkspace" @pointerenter="prefetchRoute(view.path)" @focus="prefetchRoute(view.path)">
      <el-icon v-if="icons[view.key]" class="nav-icon"><component :is="icons[view.key]" /></el-icon>
      <span class="nav-name">{{ view.label }}</span>
    </router-link>
    <router-link v-for="view in settingsViews" :key="view.key" :to="view.path" class="nav" @click="showWorkspace" @pointerenter="prefetchRoute(view.path)" @focus="prefetchRoute(view.path)"><el-icon class="nav-icon"><Setting /></el-icon><span class="nav-name">设置</span></router-link>
  </nav>
</template>

<style scoped>
/* Visual styles reused from luyin/ChannelRail.vue. */
.rail {
  display: flex;
  flex-direction: column;
  gap: var(--s-1);

  width: var(--w-rail);
  height: 100%;
  padding: var(--s-2) var(--s-3) var(--s-3);
}

.rail-sep {
  flex: 0 0 auto;
  height: 20px;
}

.nav {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: var(--s-3);
  height: 46px;
  padding: 0 var(--s-4);
  border-radius: var(--r-sm);
  color: var(--c-text-secondary);
  font-size: var(--t-base);
  text-decoration: none;

  white-space: nowrap;
  overflow: hidden;
  transition: background var(--dur-base), box-shadow var(--dur-base), color var(--dur-base);
}

.nav:hover {
  background: var(--c-bg-elevated);
  color: var(--c-text-primary);
  box-shadow: var(--shadow-sm);
}

.rail:not(.external) .nav.router-link-active, .nav.is-active {
  background: var(--c-accent-subtle);
  color: var(--c-accent);
  font-weight: var(--fw-semibold);
}

.nav-icon {
  flex: 0 0 auto;
  width: 20px;
  font-size: 18px;
}

.nav-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.nav-badge {
  flex: 0 0 auto;
  min-width: 20px;
  height: 20px;
  padding: 0 var(--s-2);
  border-radius: var(--r-full);
  background: var(--c-bg-inset);
  border: 0;
  color: var(--c-text-secondary);
  font-family: var(--f-mono);
  font-size: var(--t-xs);
  font-weight: var(--fw-semibold);
  text-align: center;
  line-height: 18px;
}

.nav.router-link-active .nav-badge {
  background: var(--c-accent);
  color: var(--c-accent-fg);
}
</style>
