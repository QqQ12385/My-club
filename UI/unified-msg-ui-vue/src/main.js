import { createApp } from 'vue'
import Antd from 'ant-design-vue'
import 'ant-design-vue/dist/reset.css'
import './style.css'
import App from './App.vue'
import { applyPrefs } from './prefs'

applyPrefs()   // 进页面先套用上次的字号 / 配色

createApp(App).use(Antd).mount('#app')
