<script setup>
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { navigationFailure } from './navigationState'
import { reloadNavigation } from './api/navigationErrors'
const reload = () => reloadNavigation(navigationFailure, window.location)
</script>

<template>
  <el-config-provider :locale="zhCn">
    <div v-if="navigationFailure.message" class="navigation-error" role="alert">
      <el-alert :title="navigationFailure.message" type="error" :closable="false">
        <el-button @click="reload">重新加载界面</el-button>
      </el-alert>
    </div>
    <router-view />
  </el-config-provider>
</template>

<style scoped>
.navigation-error { position: fixed; top: var(--s-3); left: var(--s-3); right: var(--s-3); z-index: 3000; }
</style>
