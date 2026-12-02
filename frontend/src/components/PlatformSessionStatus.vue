<script setup>
import { computed } from 'vue'
const props = defineProps({ login: { type: Object, default: () => ({}) }, requiresLogin: { type: Boolean, default: true } })
const labels = { logged_in: '已登录', logged_out: '未登录', saved: '未确认登录', verification: '需验证', unknown: '未确认登录' }
const label = computed(() => !props.requiresLogin && ['unknown', 'logged_out', undefined].includes(props.login.state)
  ? '可免登录' : labels[props.login.state] || labels.unknown)
const date = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : ''
const title = computed(() => [props.login.state === 'saved' && '仅检测到本地登录信息，尚未确认有效',
  props.login.checked_at && '最近检查：' + date(props.login.checked_at),
  props.login.last_confirmed_at && '上次确认登录：' + date(props.login.last_confirmed_at),
  props.login.expires_at && '会话预计到期：' + date(props.login.expires_at)].filter(Boolean).join('\n'))
</script>

<template>
  <span class="session-status" :class="login.state" :title="title" role="status">{{ label }}<time v-if="login.checked_at" class="session-time" :datetime="login.checked_at">{{ date(login.checked_at) }}</time></span>
</template>

<style scoped>
.session-status { display: inline-flex; align-items: center; flex-wrap: wrap; gap: var(--s-2); color: var(--c-text-secondary); font-size: var(--t-sm); }
.session-status::before { content: ''; width: 6px; height: 6px; flex: 0 0 auto; border-radius: var(--r-full); background: var(--c-text-tertiary); }
.session-status.logged_in::before { background: var(--c-success); }
.session-status.logged_out::before, .session-status.verification::before { background: var(--c-warning); }
.session-time { color: var(--c-text-tertiary); font-size: var(--t-xs); font-variant-numeric: tabular-nums; }
</style>
