import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import { router } from './router'
import './styles/base.css'
import { applyTheme, readStoredTheme } from './stores/theme'

// 首屏就把主题挂到 <html>：刷新后和上次选择一致，不用等组件挂载
applyTheme(readStoredTheme())

const app = createApp(App)

app.use(createPinia())
app.use(router)
app.mount('#app')
