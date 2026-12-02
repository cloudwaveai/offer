import axios from 'axios'
import { ElMessageBox } from 'element-plus'

const TOKEN_KEY = 'boss_token'
export const getToken = () => localStorage.getItem(TOKEN_KEY) || ''
export const setToken = token => localStorage.setItem(TOKEN_KEY, token)
export const clearToken = () => localStorage.removeItem(TOKEN_KEY)
export const LONG_REQUEST = { timeout: 650000 }

const api = axios.create({ baseURL: '/api', timeout: 30000 })
api.interceptors.request.use(config => {
  const token = getToken()
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})
let lastMessage = '', lastMessageAt = 0
api.interceptors.response.use(response => response.data, async error => {
  if (axios.isCancel(error)) return Promise.reject(error)
  let message = '请求失败'
  const status = error.response?.status
  if (status === 401 || (status === 403 && window.__offerDesktop)) {
    clearToken()
    window.dispatchEvent(new Event('unauthorized'))
    message = '登录已过期，请重新登录'
  } else if (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT') message = '请求超时，请重试'
  else if (error.response) {
    let body = error.response.data
    if (body instanceof Blob) {
      try { body = JSON.parse(await body.text()) } catch { body = null }
    }
    const detail = body?.detail
    message = typeof detail === 'string' ? detail : Array.isArray(detail)
      ? detail.map(item => item.msg || '').filter(Boolean).join('；') : `请求错误 ${status}`
  } else if (error.request) message = '无法连接服务，请稍后重试'
  if (!error.config?.silent && (message !== lastMessage || Date.now() - lastMessageAt > 3000)) {
    lastMessage = message; lastMessageAt = Date.now()
    void ElMessageBox.alert(message, '操作失败', { type: 'error', confirmButtonText: '确定', closeOnClickModal: false }).catch(() => {})
  }
  return Promise.reject(error)
})
export default api
