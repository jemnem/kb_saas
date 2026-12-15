import { createApp } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import 'element-plus/dist/index.css'
import './styles/theme.css'
import './styles/buttons.css'
import './styles/dialog.css'
import './styles/markdown-body.css'
import './style.css'
import App from './App.vue'
import router from './router'
import { setupAuthBridge } from './stores/auth'
import { initWebMCP } from './webmcp'

const app = createApp(App)
app.use(createPinia())
setupAuthBridge()
app.use(router)
app.use(ElementPlus)
app.mount('#app')
initWebMCP()
