<script setup>
import { computed } from 'vue'
import boss from '../assets/platforms/boss.png'
import douyin from '../assets/platforms/douyin.png'
import weibo from '../assets/platforms/weibo.png'
import toutiao from '../assets/platforms/toutiao.png'
import baidu from '../assets/platforms/baidu.png'

const props = defineProps({ platform: { type: String, required: true } })
const icons = { boss, douyin, weibo, toutiao, baidu }
const labels = { boss: 'BOSS直聘', douyin: '抖音', weibo: '微博', toutiao: '今日头条', baidu: '百度搜索' }
const key = computed(() => ['company', 'recruit'].includes(props.platform) ? 'boss' : props.platform)
</script>

<template>
  <img v-if="icons[key]" class="platform-logo" :src="icons[key]" :alt="labels[key]" :title="labels[key]" draggable="false" />
</template>

<style scoped>
.platform-logo { display: block; flex: 0 0 auto; width: 28px; height: 28px; object-fit: contain; user-select: none; }
</style>
