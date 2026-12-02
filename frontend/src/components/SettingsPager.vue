<script setup>
import { SETTINGS_PAGE_SIZES } from '../composables/useSettingsPagination'
defineProps({ pagination: { type: Object, required: true }, disabled: Boolean })
</script>

<template>
  <div class="utop">
    <label class="utop-lb">每页</label>
    <el-select :model-value="pagination.state.size" class="msel" aria-label="每页数量" :disabled="disabled" @change="pagination.onSize">
      <el-option v-for="size in SETTINGS_PAGE_SIZES" :key="size" :label="`${size} 个`" :value="size" />
    </el-select>
    <span class="utop-spring"></span>
    <slot name="actions" />
  </div>
  <slot />
  <div v-if="pagination.pages.value > 1" class="pager">
    <el-button class="btn btn-sm" :disabled="disabled || pagination.state.page <= 1" @click="pagination.go(1)">首页</el-button>
    <el-button class="btn btn-sm" :disabled="disabled || pagination.state.page <= 1" @click="pagination.go(pagination.state.page - 1)">上一页</el-button>
    <span class="pager-n">{{ pagination.state.page }} / {{ pagination.pages.value }}</span>
    <el-button class="btn btn-sm" :disabled="disabled || pagination.state.page >= pagination.pages.value" @click="pagination.go(pagination.state.page + 1)">下一页</el-button>
    <el-button class="btn btn-sm" :disabled="disabled || pagination.state.page >= pagination.pages.value" @click="pagination.go(pagination.pages.value)">末页</el-button>
  </div>
</template>
