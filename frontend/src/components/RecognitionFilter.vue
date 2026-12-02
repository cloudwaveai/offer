<script setup>
defineProps({ modelValue: { type: String, default: 'all' } })
const emit = defineEmits(['update:modelValue', 'change'])
function change(value) { emit('update:modelValue', value); emit('change', value) }
</script>
<template>
  <el-select :model-value="modelValue" aria-label="识别状态" class="recognition-filter" @change="change">
    <el-option label="全部状态" value="all" />
    <el-option label="已识别" value="recognized" />
    <el-option label="未识别" value="unrecognized" />
  </el-select>
</template>
<style scoped>
.recognition-filter { width: 112px; flex-shrink: 0; }
</style>
