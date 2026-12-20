<template>
  <div class="view-layer">
    <div class="view-bar">
      <a-button type="text" @click="$emit('close')">← 返回消息中心</a-button>
      <b>应用连接</b>
      <a-button size="small" type="primary" style="margin-left: 16px" @click="openAdd">+ 添加应用</a-button>
      <span style="margin-left: auto; font-size: 12.5px; color: var(--text-3)">
        已连接 {{ connected }}/{{ store.apps.length }}
      </span>
    </div>

    <div class="view-body">
      <div class="view-grid">
        <div v-for="a in store.apps" :key="a.key" class="view-card">
          <div style="display: flex; align-items: center; gap: 8px; margin-bottom: 4px">
            <span class="flag-dot" :style="{ background: dot(a.key) }"></span>
            <b style="font-size: 14.5px">{{ nameOf(a.key) }}</b>
            <span class="pill" :class="a.connected ? 'ok' : ''" style="margin-left: auto">
              <i class="dot"></i>{{ a.connected ? '已连接' : '未连接' }}
            </span>
          </div>
          <div style="font-size: 12px; color: var(--text-3); margin-bottom: 12px">{{ a.note }}</div>

          <div class="kv"><span>接入账号</span><b>{{ a.account || '—' }}</b></div>
          <div class="kv"><span>所属组织</span><b>{{ a.org || '—' }}</b></div>
          <div class="kv"><span>上次同步</span><b>{{ a.last_sync || '—' }}</b></div>
          <div class="kv"><span>成功率</span><b>{{ a.success_rate || '—' }}</b></div>
          <div class="kv"><span>发送通道</span><b>{{ channelText(a.key) }}</b></div>

          <div style="display: flex; gap: 8px; margin-top: 14px; flex-wrap: wrap">
            <a-button size="small" :loading="busy === a.key + ':test'" @click="doTest(a.key)">测试连接</a-button>
            <a-button size="small" :loading="busy === a.key + ':cfg'" @click="openConfig(a.key)">配置凭据</a-button>
            <a-button
              v-if="a.connected"
              size="small"
              danger
              :loading="busy === a.key + ':disc'"
              @click="doDisconnect(a.key)"
            >断开</a-button>
            <a-button v-else size="small" type="primary" :loading="busy === a.key + ':conn'" @click="doConnect(a.key)">
              连接
            </a-button>
          </div>
        </div>
      </div>

      <div class="view-card" style="margin-top: 16px">
        <div class="view-card-title">通道与凭据说明</div>
        <p style="font-size: 13px; line-height: 1.9; color: var(--text-2)">
          每个平台只有一条真实发送通道，由平台能力决定：
          <b>钉钉 / 飞书 / 企业微信走官方 API</b>（开放接口，实时、有回执），
          <b>个人微信走本机 RPA</b>（没有开放 API，只能驱动本机微信客户端，读 = SQLCipher 本地库，发 = UIA / OCR）。
          钉钉群聊回复以本人身份走官方 dws 通道。各平台的 AppKey / AppSecret 等认证参数
          通过上方「配置凭据」界面集中填写，保存后写入数据库并热重载长连接，立即生效。
        </p>
      </div>
    </div>

    <!-- 添加应用 -->
    <a-modal v-model:open="showAdd" title="添加应用" :confirm-loading="adding" @ok="submitAdd">
      <a-form layout="vertical">
        <a-form-item label="平台">
          <a-select v-model:value="form.key" :options="addable" />
        </a-form-item>
        <a-form-item label="接入账号（可留空用默认）">
          <a-input v-model:value="form.account" placeholder="例如：gary@xingchen-tech.com" />
        </a-form-item>
        <a-form-item label="所属组织（可留空）">
          <a-input v-model:value="form.org" />
        </a-form-item>
        <a-form-item label="说明（可留空）">
          <a-input v-model:value="form.note" />
        </a-form-item>
        <div style="font-size: 12px; color: var(--text-3); line-height: 1.8">
          仅支持已实现收发逻辑的平台（钉钉 / 飞书 / 微信）。新平台需要先实现连接器代码，
          再在这里启用。
        </div>
      </a-form>
    </a-modal>

    <!-- 凭据配置 -->
    <a-modal
      v-model:open="showCfg"
      :title="cfgTitle"
      :confirm-loading="savingCfg"
      ok-text="保存并热重载"
      @ok="submitCfg"
    >
      <div v-if="cfgDoc" style="font-size: 12px; color: var(--text-3); line-height: 1.8; margin-bottom: 12px">
        {{ cfgDoc }}
      </div>
      <a-form layout="vertical">
        <a-form-item v-for="f in cfgFields" :key="f.key" :required="f.required">
          <template #label>
            <span>{{ f.label }}</span>
            <a-tag v-if="f.configured" color="green" style="margin-left: 8px">已配置{{ f.secret && f.masked ? '：' + f.masked : '' }}</a-tag>
          </template>
          <a-input-password v-if="f.secret" v-model:value="cfgValues[f.key]" :placeholder="f.placeholder || (f.configured ? '留空表示不修改' : '')" />
          <a-input v-else v-model:value="cfgValues[f.key]" :placeholder="f.placeholder || (f.configured ? f.value : '')" />
          <div v-if="f.help" style="font-size: 12px; color: var(--text-3); margin-top: 4px">{{ f.help }}</div>
        </a-form-item>
      </a-form>
      <div style="font-size: 12px; color: var(--text-3); line-height: 1.8">
        Secret 类字段只显示掩码、不回明文；保存时留空表示「不修改」。保存成功后，
        钉钉 / 飞书长连接自动重启，新凭据立即用于收发消息。
      </div>
    </a-modal>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'
