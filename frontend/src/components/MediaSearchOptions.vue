<script setup>
defineProps({ platform: String, options: Object })
</script>

<template>
  <div class="media-options">
    <el-form-item v-if="platform === 'baidu'" label="采集页数（含首页）"><el-input-number v-model="options.max_pages" :min="1" :max="10" /></el-form-item>
    <template v-else>
      <el-form-item label="最多读取条数"><el-input-number v-model="options.max_items" :min="1" :max="200" /></el-form-item>
      <el-form-item label="滚动或翻页次数"><el-input-number v-model="options.max_scrolls" :min="0" :max="9" /></el-form-item>
    </template>
    <el-form-item label="关键词别名">
      <el-select v-model="options.aliases" multiple filterable allow-create default-first-option :multiple-limit="20" placeholder="输入后回车" />
    </el-form-item>
    <el-form-item label="内容过滤"><el-checkbox v-model="options.strict_entity">仅保留包含关键词或别名的内容</el-checkbox></el-form-item>
    <template v-if="platform === 'douyin'">
      <el-form-item label="排序">
        <el-select v-model="options.sort"><el-option :value="2" label="最新发布" /><el-option :value="0" label="综合排序" /><el-option :value="1" label="最多点赞" /></el-select>
      </el-form-item>
      <el-form-item label="发布时间">
        <el-select v-model="options.publish_time"><el-option :value="0" label="不限" /><el-option :value="1" label="一天内" /><el-option :value="7" label="一周内" /><el-option :value="180" label="半年内" /></el-select>
      </el-form-item>
      <el-form-item label="时长">
        <el-select v-model="options.duration"><el-option value="" label="不限" /><el-option value="0-1" label="1分钟以下" /><el-option value="1-5" label="1-5分钟" /><el-option value="5-10000" label="5分钟以上" /></el-select>
      </el-form-item>
      <el-form-item label="搜索范围">
        <el-select v-model="options.scope"><el-option value="" label="不限" /><el-option value="follow" label="关注的人" /><el-option value="watched" label="最近看过" /><el-option value="unwatched" label="还未看过" /></el-select>
      </el-form-item>
      <el-form-item label="内容类型">
        <el-select v-model="options.content_type"><el-option value="" label="不限" /><el-option value="video" label="视频" /><el-option value="note" label="图文" /></el-select>
      </el-form-item>
    </template>
  </div>
</template>

<style scoped>
.media-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 0 24px; }
</style>
