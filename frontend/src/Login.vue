<script setup>
import { ref, onMounted, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api, { login, setToken, clearToken } from './api'
import { defaultPath } from './nav'
import { createOALogin } from './api/oaLogin'
import { authUser } from './desktop'

const router = useRouter()
const desktop = window.__offerDesktop === true
const localMode = ref(false)
const oaError = ref(''), oaReady = ref(false), oaBusy = ref(false)
const oauth = createOALogin({ api,
  open: url => window.offerDesktop ? window.offerDesktop.openAuth(url) : window.open(url, '_blank', 'noopener'),
  setBusy: value => { oaBusy.value = value }, setError: value => { oaError.value = value },
  authenticated: async result => {
    setToken(result.token)
    try { authUser.value = await api.get('/desktop/auth/me'); await router.replace(defaultPath) }
    catch (error) { clearToken(); throw error }
  },
})
onMounted(async () => {
  if (!desktop) return
  try {
    const status = await api.get('/desktop/auth/status', { silent: true })
    localMode.value = status.mode === 'local'
    if (localMode.value) return
    oaReady.value = status.feishu_ready
    if (!oaReady.value) oaError.value = '飞书登录暂不可用'
  }
  catch { oaError.value = '无法连接飞书身份服务，请稍后重试'; oaReady.value = true }
})
onBeforeUnmount(oauth.cancel)

// 不预填任何账号信息,避免把凭据暴露在前端
const form = ref({ username: '', password: '' })
const loading = ref(false)

async function handleLogin() {
  if (!form.value.username || !form.value.password) {
    ElMessage.warning('请输入用户名和密码')
    return
  }
  loading.value = true
  try {
    const data = await login(form.value)
    if (data.success) {
      setToken(data.token)
      ElMessage.success('登录成功')
      // 登录成功后进入主框架默认页
      router.replace(defaultPath)
    } else {
      ElMessage.error(data.message)
    }
  } catch (e) {
    // 拦截器已提示
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <div v-if="desktop" class="oa-card">
      <p v-if="localMode">本机会话已结束，请重新启动软件。</p>
      <el-avatar v-else :size="72" />
      <el-alert v-if="oaError" :title="oaError" type="error" :closable="false" />
      <el-button v-if="!localMode" type="primary" size="large" :disabled="oaBusy || !oaReady" @click="oauth.start">{{ oaBusy ? '等待授权…' : '飞书登录' }}</el-button>
      <template v-if="oaBusy"><span class="oa-hint">请在浏览器中完成授权</span><el-button text @click="oauth.cancel">取消</el-button></template>
    </div>
    <div v-else class="login-card">
      <div class="brand-title">招聘工作台</div>

      <el-form :model="form" @keyup.enter="handleLogin" class="login-form">
        <el-form-item>
          <label class="field-label">用户名</label>
          <el-input v-model="form.username" size="large" autocomplete="username" />
        </el-form-item>
        <el-form-item>
          <label class="field-label">密码</label>
          <el-input
            v-model="form.password"
            type="password"
            size="large"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" size="large" class="submit-btn" :loading="loading" @click="handleLogin">
            登录
          </el-button>
        </el-form-item>
      </el-form>
    </div>
  </div>
</template>

<style scoped>
.login-wrap {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--c-bg-canvas);
}
.oa-card { width: 320px; display: flex; flex-direction: column; align-items: center; gap: 20px; padding: 32px; border-radius: var(--r-lg); background: var(--c-bg-elevated); box-shadow: var(--shadow-lg); }
.oa-card > .el-button { width: 100%; margin-left: 0; }
.oa-hint { color: var(--c-text-secondary); font-size: var(--t-sm); }
.login-card {
  width: min(360px, calc(100vw - 48px));
  padding: 28px 28px 12px;
  background: var(--c-bg-panel);
  border: 1px solid var(--c-border-subtle);
  border-radius: var(--r-md);
}
.brand-title { font-size: var(--t-xl); font-weight: var(--fw-semibold); color: var(--c-text-primary); margin-bottom: var(--s-6); }

.login-form :deep(.el-form-item) { display: block; margin-bottom: 18px; }
.field-label {
  display: block;
  font-size: 13px;
  color: var(--c-text-secondary);
  margin-bottom: 6px;
}
.submit-btn {
  width: 100%;
  font-weight: 500;
}
</style>