import {
  store, loadApps, connectPlatform, disconnectPlatform, testPlatform,
} from '../store'
import { fetchApps, addApp, getAppConfig, saveAppConfig } from '../api'

defineEmits(['close'])

const busy = ref('')
const showAdd = ref(false)
const adding = ref(false)
const form = ref({ key: 'dingtalk', account: '', org: '', note: '' })
const addable = [
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'wechat', label: '微信' },
]
const connected = computed(() => store.apps.filter(a => a.connected).length)

function openAdd() {
  form.value = { key: 'dingtalk', account: '', org: '', note: '' }
  showAdd.value = true
}

async function submitAdd() {
  adding.value = true
  try {
    await addApp(form.value)
    await loadApps()
    message.success('已添加并连接')
    showAdd.value = false
  } catch (e) {
    message.error(e.message || '添加失败')
  } finally {
    adding.value = false
  }
}

const NAMES = { dingtalk: '钉钉', feishu: '飞书', wechat: '微信', wecom: '企业微信', mqtt: 'MQTT 设备' }
function nameOf(k) { return NAMES[k] || k }
function dot(k) { return `var(--dot-${k}, #8d9199)` }
// 每个平台只有一条真实发送通道，由平台能力决定
const CHANNEL_TEXT = {
  dingtalk: '官方 API（群聊回复走 dws 本人身份）',
  feishu: '官方 API（WebSocket 长连接）',
  wechat: '本机 RPA（wechatauto）',
  wecom: '官方 API（智能机器人长连接）',
  mqtt: 'MQTT 发布 / 订阅',
}
function channelText(k) { return CHANNEL_TEXT[k] || '官方 API' }

async function withBusy(tag, fn) {
  busy.value = tag
  try { await fn() } finally { busy.value = '' }
}

async function doTest(k) {
  await withBusy(k + ':test', async () => {
    try {
      const r = await testPlatform(k)
      message.success(r && r.ok !== false ? `连接正常${r.latency ? '，往返 ' + r.latency : ''}` : '连接测试未通过')
    } catch (e) { message.error(e.message || '测试失败') }
  })
}

async function doConnect(k) {
  await withBusy(k + ':conn', async () => {
    try { await connectPlatform(k); message.success('已连接') }
    catch (e) { message.error(e.message || '连接失败') }
  })
}

async function doDisconnect(k) {
  await withBusy(k + ':disc', async () => {
    try { await disconnectPlatform(k); message.success('已断开，历史消息仍可查看') }
    catch (e) { message.error(e.message || '断开失败') }
  })
}

/* ---------- 凭据配置 ---------- */
const showCfg = ref(false)
const savingCfg = ref(false)
const cfgKey = ref('')
const cfgTitle = ref('')
const cfgDoc = ref('')
const cfgFields = ref([])
const cfgValues = ref({})

async function openConfig(k) {
  await withBusy(k + ':cfg', async () => {
    try {
      const r = await getAppConfig(k)
      cfgKey.value = k
      cfgTitle.value = `配置凭据 · ${r.label || nameOf(k)}`
      cfgDoc.value = r.doc || ''
      cfgFields.value = r.fields || []
      cfgValues.value = {}
      for (const f of cfgFields.value) cfgValues.value[f.key] = ''
      showCfg.value = true
    } catch (e) {
      message.error(e.message || '该平台暂无可配置项')
    }
  })
}

async function submitCfg() {
  savingCfg.value = true
  try {
    // 只提交非空字段：secret 留空 = 不修改
    const values = {}
    for (const [k, v] of Object.entries(cfgValues.value)) {
      if (typeof v === 'string' && v.trim() !== '') values[k] = v.trim()
    }
    const r = await saveAppConfig(cfgKey.value, values)
    message.success(`凭据已保存${r.restarted ? '，长连接已热重载' : ''}`)
    showCfg.value = false
    await loadApps()
  } catch (e) {
    message.error(e.message || '保存失败')
  } finally {
    savingCfg.value = false
  }
}

// 进入页面时刷新一次
loadApps().catch(() => fetchApps().catch(() => []))
</script>

<style scoped>
.kv { display: flex; justify-content: space-between; font-size: 12.5px; padding: 4px 0; border-bottom: 1px dashed #f2f0ee; }
.kv span { color: var(--text-3); }
.kv b { font-weight: normal; }
</style>
