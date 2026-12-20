<template>
  <div class="mon-wrap">
    <header class="mon-head">
      <div class="mon-title">
        <h2>运行监控</h2>
        <p>熔断 · 重试 · 舱壁限流 · 可靠投递 · 逐跳投递留痕，全部读运行时真实数据</p>
      </div>
      <div class="mon-actions">
        <span class="mon-ts">{{ loading ? '读取中…' : `更新于 ${updatedAt}` }}</span>
        <a-button size="small" @click="loadAll">刷新</a-button>
        <a-button size="small" :disabled="!openCount" @click="doReset">复位熔断器</a-button>
      </div>
    </header>

    <a-alert
      v-if="error"
      type="warning"
      show-icon
      :message="error"
      style="margin-bottom: 14px"
    />

    <!-- 指标卡 -->
    <div class="mon-cards">
      <div class="mon-card">
        <div class="k">运行时长</div>
        <div class="v">{{ fmtUptime(ha.uptimeSeconds) }}</div>
        <div class="s">{{ channels.length }} 条通道在册</div>
      </div>
      <div class="mon-card" :class="{ warn: openCount > 0 }">
        <div class="k">熔断器</div>
        <div class="v">{{ openCount }} / {{ channels.length }} 打开</div>
        <div class="s">{{ halfOpenCount }} 条半开探测中</div>
      </div>
      <div class="mon-card" :class="{ warn: (ha.outbox?.dead || 0) > 0 }">
        <div class="k">可靠投递队列</div>
        <div class="v">{{ ha.outbox?.pending || 0 }} 待投</div>
        <div class="s">已补发 {{ ha.outbox?.sent || 0 }} · 死信 {{ ha.outbox?.dead || 0 }}</div>
      </div>
      <div class="mon-card">
        <div class="k">近期投递成功率</div>
        <div class="v">{{ att.summary?.successRate ?? 100 }}%</div>
        <div class="s">P95 {{ att.summary?.p95ms || 0 }}ms · 共 {{ att.summary?.total || 0 }} 次</div>
      </div>
    </div>

    <!-- 通道健康 -->
    <section class="mon-sec">
      <div class="mon-sec-head">
        <h3>通道健康</h3>
        <span class="mon-hint">评分 = 滚动窗口成功率 × 60 + 延迟分 × 40，0–100</span>
      </div>
      <a-table
        :columns="chCols"
        :data-source="channels"
        :pagination="false"
        size="small"
        row-key="key"
        :scroll="{ x: 820 }"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'state'">
            <span class="mon-state" :class="record.state">
              {{ stateText(record.state) }}
            </span>
          </template>
          <template v-else-if="column.key === 'score'">
            <span v-if="!record.samples" class="mon-idle">未调用</span>
            <div v-else class="mon-score">
              <i :style="{ width: record.score + '%', background: scoreColor(record.score) }"></i>
              <b>{{ record.score }}</b>
            </div>
          </template>
          <template v-else-if="column.key === 'channel'">
            <span class="mon-chan">{{ record.platform }} · {{ record.channel }}</span>
          </template>
          <template v-else-if="column.key === 'rate'">
            <span v-if="!record.samples" class="mon-idle">—</span>
            <span v-else>{{ record.success_rate }}%</span>
          </template>
          <template v-else-if="column.key === 'err'">
            <span class="mon-err" :title="record.last_error">{{ record.last_error || '—' }}</span>
          </template>
        </template>
      </a-table>
      <a-empty v-if="!channels.length" description="还没有通道产生过调用，发一条消息后这里会出现健康数据" />
    </section>

    <!-- 投递证据流 -->
    <section class="mon-sec">
      <div class="mon-sec-head">
        <h3>逐跳投递留痕</h3>
        <span class="mon-hint">每行都是一次真实调用：主通道失败 → 备用通道成功，逐跳可见，不补写</span>
      </div>
      <a-table
        :columns="attCols"
        :data-source="attempts"
        :pagination="false"
        size="small"
        row-key="_rk"
        :scroll="{ x: 860 }"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'result'">
            <span v-if="record.skipped" class="mon-state half_open">跳过</span>
            <span v-else-if="record.ok" class="mon-state closed">成功</span>
            <span v-else class="mon-state open">失败</span>
          </template>
          <template v-else-if="column.key === 'reason'">
            <span class="mon-err" :title="record.reason">{{ record.reason || '—' }}</span>
          </template>
        </template>
      </a-table>
      <a-empty v-if="!attempts.length" description="暂无投递记录" />
    </section>

    <!-- 可靠投递队列 -->
    <section class="mon-sec">
      <div class="mon-sec-head">
        <h3>可靠投递队列（Outbox）</h3>
        <span class="mon-hint">
          自动重投当前 {{ retryOn ? '已开启' : '已关闭' }}；关闭时只留档，不会向任何人补发
        </span>
      </div>
      <a-table
        :columns="obCols"
        :data-source="outboxItems"
        :pagination="false"
        size="small"
        row-key="id"
        :scroll="{ x: 780 }"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'status'">
            <span class="mon-state" :class="record.status === 'dead' ? 'open' : (record.status === 'sent' ? 'closed' : 'half_open')">
              {{ record.status === 'dead' ? '死信' : (record.status === 'sent' ? '已补发' : '待投') }}
            </span>
          </template>
          <template v-else-if="column.key === 'text'">
            <span class="mon-err" :title="record.text">{{ record.text || '—' }}</span>
          </template>
          <template v-else-if="column.key === 'err'">
            <span class="mon-err" :title="record.lastError">{{ record.lastError || '—' }}</span>
          </template>
        </template>
      </a-table>
      <a-empty v-if="!outboxItems.length" description="队列为空：没有消息因为通道故障被丢弃" />
    </section>

    <!-- 自愈事件 -->
    <section class="mon-sec">
      <div class="mon-sec-head">
        <h3>自愈事件</h3>
        <span class="mon-hint">熔断打开 / 恢复 / 重投 / 探针，按时间倒序</span>
      </div>
      <div class="mon-events">
        <div v-for="(e, i) in events" :key="i" class="mon-ev">
          <span class="t">{{ fmtTime(e.ts) }}</span>
          <span class="k">{{ e.kind }}</span>
          <span class="tg">{{ e.target }}</span>
          <span class="d">{{ e.detail }}</span>
        </div>
        <a-empty v-if="!events.length" description="还没有自愈事件" />
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { message } from 'ant-design-vue'
import { haStatus, haReset, outboxList, recentAttempts } from '../api'

