// C2-native desktop shell controller. Zero legacy Grid.place / grid-drag.js / DOM desktop renderer.
const storeKey = 'bone-c2-demo-' + (new URLSearchParams(location.search).get('gesture') === 'C' ? 'C' : 'B')
const box = id => document.getElementById(id)
const op = (key, text = '', glyph = '', cls = '', hint = '') =>
  `<button type="button" class="${cls}" data-op="${key}" ${hint ? 'aria-label="' + esc(hint) + '" title="' + esc(hint) + '"' : ''}>${icon(glyph)}${text}</button>`

let layout, undoStack = [], sortQuery = '', columns = 0
let currentSpace = 'tab:home'
let onUndo = null

const dashboard = WorkBenchDashboard.mount(box('dashboard'))
const statusKeys = ['active', 'incubating', 'maintaining', 'completed', 'archived']
const filterLayoutKey = 'bone-filter-layout-v1'
const defaultLayout = { order: ['status', 'group', 'sort'], side: 'right' }

function readFilterLayout() {
  try {
    const saved = JSON.parse(localStorage.getItem(filterLayoutKey))
    const order = saved?.order.filter(id => defaultLayout.order.includes(id))
    if (order?.length === 3 && new Set(order).size === 3 && ['left', 'right'].includes(saved.side)) {
      return { order, side: saved.side }
    }
  } catch {}
  return defaultLayout
}

const initialFilters = () => ({ ...WorkBenchDashboard.defaults, sort: 'manual', partner: '' })
let filterLayout = readFilterLayout(), filters = initialFilters()
let desktops = [{ id: 'home', name: 'Tab一' }], desktopId = 'home', domainNames = []
let guideLinks = []

const byCategory = () => filters.group === 'domain' || filters.group === 'partner'
const projectionItems = () => byCategory() ? [...records, ...guideLinks] : records
let switchProjection = () => refresh()

function applyFilterLayout(next) {
  filterLayout = next
  try { localStorage.setItem(filterLayoutKey, JSON.stringify(next)) } catch { notify('布局仅在本次打开时生效') }
  refresh()
}

const domainValues = x => x.domains ?? (x.domain ? [x.domain] : [])
const partnerValues = x => x.partners || []
const categoryValues = x => filters.group === 'domain' ? domainValues(x) : partnerValues(x)
const categoryFallback = () => filters.group === 'domain' ? '未分类' : '未填写'
const partnerView = () => filters.group === 'partner' && !AtlasBridge.demo

function filterSources() {
  const domains = [...new Set([...domainNames, ...projectionItems().flatMap(domainValues)])].filter(d => d && d !== '项目' && d !== '未分类')
  return { domains, projects: [] }
}
function filterFields() {
  return WorkBenchDashboard.dimensions(filters, {}, [], undefined, true)
}

const isCategoryMode = () => !AtlasBridge.demo && (filters.group === 'domain' || filters.group === 'partner') && filters[filters.group] !== null
const isFiltered = () => !!(filters.status || sortQuery || filters.sort !== 'manual' || filters.group === 'none' || ((filters.group === 'domain' || filters.group === 'partner') && !isCategoryMode()))

function changeFilters(patch) {
  const previous = filters.group
  if (patch.group && patch.group !== previous) Object.assign(patch, { domain: '', partner: '' })
  filters = { ...filters, ...patch }
  if (previous !== filters.group) switchProjection()
  else refresh()
  if (isFiltered()) desk.scrollTop = 0
}

function tileChoices() {
  if (filters.group === 'cluster') return desktops.map(v => ({ value: v.id, label: v.name }))
  if (filters.group === 'none') return []
  const domain = filters.group === 'domain'
  const items = projectionItems()
  const values = domain ? filterSources().domains : [...new Set(items.flatMap(partnerValues))]
  if (!AtlasBridge.demo) {
    const totals = new Map()
    for (const x of items) for (const v of (domain ? domainValues(x) : partnerValues(x))) totals.set(v, (totals.get(v) || 0) + 1)
    values.sort((a, b) => Number(a.endsWith('（待核）')) - Number(b.endsWith('（待核）')) || (totals.get(b) || 0) - (totals.get(a) || 0))
  }
  const choices = [{ value: '', label: domain ? '全部领域' : '全部合作方' }, ...values.map(value => ({ value, label: value }))]
  if (items.some(x => x.role !== 'organizer' && !(domain ? domainValues(x) : partnerValues(x)).length)) {
    choices.push({ value: null, label: categoryFallback() })
  }
  return choices
}

