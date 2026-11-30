<template>
  <a-popover
    v-model:open="open"
    trigger="click"
    placement="bottomRight"
    :overlay-style="{ width: '318px' }"
  >
    <a-tooltip title="个性化：调字号、换配色" placement="bottomRight">
      <button class="prefs-trigger" aria-label="个性化">
        <BgColorsOutlined />
      </button>
    </a-tooltip>

    <template #content>
      <div class="prefs">
        <div class="prefs-head">
          <b>个性化</b>
          <span>按自己的习惯调，设置会记住</span>
        </div>

        <div class="prefs-label">字体大小</div>
        <div class="prefs-seg">
          <button
            v-for="f in FONT_STEPS"
            :key="f.key"
            :class="{ on: prefs.font === f.key }"
            @click="setFont(f.key)"
          >{{ f.name }}</button>
        </div>

        <div class="prefs-label">页面配色</div>
        <div class="prefs-themes">
          <button
            v-for="t in THEMES"
            :key="t.key"
            class="prefs-theme"
            :class="{ on: prefs.theme === t.key }"
            @click="setTheme(t.key)"
          >
            <span class="sw">
              <i :style="{ background: t.colors[0] }"></i>
              <i :style="{ background: t.colors[1] }"></i>
            </span>
            <em>{{ t.name }}</em>
          </button>
        </div>

        <div class="prefs-foot">
          <a-button size="small" type="link" @click="resetPrefs">恢复默认</a-button>
        </div>
      </div>
    </template>
  </a-popover>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { BgColorsOutlined } from '@ant-design/icons-vue'
import { prefs, FONT_STEPS, THEMES, setTheme, setFont, resetPrefs as reset } from '../prefs'

const open = ref(false)

onMounted(() => {
  // 演示/截图用：?prefs=1 直接展开面板
  if (new URLSearchParams(location.search).get('prefs') === '1') open.value = true
})

function resetPrefs() {
  reset()
  message.success('已恢复默认样式')
}
</script>