const ha = ref({})
const att = ref({ items: [], summary: {} })
const outboxAll = ref({ stats: {}, items: [] })
const loading = ref(false)
const error = ref('')
const updatedAt = ref('')
let timer = null

const channels = computed(() => ha.value.channels || [])
const events = computed(() => ha.value.events || [])
const openCount = computed(() => (ha.value.openBreakers || []).length)
const halfOpenCount = computed(() => (ha.value.degraded || []).length)
const attempts = computed(() => (att.value.items || []).map((r, i) => ({ ...r, _rk: `${r.msg_id}-${i}` })))
// 队列区只展示「还没投出去」的记录：pending / sending / dead。
// 历史 sent 是已经补发成功的归档，混进来会被误读成积压。
const outboxItems = computed(() =>
  (outboxAll.value.items || []).filter(x => x.status !== 'sent')
)
const retryOn = computed(() => false)

const chCols = [
  { title: '通道', key: 'channel', width: 180 },
  { title: '状态', key: 'state', width: 90 },
  { title: '健康评分', key: 'score', width: 130 },
  { title: '成功率', key: 'rate', width: 90 },
  { title: 'P95', dataIndex: 'p95_ms', width: 80, customRender: ({ text }) => `${text}ms` },
  { title: '连续失败', dataIndex: 'consecutive_fail', width: 90 },
  { title: '最近错误', key: 'err', ellipsis: true },
]

const attCols = [
  { title: '时间', dataIndex: 'ts', width: 90, customRender: ({ text }) => fmtTime(text) },
  { title: '平台', dataIndex: 'platform', width: 80 },
  { title: '通道', dataIndex: 'channel', width: 100 },
  { title: '跳数', dataIndex: 'chain_index', width: 60, customRender: ({ text }) => `#${text + 1}` },
  { title: '结果', key: 'result', width: 80 },
  { title: '耗时', dataIndex: 'latency_ms', width: 80, customRender: ({ text }) => (text ? `${text}ms` : '—') },
  { title: '平台回执 / 失败原因', key: 'reason', ellipsis: true },
]

const obCols = [
  { title: '#', dataIndex: 'id', width: 60 },
  { title: '平台', dataIndex: 'platform', width: 80 },
  { title: '状态', key: 'status', width: 90 },
  { title: '已尝试', dataIndex: 'attempts', width: 80 },
  { title: '内容', key: 'text', ellipsis: true },
  { title: '最近错误', key: 'err', ellipsis: true },
]