function tileRow() {
  const active = filters.group === 'cluster' ? desktopId : filters[filters.group]
  const options = tileChoices().map(({ label, value }, i) =>
    `<button data-filter-index="${i}" aria-pressed="${active === value}">${esc(label)}</button>`).join('')
  if (!AtlasBridge.demo && filters.group === 'cluster') {
    return options + '<button data-live="newTab" aria-label="新建 Tab">＋</button>'
  }
  return options
}

// Composite-key (space_id, product_id) space and container helpers.
const desktopSpace = () => 'tab:' + desktopId
const activeSpace = () => {
  if (filters.group === 'domain' && !AtlasBridge.demo && filters.domain !== null) return filters.domain ? 'domain:' + filters.domain : 'all:domain'
  if (filters.group === 'partner' && !AtlasBridge.demo && filters.partner !== null) return filters.partner ? 'partner:' + filters.partner : 'all:partner'
  return desktopSpace()
}
const isCategoryKey = id => String(id).startsWith('domain:') || String(id).startsWith('partner:')
const insideSpace = id => isCategoryKey(id) ? 'card:' + id : 'inside:' + id
const tileKey = (spaceId, id) => spaceId + '::' + id
const spaceItems = spaceId => layout?.spaces?.[spaceId] || []
const membersOf = id => spaceItems(insideSpace(String(id)))
const isContainer = id => membersOf(id).length > 0
const itemFor = k => productById(String(k)) || clusters.get(String(k)) || guideLinks.find(x => x.id === String(k))

function canContain(parentId, childId) {
  const p = String(parentId), c = String(childId)
  if (p === c) return false
  const seen = new Set([c])
  const queue = [...membersOf(c)]
  while (queue.length) {
    const cur = String(queue.shift())
    if (cur === p) return false
    if (seen.has(cur)) continue
    seen.add(cur)
    for (const next of membersOf(cur)) queue.push(next)
  }
  return true
}

function sizeIn(sp, k) {
  return C2.size(sp, String(k))
}
const topKeys = () => spaceItems(activeSpace())

function seedDemo() {
  const demoOrganizers = [
    { id: 'g1', name: '影像设备', role: 'organizer', members: ['1', '4', '12'], width: 1 },
    { id: 'g2', name: '硬件实验室', role: 'organizer', members: ['3', '6', '8'], width: 3 },
    { id: 'g3', name: '视觉资料', role: 'organizer', members: ['7', '5', '15'], width: 2 },
    { id: 'g4', name: '扩展配件', role: 'organizer', members: ['18', '10', '16'], width: 2 },
  ]
  for (const o of demoOrganizers) {
    if (!productById(o.id)) {
      const lead = productById(o.members[0])
      records.push({
        id: o.id, name: o.name, role: 'organizer', glyph: 'Layers3', domain: '集群', domains: [], partners: [],
        subject: '', project: o.name, cluster: '', status: null, photo: lead?.photo || '', file: '', note: '', next: '',
        progress: null, date: '', worked: '', size: [1, 1], version: '', finance: null, _raw: {},
      })
    }
  }
  const spaces = {
    'tab:second': ['11', '13'],
    'tab:home': ['0', 'g1', 'g2', '2', 'g3', '9', 'g4', '14', '17', '11', '13'],
    'inside:g1': ['1', '4', '12'],
    'inside:g2': ['3', '6', '8'],
    'inside:g3': ['7', '5', '15'],
    'inside:g4': ['18', '10', '16'],
  }
  const sizes = {
    'tab:home::0': [2, 2],
    'inside:g3::7': [2, 1],
    'tab:home::9': [2, 1],
    'inside:g4::18': [2, 2],
  }
  const widths = { g1: 1, g2: 3, g3: 2, g4: 2 }
  return { spaces, sizes, widths, boards: {}, next: 5 }
}

