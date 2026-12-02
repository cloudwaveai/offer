<script setup>
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { UserFilled } from '@element-plus/icons-vue'
import api, { clearToken, getToken } from '../api'
import { authUser, showWorkspace } from '../desktop'
const router = useRouter(), avatarBad = ref(false), open = ref(false)
const desktop = window.__offerDesktop === true
const name = computed(() => {
  if (authUser.value?.display_name) return authUser.value.display_name
  if (desktop) return ''
  try {
    const payload = getToken().split('.')[0].replace(/-/g, '+').replace(/_/g, '/')
    return new TextDecoder().decode(Uint8Array.from(atob(payload), c => c.charCodeAt(0))).split('|')[0]
  } catch { return '' }
})
const avatar = computed(() => !avatarBad.value && authUser.value?.avatar || '')
const role = computed(() => ({ super_admin: '超级管理员', admin: '管理员' })[authUser.value?.role] || '')
const loggedIn = computed(() => Boolean(name.value))
const isSuperAdmin = computed(() => authUser.value?.role === 'super_admin')
watch(() => authUser.value?.avatar, () => { avatarBad.value = false })
watch(() => router.currentRoute.value.fullPath, () => { open.value = false })
async function action(command) {
  open.value = false
  showWorkspace()
  if (command === 'settings') await router.push('/settings')
  else if (command === 'data') await api.post('/desktop/action/open-data')
  else {
    try { if (desktop) await api.post('/desktop/auth/logout') }
    finally { clearToken(); authUser.value = null; await router.replace('/login') }
  }
}
</script>

<template>
  <div class="me-wrap" @keydown.esc.stop="open = false" @focusout="event => { if (!event.currentTarget.contains(event.relatedTarget)) open = false }">
    <button class="me" :class="{ 'is-in': loggedIn, 'is-open': open }" aria-label="账号菜单" :aria-expanded="open" @click="open = !open">
      <span class="me-av">
        <img v-if="loggedIn && avatar" :src="avatar" alt="" @error="avatarBad = true" />
        <span v-else-if="loggedIn">{{ name.charAt(0).toUpperCase() }}</span>
        <el-icon v-else class="me-anon"><UserFilled /></el-icon>
      </span>
    </button>
    <div v-if="loggedIn" class="me-id">
      <span v-if="role" class="me-role" :class="isSuperAdmin ? 'is-super' : 'is-normal'">{{ role }}</span>
      <span class="me-name" :title="name.length > 5 ? name : ''">{{ name }}</span>
    </div>
    <div v-if="open" class="menu" aria-label="账号操作">
      <div class="menu-head">
        <span class="menu-name">{{ name }}</span>
        <span v-if="role" class="menu-role"><span class="me-role" :class="isSuperAdmin ? 'is-super' : 'is-normal'">{{ role }}</span></span>
      </div>
      <div class="menu-sep"></div>
      <template v-if="desktop">
        <button class="menu-item" @click="action('settings')">设置</button>
        <button class="menu-item" @click="action('data')">打开数据目录</button>
      </template>
      <button class="menu-item is-danger" @click="action('logout')">退出登录</button>
    </div>
  </div>
  <div v-if="open" class="mask" @click="open = false"></div>
</template>

<style scoped>
/* Visual styles reused from luyin/UserAvatar.vue. */
.me-wrap { position: relative; }

.me {
  display: flex;
  justify-content: center;
  width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
}

.me-id {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--s-1);
  min-width: 0;
  margin-top: var(--s-2);
  padding: 0 var(--s-1);
}

.me-av {
  display: grid;
  place-items: center;
  width: 36px;
  height: 36px;
  border-radius: var(--r-full);
  background: var(--c-text-secondary);
  color: #fff;
  font-family: var(--f-ui);
  font-size: var(--t-base);
  font-weight: var(--fw-semibold);
  line-height: 1;

  overflow: hidden;
  transition: background .15s, box-shadow .15s, transform .1s;
}

.me-av img { width: 100%; height: 100%; object-fit: cover; display: block; }
.me:hover .me-av, .me.is-open .me-av {
  background: var(--c-text-primary);
  box-shadow: var(--shadow-md);
}
.me:active .me-av { transform: scale(.95); }

.me-name {

  max-width: 100%;
  overflow: hidden;
  color: var(--c-text-primary);
  font-family: var(--f-ui);
  font-size: var(--t-sm);
  font-weight: var(--fw-semibold);
  line-height: 1.3;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.me-role {

  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  height: 18px;

  padding: 0 6px;
  border-radius: var(--r-full);
  font-family: var(--f-ui);
  font-size: var(--t-2xs);
  font-weight: var(--fw-semibold);
  line-height: 1;
  white-space: nowrap;
}

.me-role.is-super {
  background: linear-gradient(135deg, #f0453d 0%, #d1242f 55%, #a5121c 100%);
  color: #fff;
  box-shadow:
    0 0 6px rgba(209, 36, 47, .45),
    0 1px 2px rgba(209, 36, 47, .35),
    inset 0 1px 0 rgba(255, 255, 255, .28);
  text-shadow: 0 1px 1px rgba(0, 0, 0, .22);
}

.me-role.is-normal {
  background: linear-gradient(135deg, #eaf5ff 0%, #ddf4ff 100%);
  color: var(--c-accent);
  box-shadow:
    inset 0 0 0 1px rgba(9, 105, 218, .28),
    0 1px 2px rgba(9, 105, 218, .12);
}

.me:not(.is-in) .me-av { background: var(--c-bg-inset); color: var(--c-text-tertiary); }

.me-anon { font-size: 22px; }

.menu {
  position: absolute;
  top: 44px;
  left: 0;
  right: 0;
  padding: var(--s-1);
  border-radius: var(--r-md);
  background: var(--c-bg-elevated);
  box-shadow: var(--shadow-lg);
  z-index: 1000;
}

.menu-head {
  display: flex;
  flex-direction: column;

  align-items: center;
  gap: 2px;
  padding: var(--s-2);
}
.menu-name {
  font-size: var(--t-sm);
  font-weight: var(--fw-semibold);
  color: var(--c-text-primary);
  text-align: center;

  line-height: 1.4;
  word-break: break-all;
}

.menu-role {
  display: flex;
  margin-top: 2px;
}

.menu-sep {
  height: 1px;
  margin: var(--s-1) 0;
  background: var(--c-border-subtle);
}

.menu-item {
  width: 100%;
  height: 34px;
  padding: 0 var(--s-2);
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--c-text-primary);
  font-family: var(--f-ui);
  font-size: var(--t-sm);

  text-align: center;
  cursor: pointer;
  transition: background .15s, color .15s;
}
.menu-item:hover { background: var(--c-bg-inset); }
.menu-item.is-danger:hover { background: var(--c-danger-subtle); color: var(--c-danger); }

.mask { position: fixed; inset: 0; z-index: 999; }
</style>