function stateText(s) {
  return s === 'open' ? '已熔断' : (s === 'half_open' ? '半开探测' : '正常')
}
function scoreColor(v) {
  if (v >= 80) return 'var(--primary)'
  if (v >= 50) return '#c9924a'
  return '#b4544a'
}
function fmtTime(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`
}
function fmtUptime(sec) {
  if (!sec) return '—'
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  if (h) return `${h} 小时 ${m} 分`
  return `${m} 分 ${sec % 60} 秒`
}

async function loadAll() {
  loading.value = true
  error.value = ''
  try {
    const [h, a, o] = await Promise.all([haStatus(), recentAttempts(40), outboxList('', 60)])
    ha.value = h
    att.value = a
    outboxAll.value = o
    const d = new Date()
    updatedAt.value = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`
  } catch (e) {
    error.value = `读取运行数据失败：${e.message || e}`
  } finally {
    loading.value = false
  }
}

async function doReset() {
  try {
    const r = await haReset()
    message.success(`已复位 ${r.reset} 个熔断器`)
    await loadAll()
  } catch (e) {
    message.error(e.message || '复位失败')
  }
}

onMounted(() => {
  loadAll()
  timer = setInterval(loadAll, 5000)
})
onUnmounted(() => { if (timer) clearInterval(timer) })
</script>

<style scoped>
.mon-wrap { padding: 20px 24px 40px; max-width: 1180px; }
.mon-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.mon-title h2 { margin: 0; font-size: 18px; color: var(--text-1, #2c2a26); }
.mon-title p { margin: 4px 0 0; font-size: 12px; color: var(--text-3, #8d9199); }
.mon-actions { display: flex; align-items: center; gap: 8px; }
.mon-ts { font-size: 11.5px; color: var(--text-3, #8d9199); }

.mon-cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 18px; }
.mon-card { background: var(--surface, #fff); border: 1px solid var(--line, #e8e4dc); border-radius: 10px; padding: 12px 14px; }
.mon-card.warn { border-color: #d9b48a; background: #fdf8f1; }
.mon-card .k { font-size: 11.5px; color: var(--text-3, #8d9199); }
.mon-card .v { font-size: 20px; font-weight: 600; margin-top: 6px; color: var(--text-1, #2c2a26); font-variant-numeric: tabular-nums; }
.mon-card .s { font-size: 11px; color: var(--text-3, #8d9199); margin-top: 4px; }

.mon-sec { margin-bottom: 22px; }
.mon-sec-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 8px; }
.mon-sec-head h3 { margin: 0; font-size: 13.5px; font-weight: 600; color: var(--text-1, #2c2a26); }
.mon-hint { font-size: 11px; color: var(--text-3, #8d9199); }

.mon-state { font-size: 11.5px; padding: 1px 7px; border-radius: 9px; }
.mon-state.closed { color: #3f7d5a; background: rgba(63, 125, 90, .1); }
.mon-state.open { color: #b4544a; background: rgba(180, 84, 74, .1); }
.mon-state.half_open { color: #a8792f; background: rgba(201, 146, 74, .12); }

.mon-score { position: relative; display: flex; align-items: center; gap: 8px; }
.mon-score i { display: block; height: 5px; border-radius: 3px; max-width: 64px; min-width: 4px; }
.mon-score b { font-size: 11.5px; font-weight: 600; color: var(--text-2, #6b6a66); }
.mon-idle { font-size: 11px; color: var(--text-3, #8d9199); }
.mon-chan { font-size: 12px; }
.mon-err { display: inline-block; max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11.5px; color: var(--text-3, #8d9199); }

.mon-events { border: 1px solid var(--line, #e8e4dc); border-radius: 10px; overflow: hidden; }
.mon-ev { display: grid; grid-template-columns: 70px 110px 130px 1fr; gap: 10px; padding: 7px 12px; font-size: 11.5px; border-bottom: 1px solid var(--line, #f0ece4); }
.mon-ev:last-child { border-bottom: none; }
.mon-ev .t { color: var(--text-3, #8d9199); font-variant-numeric: tabular-nums; }
.mon-ev .k { color: var(--text-2, #6b6a66); }
.mon-ev .tg { color: var(--text-2, #6b6a66); }
.mon-ev .d { color: var(--text-3, #8d9199); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

@media (max-width: 900px) {
  .mon-cards { grid-template-columns: repeat(2, 1fr); }
}
</style>