function applyLayout() {
  if (!currentSpace) return
  for (const x of records) x.size = sizeIn(currentSpace, x.id)
}

function restoreLayout() {
  layout = seedDemo()
  if (AtlasBridge.demo) {
    try { undoStack = JSON.parse(sessionStorage.getItem(storeKey + '.undo') || '[]') } catch {}
  }
  try {
    const saved = JSON.parse(localStorage.getItem(storeKey))
    if (saved?.spaces?.['tab:home']) layout = saved
    if (AtlasBridge.demo) {
      desktops = [{ id: 'home', name: 'Tab一' }, { id: 'second', name: 'Tab二' }]
      layout.spaces['tab:second'] ??= ['11', '13']
      for (const r of layout.created || []) if (!productById(r.id)) records.push(r)
    }
  } catch {}
  applyLayout()
}

function remember() {
  undoStack.push(structuredClone({ layout, extraRecords: records.filter(r => r.role === 'organizer') }))
  if (undoStack.length > 30) undoStack.shift()
}

function saveLayout() {
  if (!AtlasBridge.demo) return
  try {
    localStorage.setItem(storeKey, JSON.stringify(layout))
    sessionStorage.setItem(storeKey + '.undo', JSON.stringify(undoStack))
  } catch { notify('浏览器无法保存布局，本页仍可继续操作') }
}

function undo() {
  if (onUndo) return onUndo()
  if (!undoStack.length) return
  const prev = undoStack.pop()
  for (const r of layout.created || []) {
    if (!prev.layout.created?.some(x => x.id === r.id)) {
      const i = records.findIndex(x => x.id === r.id)
      if (i >= 0) records.splice(i, 1)
    }
  }
  layout = prev.layout
  if (prev.extraRecords) {
    for (const r of prev.extraRecords) if (!productById(r.id)) records.push(r)
  }
  applyLayout()
  saveLayout()
  refresh(true)
  notify('已撤销上次调整')
}

const stopDrag = () => C2.cancel()

function matchesSearch(x) {
  if (x.guideId && filters.status) return false
  const values = categoryValues(x)
  const selected = filters[filters.group]
  return (!['domain', 'partner'].includes(filters.group) || selected === '' ||
      (selected === null ? !values.length : values.includes(selected))) &&
    (!filters.status || (filters.status === 'unfinished' ? (x.status != null && x.status < 3) : (x.status != null && statusKeys[x.status] === filters.status))) &&
    [x.name, x.project, ...domainValues(x), ...partnerValues(x), x._raw?.owner, ...(x._raw?.background || []), x.note, x.file].join(' ').toLowerCase().includes(sortQuery.toLowerCase())
}

// Sort copies of this tab's cards. Never change saved coordinates or membership.
function sortedTab() {
  const groups = new Map()
  const activity = new Map()
  const direction = filters.descending ? -1 : 1
  const time = x => {
    const raw = x._raw
    const latest = raw?.latest_activity?.date
    const value = filters.sort === 'worked' ? raw?.worked_at || latest || x.worked
      : latest || raw?.worked_at || x.date
    return Date.parse(value) || 0
  }
  function compare(a, b) {
    if (filters.sort === 'name') return direction * a.name.localeCompare(b.name, 'zh-CN')
    const left = activity.get(a.id) ?? time(a)
    const right = activity.get(b.id) ?? time(b)
    if (!left || !right) return Number(!left) - Number(!right)
    return direction * (left - right)
  }
  const cards = new Map()
  for (const id of topKeys()) {
    const card = itemFor(id)
    if (!card) continue
    const ids = membersOf(id)
    const container = ids.length || card.role === 'organizer' || card.isCluster
    const members = ids.map(itemFor).filter(x => x && matchesSearch(x))
    if (container && C2.keepSortedGroups) {
      if (!members.length && !matchesSearch(card)) continue
      groups.set(id, members.sort(compare).map(x => String(x.id)))
      activity.set(card.id, members.reduce((latest, x) => Math.max(latest, time(x)), time(card)))
      cards.set(id, card)
    } else {
      if (card.role !== 'organizer' && !card.isCluster && matchesSearch(card)) cards.set(id, card)
      for (const member of members) cards.set(String(member.id), member)
    }
  }
  return { keys: [...cards.values()].sort(compare).map(x => String(x.id)), groups }
}

