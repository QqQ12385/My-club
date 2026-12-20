// 复刻前端 contactKeyOf + visibleMessages 的去重逻辑，用真实接口数据验证「一个人一行」
const API = 'http://127.0.0.1:8080'

function contactKeyOf(m) {
  if (m.platform === 'user' && m.convId) return m.convId
  if (m.convId) return `${m.platform}|${m.convId}`
  if (m.chat && m.chat !== '单聊' && m.chat !== '飞书单聊') return `${m.platform}|${m.chat}`
  return `${m.platform}|${m.sender}`
}

const r = await fetch(`${API}/api/messages?limit=500`)
const data = await r.json()
const list = Array.isArray(data) ? data : (data.messages || data.items || [])
console.log('消息条数:', list.length)
console.log('前 6 条 id/时间:', list.slice(0, 6).map(m => `${m.id}@${m.time}`).join(' '))

const map = new Map()
for (const m of list) {
  const k = contactKeyOf(m)
  const row = map.get(k)
  if (!row) map.set(k, { key: k, m, count: 1, unread: m.unread ? 1 : 0 })
  else { row.count++; if (m.unread) row.unread++ }
}
const rows = [...map.values()]
console.log('去重后会话数:', rows.length, '（去重前消息数:', list.length, '）')

const ljw = rows.filter(x => (x.m.sender || '').includes('连静雯') || (x.m.chat || '').includes('连静雯'))
console.log('「连静雯」行数:', ljw.length)
ljw.forEach(x => console.log('   ->', x.key, '| 预览:', (x.m.content || '').slice(0, 18), '| 条数:', x.count, '| 未读:', x.unread))

console.log('\n全部会话（key | 条数 | 未读）:')
rows.sort((a, b) => b.count - a.count)
  .forEach(x => console.log(`  ${x.key} | ${x.count} | ${x.unread}`))
