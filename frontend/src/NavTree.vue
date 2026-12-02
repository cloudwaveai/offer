<script setup>
// 递归导航节点:大类/平台显示为可折叠标题,叶子显示为可点击链接。
// 通过 depth 控制层级缩进,自身递归渲染 children。
import { ref } from 'vue'

const props = defineProps({
  node: { type: Object, required: true },
  depth: { type: Number, default: 0 },
})

// 分支节点默认展开
const open = ref(true)
function toggle() {
  open.value = !open.value
}

const indent = (d) => `${8 + d * 12}px`
</script>

<template>
  <!-- 叶子:路由链接 -->
  <router-link
    v-if="node.path"
    :to="node.path"
    class="nav-item"
    active-class="active"
    :style="{ paddingLeft: indent(depth) }"
  >
    {{ node.label }}
  </router-link>

  <!-- 分支:可折叠标题 + 递归子节点 -->
  <div v-else class="nav-branch">
    <div class="branch-label" :style="{ paddingLeft: indent(depth) }" @click="toggle">
      <svg class="chev" :class="{ open }" viewBox="0 0 24 24" width="13" height="13"
           fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M6 9l6 6 6-6" />
      </svg>
      <span>{{ node.label }}</span>
    </div>
    <div v-show="open" class="branch-children">
      <NavTree v-for="c in node.children" :key="c.key" :node="c" :depth="depth + 1" />
    </div>
  </div>
</template>

<style scoped>
.nav-item {
  display: block;
  padding: 8px 12px;
  border-radius: 7px;
  font-size: 14px;
  cursor: pointer;
  text-decoration: none;
  transition: background 0.12s, color 0.12s;
  color: var(--muted);
}
.nav-item:hover { background: #f3f4f5; color: var(--ink); }
.nav-item.active { background: var(--accent-soft); color: var(--accent); font-weight: 600; }

.branch-label {
  display: flex; align-items: center; gap: 6px;
  padding: 7px 12px;
  font-size: 13px; font-weight: 600; color: #7c828d;
  cursor: pointer; user-select: none; border-radius: 7px;
}
.branch-label:hover { background: #f3f4f5; color: var(--ink); }
.chev { flex-shrink: 0; transition: transform 0.15s ease; transform: rotate(-90deg); }
.chev.open { transform: rotate(0deg); }
.branch-children { display: flex; flex-direction: column; gap: 2px; }
</style>