function compactBoard() {
  const list = projectionItems().filter(x => x.role !== 'organizer' && matchesSearch(x))
  if (!list.length) return []
  const sort = filters.sort
  if (sort !== 'manual') list.sort((a, b) => {
    if (sort === 'name') {
      const diff = a.name.localeCompare(b.name, 'zh-CN')
      return filters.descending ? -diff : diff
    }
    const ka = sort === 'worked' ? a.worked : a.date
    const kb = sort === 'worked' ? b.worked : b.date
    if (!ka && !kb) return 0
    if (!ka) return 1
    if (!kb) return -1
    const diff = ka.localeCompare(kb)
    return filters.descending ? -diff : diff
  })
  return list.map(x => String(x.id))
}

function columnCount() {
  const width = desk.clientWidth - parseFloat(getComputedStyle(desk).paddingLeft) * 2
  return width >= 1120 ? 8 : width >= 830 ? 6 : width >= 625 ? 5 : 4
}

renderDesk = function () {
  const old = desk.scrollTop
  columns = columnCount()
  desk.style.setProperty('--n', columns)
  const sp = activeSpace()
  const statusHtml = tileRow()
  const compact = isFiltered()
  const controls = filters.group === 'none' || (filters.group === 'cluster' && !AtlasBridge.demo) ? ''
    : compact ? op('clear', '', 'ArrowLeft', 'bare', '返回桌面')
    : (undoStack.length && AtlasBridge.demo ? op('undo', '', 'Undo2', 'bare', '撤销上次调整 (Ctrl Z)') : '') +
      (AtlasBridge.demo ? op('help', '', 'MousePointer2', 'bare', '拖放说明与恢复示例') : '')
  const sorted = filters.group === 'cluster' && filters.sort !== 'manual' ? sortedTab() : null
  C2.render(sp, columns, sorted?.keys ?? (compact ? compactBoard() : null), statusHtml, controls, sorted?.groups)
  desk.inert = page === 'detail'
  desk.scrollTop = old
  const strip = desk.querySelector('.desk-status')
  if (!strip) return
  const selected = strip.querySelector('[aria-pressed=true]')
  if (selected && strip.scrollWidth > strip.clientWidth) strip.scrollLeft = selected.offsetLeft - strip.clientWidth / 2 + selected.offsetWidth / 2
  if (selected && strip.scrollHeight > strip.clientHeight && selected.offsetTop + selected.offsetHeight > strip.clientHeight) {
    strip.scrollTop = selected.offsetTop - strip.clientHeight / 2 + selected.offsetHeight / 2
  }
}

new ResizeObserver(() => {
  if (workspace && columns && columnCount() !== columns) { stopDrag(); renderDesk() }
}).observe(desk)

function refresh() {
  renderDesk()
  renderPreview()
}

function dashboardItem(x) {
  return {
    id: String(x.id), name: x.name, status: x.status != null ? statusKeys[x.status] : null,
    domains: domainValues(x), note: x.note, worked_at: x.worked,
    latest_activity: x.date ? { date: x.date } : null,
    recent_files: x.file ? [{ rel_path: x.file }] : [],
    memory_docs: [{ next: x.next }],
  }
}

function updateDashboard(item) {
  dashboard({
    filters: { ...filters, q: sortQuery },
    ...filterLayout, ...filterSources(),
    items: records.filter(x => x.role !== 'organizer' && matchesSearch(x)).map(dashboardItem),
    preview: item ? { key: String(item.id), item: dashboardItem(item) } : undefined,
    change: changeFilters,
  })
}

