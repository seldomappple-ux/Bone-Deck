// Floating Assistant & Settings shell (real live views wired in atlas-live.js; demo simulations only in ?demo=1).
const floater = box('float')
const assist = {
  tab: 'chat', model: '本地模型', endpoint: '本地示例', configured: true, scan: '按需',
  sync: '仅本机', active: null, scope: 'chat', size: null, position: null, folded: false,
}
const assistantTabs = {
  chat: { chat: ['AI 对话', 'Sparkles'], history: ['历史对话', 'History'], model: ['对话模型', 'Network'] },
  settings: { desktop: ['桌面设置', 'LayoutGrid'], scan: ['目录扫描', 'ScanLine'], sync: ['数据同步', 'RefreshCw'] },
}
const itemForAI = () => page === 'detail' ? current : (records[0] || { id: 'empty', name: '主桌面' })

function assistantHeader() {
  const name = assist.scope === 'settings' ? '设置' : '项目助手'
  return `<div class="float-head"><div class="handle" title="拖动浮窗">${icon('GripVertical')}${icon(assist.scope === 'settings' ? 'Settings2' : 'Sparkles')}<b>${name}</b><small>${AtlasBridge.demo ? '演示' : '本机'}</small></div>
    ${op('aiFold', '', assist.folded ? 'ChevronDown' : 'Minus', 'bare', assist.folded ? '展开' : '收起')}
    ${op('aiClose', '', 'X', 'bare', '关闭浮窗')}</div>`
}
function tabs() {
  return `<div class="assist-tabs">${Object.entries(assistantTabs[assist.scope]).map(([k, [name, glyph]]) => op('aiTab:' + k, name, glyph, k === assist.tab ? 'on' : '', name)).join('')}</div>`
}
function chatBody() {
  const x = itemForAI()
  return `<div class="chat-scroll"><div class="context-card"><div>${picture(x)}</div><section><small>${page === 'detail' ? '当前详情' : '演示工作台'}</small><h2>${esc(x.name)}</h2><p>${esc(x.next || '演示模式不发起网络请求。')}</p></section></div></div>`
}
function historyBody() {
  return `<div class="thread-head"><h2>历史对话</h2></div><div class="chat-scroll history-list"><p>演示模式不保存对话记录。</p></div>`
}
function settingsBody() {
  if (assist.tab === 'desktop') return layoutEditor()
  if (assist.tab === 'history') return historyBody()
  if (assist.tab === 'chat') return chatBody()
  return `<h2>演示模式</h2><p>当前为独立演示环境，不会读写本机目录或发起 API 请求。</p>`
}
function drawAssistant() {
  cancelFilterMove?.()
  floater.dataset.scope = assist.scope
  for (const btn of deckBar.querySelectorAll('[data-desk]')) btn.setAttribute('aria-pressed', String(!floater.hidden && btn.dataset.desk === assist.scope))
  floater.dataset.variant = 'project'
  floater.dataset.tab = assist.tab
  floater.classList.toggle('folded', assist.folded)
  const grip = '<button type="button" class="resize-grip" aria-label="调整浮窗大小" title="拖动或使用方向键调整大小，双击恢复"></button>'
  floater.innerHTML = assistantHeader() + (assist.folded ? '' : `<div class="assist-shell">${tabs()}<div class="assist-content">${settingsBody()}</div></div>${grip}`)
  if (floater.querySelector('.layout-editor')) bindLayoutEditor(floater.querySelector('.layout-editor'))
  clampFloat()
}
function openAssistant(tab = 'chat') {
  assist.scope = Object.hasOwn(assistantTabs.settings, tab) ? 'settings' : 'chat'
  assist.tab = tab
  assist.folded = false
  floater.hidden = false
  drawAssistant()
}
function syncAssistant() {
  if (!floater.hidden) drawAssistant()
}
const edge = 18
function minFloatWidth() {
  return innerWidth > 690 ? 440 : innerWidth > 420 ? 388 : 284
}
function clampFloat() {
  if (floater.hidden) return
  if (!assist.folded) {
    floater.style.width = assist.size ? Math.min(Math.max(minFloatWidth(), assist.size.width), innerWidth - 2 * edge) + 'px' : ''
    floater.style.height = assist.size ? Math.min(assist.size.height, innerHeight - 2 * edge) + 'px' : ''
  } else {
    floater.style.width = ''
    floater.style.height = ''
  }
  if (!assist.position) return
  const left = Math.max(edge, Math.min(innerWidth - floater.offsetWidth - edge, assist.position.x))
  const top = Math.max(edge, Math.min(innerHeight - floater.offsetHeight - edge, assist.position.y))
  Object.assign(floater.style, { left: left + 'px', top: top + 'px', right: 'auto', bottom: 'auto', transform: 'none' })
}
function resizeFloat(r, dx, dy) {
  assist.position = { x: r.left, y: r.top }
  assist.size = {
    width: Math.min(innerWidth - r.left - edge, Math.max(minFloatWidth(), r.width + dx)),
    height: Math.min(innerHeight - r.top - edge, Math.max(330, r.height + dy)),
  }
  clampFloat()
}
let floatingDrag
floater.addEventListener('pointerdown', e => {
  const grip = e.target.closest('.resize-grip')
  if ((!grip && !e.target.closest('.handle')) || e.button !== 0 || floatingDrag) return
  const target = grip || e.target.closest('.handle')
  target.setPointerCapture(e.pointerId)
  floatingDrag = { id: e.pointerId, r: floater.getBoundingClientRect(), x: e.clientX, y: e.clientY, grip }
})
floater.addEventListener('pointermove', e => {
  if (floatingDrag?.id !== e.pointerId) return
  const { r, x, y, grip } = floatingDrag
  const dx = e.clientX - x, dy = e.clientY - y
  if (grip) return resizeFloat(r, dx, dy)
  assist.position = { x: r.left + dx, y: r.top + dy }
  clampFloat()
})
floater.onlostpointercapture = () => floatingDrag = null
floater.addEventListener('keydown', e => {
  if (!e.target.matches('.resize-grip')) return
  const delta = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] }[e.key]
  if (!delta) return
  e.preventDefault()
  resizeFloat(floater.getBoundingClientRect(), ...delta)
})
floater.addEventListener('dblclick', e => {
  if (!e.target.matches('.resize-grip')) return
  assist.size = null
  clampFloat()
})
window.addEventListener('resize', clampFloat)
function closeAssistant() {
  cancelFilterMove?.()
  floater.hidden = true
  for (const btn of deckBar.querySelectorAll('[data-desk]')) btn.setAttribute('aria-pressed', 'false')
}
function assistantAction(a, v) {
  if (a === 'aiClose') { closeAssistant(); return }
  if (a === 'aiFold') assist.folded = !assist.folded
  else if (a === 'aiTab') { openAssistant(v); return }
  else if (a === 'aiSide') applyFilterLayout({ ...filterLayout, side: v })
  else if (a === 'aiResetLayout') applyFilterLayout(defaultLayout)
  drawAssistant()
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !dialog.open && !floater.hidden) {
    e.preventDefault()
    e.stopImmediatePropagation()
    if (cancelFilterMove) cancelFilterMove()
    else closeAssistant()
  }
}, true)
launchLab()
