import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'

export default defineConfig({
  plugins: [vue(), Components({ dts: false, resolvers: [ElementPlusResolver({ importStyle: false })] })],
  build: {
    manifest: true,
    rollupOptions: { output: { manualChunks(id) {
      if (!id.includes('node_modules')) return
      if (id.includes('/vue/') || id.includes('@vue') || id.includes('vue-router')) return 'vue'
    } } },
  },
  server: {
    port: 5173,
    // 把 /api 代理到后端,避免跨域
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