function openCluster(key, sourceSpace) {
  if (typeof flushPendingProgress === 'function') flushPendingProgress()
  const next = itemFor(key), from = page === 'detail' ? current : null
  if (!next || next === from) return
  if (from && trail.at(-1)?.current === next) { previous(); return }
  if (from) trail.push(snapshot())
  currentSpace = sourceSpace !== undefined ? sourceSpace : activeSpace()
  current = next
  if (currentSpace) current.size = sizeIn(currentSpace, current.id)
  page = 'detail'
  relation = 'members'
  expanded = true
  draw()
  if (from) highlightSource(from)
}

function labAction(a, v, el) {
  if (a === 'resetFilters') {
    sortQuery = $('.query input').value = ''
    changeFilters({ status: '', domain: '', partner: '' })
    desk.scrollTop = 0
    return
  }
  if (a === 'group') return openCluster(v, el?.dataset?.space)
  if (a === 'help') {
    popup('桌面拖放', `<div class="instructions"><p><b>移动</b>拖到格子即可落位，空白可以保留。触屏先长按。</p>
      <p><b>新建集群</b>拖到另一张磁贴中心停留，看到「合并集群」后松手。</p>
      <p><b>放入项目</b>在中心停留后，移到左上角「放入项目」，不改正式关系。</p>
      <p><b>撤销</b>按 Ctrl Z 撤销上一步，拖动时按 Esc 取消。</p></div>${op('restore', '恢复示例布局', 'RotateCcw')}`)
    return
  }
  if (a === 'restore') {
    remember()
    layout = seedDemo()
    clusters.clear()
    applyLayout()
    dialog.close()
    desk.scrollTop = 0
    refresh()
    saveLayout()
    return
  }
  if (a === 'undo') return undo()
  if (a === 'clear') {
    sortQuery = $('.query input').value = ''
    filters = initialFilters()
    return switchProjection()
  }
  refresh()
  if (isFiltered()) desk.scrollTop = 0
}

document.addEventListener('click', e => {
  if (C2.suppress()) { e.preventDefault(); e.stopImmediatePropagation(); return }
  const category = e.target.closest('[data-filter-index]')
  if (category) {
    e.stopImmediatePropagation()
    const { value } = tileChoices()[category.dataset.filterIndex]
    if (filters.group === 'cluster') {
      if (value !== desktopId) { desktopId = value; switchProjection(); desk.scrollTop = 0 }
    } else changeFilters({ [filters.group]: value })
    return
  }
  const groupBtn = e.target.closest('[data-group]')
  if (groupBtn) {
    e.stopImmediatePropagation()
    openCluster(groupBtn.dataset.group, groupBtn.dataset.space)
    return
  }
  const btn = e.target.closest('[data-op]')
  if (btn) {
    e.stopImmediatePropagation()
    const [a, ...args] = btn.dataset.op.split(':')
    const v = args.join(':')
    if (a.startsWith('ai')) assistantAction(a, v)
    else labAction(a, v, btn)
    return
  }
  const tileButton = e.target.closest('[data-action^="tile:"]')
  const key = tileButton?.dataset.action.slice(5)
  if (key?.startsWith('guide:')) {
    e.stopImmediatePropagation()
    const item = guideLinks.find(x => x.id === key)
    if (item) openWorkspaceItem(item.id, item, null)
    return
  }
  if (tileButton && page === 'desktop') {
    e.stopImmediatePropagation()
    const sp = tileButton.dataset.space || tileButton.closest('[data-space]')?.dataset.space || activeSpace()
    openWorkspaceItem(key, itemFor(key), sp)
    return
  }
  if (tileButton && clusters.has(key)) {
    e.stopImmediatePropagation()
    const sp = tileButton.dataset.space || tileButton.closest('[data-space]')?.dataset.space || activeSpace()
    openCluster(key, sp)
  }
}, true)

function launchLab() {
  C2.loadPreferences()
  restoreLayout()
  workspace = 'L'
  page = 'desktop'
  trail = []
  document.body.dataset.concept = 'M'
  document.title = AtlasBridge.demo ? 'Bone Deck · 演示工作台' : 'Bone Deck · 本机工作台'
  if (AtlasBridge.demo) draw()
}
