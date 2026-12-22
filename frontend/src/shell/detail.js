// Unified Bone Deck secondary detail sheet (V2 native, single detail template for work, organizer, and category).
const $ = selector => document.querySelector(selector)
const stage = $('#stage')
const dialog = $('#popup')
const esc = text => String(text ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;').replaceAll('>', '&gt;')
const icon = key => icons[key] ?? ''
const button = (action, label, symbol, cls = '', hint = '') =>
  `<button class="${cls}" data-action="${esc(action)}" ${hint ? `aria-label="${esc(hint)}" title="${esc(hint)}"` : ''}>${icon(symbol)}${label}</button>`

const statuses = ['进行中', '孵化中', '维护中', '已完成', '已归档']
const colors = ['#70d2b3', '#dfb978', '#95b9ee', '#bca5fa', '#868899']
const playIcon = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="9"/><path d="M10 8.5 15.5 12 10 15.5Z" fill="currentColor" stroke-linejoin="round"/></svg>'
const shrinkIcon = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" fill="none"><path d="M14 4v6h6M4 14h6v6M14 10l7-7M3 21l7-7"/></svg>'

const samples = [
  ['Atlas 三轴云台', 'Camera', '建模', '云台本体', 'camera-gimbal', '云台总装.step', '俯仰轴支架已完成试装。快拆板推到底时会轻微碰到侧壁。', '复核快拆板间隙，更新外壳模型。'],
  ['外壳结构', 'Box', '建模', '云台本体', 'enclosure-3d', '上盖结构.step', '上盖已完成倒角，侧壁预留了装配孔。', '根据试装结果调整孔位。'],
  ['电机总成', 'Settings2', '建模', '动力模组', 'turbine-3d', '电机装配.step', '电机座已装入支架，轴心位置还需校准。', '复核轴心偏移。'],
  ['主控电路板', 'Cpu', '硬件', '主控板', 'pcb-macro', '主控板.kicad_pcb', '第二版主板已打样，接口位置确认。', '测试装入外壳后的走线。'],
  ['快拆板', 'Ruler', '建模', '快拆系统', null, '快拆板.step', '卡槽宽度已调整，待试装。', '测量卡槽间隙。'],
  ['产品摄影', 'Aperture', '摄影', '云台本体', null, '正面样张.tif', '棚拍正面图已选片。', '补拍侧视图。'],
  ['控制固件', 'CodeXml', '软件', '主控板', null, 'motor.cpp', '已支持三轴回中。', '记录连续运行的温度。'],
  ['场景测试', 'Mountain', '摄影', '云台本体', 'alpine-cabin', '户外测试.mov', '低光场景录像完成。', '筛选画面稳定的片段。'],
  ['线束连接', 'Cable', '硬件', '动力模组', null, '接线图.pdf', '整理了传感器引脚说明。', '确认线束长度。'],
  ['运动样片', 'Video', '视频', '云台本体', 'terrain-study', '跟拍样片.mp4', '完成第一版剪辑。', '补一组手持对比。'],
  ['校准工具', 'ScanLine', '软件', '校准套件', null, '校准.ts', '校准误差可导出。', '增加曲线预览。'],
  ['装配说明', 'FileText', '设计', '云台本体', null, '手册.pdf', '装配顺序已确认。', '补上接线示意图。'],
  ['握柄模型', 'Box', '建模', '快拆系统', null, '握柄.step', '打印首件已收到。', '验证握持角度。'],
  ['一代原型', 'Camera', '建模', '云台本体', null, '一代原型.step', '第一代样机归档。', '留作结构对照。'],
  ['轻量版云台', 'Camera', '建模', '云台本体', null, '轻量版.step', '轻量版本尚在选材。', '称重并记录。'],
  ['云台展板', 'PanelsTopLeft', '设计', '云台本体', null, '展板.ai', '展板排版已确定。', '替换最终产品图。'],
  ['快拆底座', 'Box', '建模', '快拆系统', null, '底座.step', '底座改用旋钮固定。', '检验旋钮余量。'],
  ['桌面支架', 'Component', '建模', '快拆系统', null, '桌面支架.step', '支撑臂试装完成。', '确认折叠尺寸。'],
  ['Bonlink 模组', 'CircuitBoard', '硬件', '主控板', null, '转接板.kicad_pcb', '转接板已确认兼容。', '记录新接口。'],
]

function examples() {
  return samples.map(([name, glyph, domain, subject, photo, file, note, next], id) => ({
    id: String(id), name, glyph, domain, domains: [domain],
    partners: id < 5 ? ['北岸实验室'] : id < 10 ? ['林工'] : [],
    subject, file, note, next,
    photo: photo ? '../assets/' + photo + '.jpg' : '',
    progress: id ? [42, 80, 100, 25, 60, 100][id % 6] : 65,
    project: id < 13 ? 'Atlas 云台研发' : id < 16 ? 'Atlas 产品迭代' : '扩展配件',
    cluster: '',
    role: 'work',
    status: id === 0 ? 0 : [0, 2, 3, 1, 0, 4][id % 6],
    date: new Date(Date.UTC(2026, 11, 13 - id)).toISOString().slice(0, 10),
    worked: new Date(Date.UTC(2026, 11, 13 - (id * 7) % 19)).toISOString().slice(0, 10),
    size: id ? [1, 1] : [2, 2], version: id ? '' : 'v2.4',
    finance: !id ? ['3200', '1200', '860', '0'] : id === 13 ? ['0', '600', '360', '0'] : null,
    _raw: {},
  }))
}

let records = examples()
const clusters = new Map()
const productById = id => records.find(item => String(item.id) === String(id))
let current = records[0]
let page = 'desktop'
let relation = 'project'
let expanded = false
let trail = []

const demoLinks = [['0', '13', '14'], ['0', '2', '4', '6', '18'], ['1', '4', '12', '16'], ['3', '5', '6', '8', '18'], ['7', '9', '15']]
const facets = [
  ['project', '同一项目', 'Folder', 'project'],
  ['subject', '同一对象', 'Component', 'subject'],
  ['cluster', '同一集群', 'Layers3', 'cluster'],
  ['domain', '同一领域', 'Boxes', 'domain'],
  ['partner', '同一合作方', 'Users', 'partners'],
  ['lineage', '版本谱系', 'GitBranch'],
  ['manual', '直接关联', 'Link2'],
]
const clusterFacets = [
  ['members', '全部成员', 'Layers3'],
  ['active', '进行中', 'Clock3'],
  ['incubating', '孵化中', 'Plus'],
  ['maintaining', '维护中', 'Settings2'],
  ['finished', '已完成', 'Check'],
]

function containersContaining(productId) {
  const pid = String(productId)
  const found = []
  for (const r of records) {
    if (String(r.id) === pid) continue
    if (typeof membersOf === 'function' && membersOf(r.id).includes(pid)) found.push(r)
  }
  return found
}

function effectivePartnersOf(item) {
  if (!item) return []
  const direct = (item.partners || []).map(v => String(v || '').trim()).filter(Boolean)
  const inherited = (item.inheritedPartners || []).map(row => String(row.partner || '').trim()).filter(Boolean)
  return [...new Set([...direct, ...inherited])]
}

function matches(item, key) {
  if (!current || !item || String(item.id) === String(current.id)) return false
  if (key === 'members') return typeof membersOf === 'function' && membersOf(current.id).includes(String(item.id))
  if (key === 'domain') {
    const cur = (typeof domainValues === 'function' ? domainValues(current) : current.domains || [])
      .map(d => String(d || '').trim()).filter(d => d && d !== '项目' && d !== '未分类')
    if (!cur.length) return false
    const oth = (typeof domainValues === 'function' ? domainValues(item) : item.domains || [])
      .map(d => String(d || '').trim()).filter(Boolean)
    return oth.some(d => cur.includes(d))
  }
  if (key === 'partner') {
    const cur = effectivePartnersOf(current)
    if (!cur.length) return false
    const oth = effectivePartnersOf(item)
    return oth.some(p => cur.includes(p))
  }
  if (key === 'cluster') {
    const myContainers = new Set(containersContaining(current.id).map(c => String(c.id)))
    if (!myContainers.size) return false
    return containersContaining(item.id).some(c => myContainers.has(String(c.id)))
  }
  if (key === 'lineage') return demoLinks[0].includes(String(item.id)) && demoLinks[0].includes(String(current.id))
  if (key === 'manual') return demoLinks.slice(1).some(set => set.includes(String(item.id)) && set.includes(String(current.id)))
  const a = typeof current[key] === 'string' ? current[key].trim() : current[key]
  const b = typeof item[key] === 'string' ? item[key].trim() : item[key]
  if (a == null || a === '' || b == null || b === '') return false
  return a === b
}

function clusterItems(key) {
  const list = current.members ?? (typeof membersOf === 'function' ? membersOf(current.id).map(itemFor).filter(Boolean) : [])
  const state = ['active', 'incubating', 'maintaining', 'finished'].indexOf(key)
  return state < 0 ? list : list.filter(x => x.status === state)
}

function related(key) {
  if (!current) return []
  if (key === 'members' || current.isCluster || current.isCategory) return clusterItems(key)
  if (key === 'cluster') {
    const ids = new Set()
    const parents = containersContaining(current.id)
    parents.sort((a, b) => Number(insideSpace(b.id) === currentSpace) - Number(insideSpace(a.id) === currentSpace))
    for (const parent of parents) for (const id of membersOf(parent.id)) ids.add(id)
    ids.delete(String(current.id))
    return [...ids].map(itemFor).filter(Boolean)
  }
  const seen = new Set()
  const out = []
  for (const item of records) {
    const id = String(item.id)
    if (id === String(current.id) || seen.has(id)) continue
    if (matches(item, key)) {
      seen.add(id)
      out.push(item)
    }
  }
  return out
}

function defaultRelationFor(item) {
  if (!item) return 'project'
  if (item.isCluster || item.isCategory || (typeof membersOf === 'function' && membersOf(item.id).length > 0)) return 'members'
  const prev = current
  current = item
  let chosen = 'project'
  for (const k of ['cluster', ...facets.map(([key]) => key).filter(key => key !== 'cluster')]) {
    if (related(k).length) { chosen = k; break }
  }
  current = prev
  return chosen
}

function viewFacets() {
  if (current.isCluster || current.isCategory) return clusterFacets
  const hasMembers = typeof membersOf === 'function' && membersOf(current.id).length > 0
  return hasMembers ? [['members', '集群成员', 'Layers3'], ...facets] : facets
}

function relationBasisText() {
  if (!current) return ''
  if (current.isCluster || current.isCategory || relation === 'members') {
    return `${current.name} · ${(current.members ?? membersOf(current.id)).length} 个成员`
  }
  if (relation === 'project') return current.project ? `同一项目：${current.project}` : '未填写所属项目'
  if (relation === 'subject') return current.subject ? `同一对象：${current.subject}` : '未填写对应实物/对象'
  if (relation === 'cluster') {
    const conts = containersContaining(current.id)
    return conts.length ? `共属集群：${conts.map(c => c.name).join('、')}` : '当前不在任何集群中'
  }
  if (relation === 'domain') {
    const doms = (current.domains || []).filter(d => d && d !== '项目' && d !== '未分类')
    return doms.length ? `同一领域：${doms.join('、')}` : '未登记领域'
  }
  if (relation === 'partner') {
    const direct = (current.partners || []).filter(Boolean)
    const inh = current.inheritedPartners || []
    const parts = []
    if (direct.length) parts.push(`${direct.join('、')}（直接登记）`)
    if (inh.length) {
      parts.push(inh.map(r => `${r.partner}（沿 part_of 继承自 ${r.source_name}）`).join('；'))
    }
    return parts.length ? parts.join('；') : '未登记合作方'
  }
  if (relation === 'lineage') return '前代与衍生版本（evolved_from / forked_from）'
  if (relation === 'manual') return '正式关联（part_of / uses / companion_of）'
  return ''
}

const status = item => item.readOnly ? '只读' : (item.status == null || !statuses[item.status]) ? '未设状态' : `<span class="dot" style="--color:${colors[item.status]}"></span>${statuses[item.status]}`

function picture(item) {
  return item.photo ? `<img alt="" src="${esc(item.photo)}" draggable="false">` :
    `<span class="placeholder">${icon(item.glyph || 'FolderOpen')}</span>`
}

function cover() {
  if (current.readOnly) return `<div class="cover">${picture(current)}</div>`
  return `<button class="cover" data-action="cover" aria-label="更换封面">${picture(current)}<span>${icon('ImagePlus')}换封面</span></button>`
}

function pathButtons() {
  const members = current.members ?? (typeof membersOf === 'function' ? membersOf(current.id) : [])
  if (current.isCluster || current.isCategory || members.length > 0 || current.role === 'organizer') {
    return '<div class="crumb">' + icon('Layers3') + (current.isCategory ? (current.categoryKind === 'partner' ? '合作方集群' : '领域集群') : '集群') + icon('ChevronRight') + members.length + ' 个成员</div>'
  }
  const from = trail.at(-1)?.current
  if (from?.members || from?.isCategory) return '<div class="crumb">' + button('back', esc(from.name), 'Layers3', 'bare') + '</div>'
  if (current.guideId) return '<div class="crumb">' + esc(current.partners?.[0] || '本机目录') + '</div>'
  const parts = []
  const parents = containersContaining(current.id)
  if (parents.length) parts.push(button('path:cluster:' + parents[0].id, esc(parents[0].name), 'Layers3', 'bare'))
  if (current.project) parts.push(button('path:project', esc(current.project), '', 'bare'))
  return '<div class="crumb">' + parts.join(icon('ChevronRight')) + '</div>'
}

function net() {
  if (!current.finance) return 0
  return Number(current.finance[0]) - Number(current.finance[2])
}

function profitButton() {
  if (current.readOnly) return ''
  if (!current.finance) {
    return button('profit', '收支', 'CircleDollarSign', 'profit bare', '记录或查看项目收支')
  }
  const value = net().toLocaleString('zh-CN', { maximumFractionDigits: 2 })
  return button('profit', value, '', 'profit bare', '实际盈利 ' + value + ' 元，查看与编辑项目收支')
}

function title() {
  const name = current.readOnly ? `<strong>${esc(current.name)}</strong>` :
    `<input value="${esc(current.name)}" aria-label="项目名称" maxlength="48" size="1">${button('rename', '', 'Pencil', 'bare', '修改名称')}`
  const state = current.readOnly ? status(current) : button('status', status(current), '', 'state', '修改状态')
  return `<div class="title">
    ${pathButtons()}
    <div class="rename">${name}</div>
    <div class="meta">${state}${current.domain && current.domain !== '未分类' ? `<span>${esc(current.domain)}</span>` : ''}${esc(current.version || '')}${current.date ? `<time>${esc(current.date)}</time>` : ''}${profitButton()}</div>
  </div>`
}

function sizing() {
  if (current.readOnly) return ''
  if (!currentSpace || !C2.canResize(currentSpace, String(current.id))) {
    return `<div class="sizing cross-space"><div><span>磁贴尺寸</span><small class="sizing-note">跨空间浏览，进入对应桌面后调整</small></div></div>`
  }
  const [w, h] = current.size || [1, 1]
  const cells = Array.from({ length: 16 }, (_, i) => `<i class="${i % 4 < w && Math.floor(i / 4) < h ? 'lit' : ''}"></i>`).join('')
  return `<div class="sizing">
    <div><span>磁贴尺寸</span><output aria-live="polite">${w} × ${h}</output><small>拖选方格</small></div>
    <div class="matrix" tabindex="0" role="group" aria-label="拖选磁贴尺寸，方向键调整宽高" title="拖出矩形，松手应用。也可以点一格或按方向键。">${cells}</div>
  </div>`
}

function launches() {
  return `<div class="launch">${button('folder', '工作目录', 'FolderOpen')}${button('code', 'VS Code', 'CodeXml')}</div>`
}

function launchButton() {
  return `<button class="bare start" data-action="launch" aria-label="打开工作目录" title="打开工作目录">${playIcon}</button>`
}

function recentFiles() {
  return current.file ? [[current.file, current.date ? current.date.slice(5) : '', current.glyph || 'FileText']] : []
}

function recentPanel() {
  const files = recentFiles()
  const listHtml = files.length
    ? files.map(([name, time, glyph], i) =>
        button('recent:' + i, '<span>' + esc(name) + '</span><time>' + esc(time) + '</time>' + icon('ArrowUpRight'), glyph, '', name)
      ).join('')
    : '<div class="none">暂无最近文件</div>'
  return `<section class="recent"><h3>最近文件 ${current.date ? `<span>${esc(current.date.slice(5).replace('-', ' / '))}</span>` : ''}</h3>
    <div class="filelist">${listHtml}</div>${launches()}</section>`
}

function meter() {
  if (current.readOnly) return ''
  const val = current.progress
  const known = val != null && Number.isFinite(Number(val))
  const number = `<label class="amount"><input aria-label="总进度百分比" type="number" min="0" max="100" step="1" value="${known ? val : ''}" placeholder="—">%</label>`
  const range = `<input aria-label="调整总进度" class="slider" type="range" min="0" max="100" value="${known ? val : 0}">`
  const presets = `<div class="presets">${[0, 25, 50, 75, 100].map(v => button('percent:' + v, v + '%', '', 'bare')).join('')}</div>`
  return `<div class="meter${known ? '' : ' unknown'}" style="--value:${known ? val : 0}%">
    <div class="dial">${number}</div><div><h3>总进度</h3>${range}${presets}</div></div>`
}

function timeline(compact = false) {
  const memory = button('memory', '项目记忆', 'History', 'bare')
  return `<section class="timeline"><h3>工作记录 <span>${esc(current.date || '')}</span> ${compact ? launchButton() : memory}</h3>
    <div class="event"><time>笔记</time><textarea data-edit="note" aria-label="最近进展" rows="2" placeholder="记下最新进展…">${esc(current.note || '')}</textarea></div>
    <div class="todo"><span>下一步</span><textarea data-edit="next" aria-label="下一步" rows="2" placeholder="准备接着做什么？">${esc(current.next || '')}</textarea></div>
  </section>`
}

function tile(item, large = false, caption = '', action = 'tile:' + item.id) {
  if (!item) return ''
  const [w, h] = item.size || [1, 1]
  const hasState = item.status != null && Boolean(statuses[item.status])
  const stateLabel = item.readOnly ? ' · 只读' : hasState ? ' · ' + statuses[item.status] : ''
  const isGroup = item.isCluster || item.isCategory || item.role === 'organizer' || (typeof membersOf === 'function' && membersOf(item.id).length > 0)
  const badge = !caption && isGroup ? '<em class="cluster-mark">' + icon('Layers3') + '</em>' : caption
  return `<button data-action="${esc(action)}" class="tile" style="--state:${hasState ? colors[item.status] : 'var(--low, #6b7085)'};--w:${w};--h:${h}" title="${esc(item.name)}${stateLabel}">
    ${picture(item)}<b>${esc(item.name)}</b>${badge}${large ? `<small>${w}×${h}</small>` : ''}
  </button>`
}

function foldButton(open) {
  return `<button class="bare fold-button" data-action="fold" aria-expanded="${open}">${open ? shrinkIcon + '收回' : icon('Maximize2') + '展开全部'}</button>`
}

function compactRow() {
  return `<button class="recap" data-action="fold" title="恢复工作记录">${icon('ChevronDown')}工作记录
    ${current.date ? `<time>${esc(current.date)}</time>` : ''}<span>${esc(current.note) || '暂无进展'}</span><b>${current.progress == null ? '' : current.progress + '%'}</b></button>`
}

function relationCandidatesHtml() {
  return ''
}

function facetsMenu() {
  return `<aside class="relations"><h3>关联方式</h3><div class="facets">${viewFacets().map(([key, label, glyph]) =>
    `<button data-action="filter:${key}" aria-pressed="${key === relation}" title="${esc(label)}">
      ${icon(glyph)}<span>${label}</span><small>${related(key).length}</small></button>`).join('')}</div>
    <div class="active-relation">${esc(relationBasisText())}</div>
    ${relationCandidatesHtml()}
  </aside>`
}

function revisedGallery(open = expanded) {
  const items = related(relation)
  const sp = relation === 'members' ? insideSpace(current.id) : ''
  const width = relation === 'members' ? Math.max(3, ...items.map(x => sizeIn(sp, x.id)[0])) : 3
  const wellCls = relation === 'members' ? `well sized ${current.readOnly ? '' : 'members'}` : 'well'
  const wellAttr = relation === 'members' ? `data-space="${esc(sp)}" style="--count:${width}"` : ''
  return `<div class="related ${items.length <= 3 ? 'few' : ''}">
    <section class="gallery"><h3>关联磁贴 <span class="count">${items.length}</span>
      <span class="pager" hidden>${button('scroll:-1', '', 'ChevronDown', 'bare', '向上滚动')}<small></small>${button('scroll:1', '', 'ChevronDown', 'bare', '向下滚动')}</span>
      ${foldButton(open)}</h3>
      <div class="${wellCls}" ${wellAttr} tabindex="0" role="region" aria-label="滚动浏览关联磁贴">${items.map(item => tile(sp ? { ...item, size: sizeIn(sp, item.id) } : item)).join('') || '<div class="none">暂无关联磁贴</div>'}</div>
    </section>${facetsMenu()}</div>`
}

function detailSheet() {
  const open = expanded
  const isGroup = current.isCluster || current.isCategory || current.role === 'organizer'
  const sheet = `<article class="sheet revision E v3 G${open ? ' open' : ''}" aria-label="${isGroup ? '集群' : '项目'}详情">
    <div class="top">${cover()}${title()}${sizing()}${button('close', '', 'X', 'bare close', '关闭详情')}</div>
    ${compactRow()}
    <div class="info">${timeline(true)}<div>${meter()}${recentPanel()}</div></div>
    ${revisedGallery(open)}</article>`
  if (!trail.length || page !== 'detail') return sheet
  const from = trail.at(-1)
  const hint = '返回 ' + esc(from.current.name)
  return `<div class="detail-frame">${button('back', '', 'ArrowLeft', 'back', hint)}${sheet}</div>`
}

function draw() {
  galleryWatcher?.disconnect()
  drawWorkspace()
}

function setPercent(value, source) {
  if (!Number.isFinite(value)) return
  current.progress = Math.max(0, Math.min(100, Math.round(value)))
  const el = $('.meter')
  if (!el) return
  el.classList.remove('unknown')
  el.style.setProperty('--value', current.progress + '%')
  el.querySelectorAll('input').forEach(inp => {
    if (inp !== source) inp.value = current.progress
  })
}

function scrollGallery(direction) {
  const well = $('.well')
  const firstTile = well?.querySelector('.tile')
  if (!firstTile) return
  const step = firstTile.offsetHeight + parseFloat(getComputedStyle(well).rowGap)
  well.scrollBy({ top: direction * step, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}

let galleryWatcher
function bindDetailControls() {
  galleryWatcher = new ResizeObserver(entries => entries.forEach(({ target }) => updatePager(target)))
  function updatePager(well) {
    const pager = well.parentElement?.querySelector('.pager')
    if (!pager) return
    pager.hidden = well.scrollHeight <= well.clientHeight + 1
    if (pager.hidden) return
    const tiles = Array.from(well.querySelectorAll('.tile'))
    const bounds = well.getBoundingClientRect()
    const visible = tiles.filter(t => {
      const rect = t.getBoundingClientRect()
      const middle = rect.top + rect.height / 2
      return middle > bounds.top && middle < bounds.bottom
    })
    if (!visible.length) return
    pager.querySelector('small').textContent = (tiles.indexOf(visible[0]) + 1) + '–' + (tiles.indexOf(visible.at(-1)) + 1)
    pager.firstElementChild.disabled = well.scrollTop < 1
    pager.lastElementChild.disabled = well.scrollTop + well.clientHeight >= well.scrollHeight - 1
  }
  stage.querySelectorAll('.well').forEach(well => {
    galleryWatcher.observe(well)
    well.onscroll = () => updatePager(well)
    updatePager(well)
  })
  if (page !== 'detail') return
  const number = $('.amount input')
  if (!number) return
  number.onfocus = () => number.select()
  number.oninput = () => setPercent(number.valueAsNumber, number)
  number.onblur = () => current.progress != null && setPercent(current.progress)
  number.onkeydown = e => { if (e.key === 'Enter') number.blur() }
  const slider = $('.slider')
  if (slider) slider.oninput = e => setPercent(e.target.valueAsNumber)
}

function bindMatrix() {
  const grid = $('.matrix')
  const output = $('.sizing output')
  if (!grid || !output || !currentSpace) return
  const space = currentSpace, key = String(current.id)
  let anchor, point, moved, pointer, release
  function cell(event) {
    const rect = grid.getBoundingClientRect()
    const clamp = n => Math.min(3, Math.max(0, Math.floor(n * 4 / rect.width)))
    return [clamp(event.clientX - rect.left), clamp(event.clientY - rect.top)]
  }
  function paint([x, y], [u, v]) {
    const w = Math.abs(x - u) + 1, h = Math.abs(y - v) + 1
    const left = Math.min(x, u), top = Math.min(y, v)
    Array.from(grid.children).forEach((el, i) => {
      el.classList.toggle('lit', i % 4 >= left && i % 4 < left + w && i >= top * 4 && i < (top + h) * 4)
    })
    output.textContent = w + ' × ' + h
    return [w, h]
  }
  function endHold() { release?.(); release = null }
  function restore() {
    pointer = undefined
    grid.classList.remove('dragging')
    paint([0, 0], (current.size || [1, 1]).map(n => n - 1))
    endHold()
  }
  grid.onpointerdown = event => {
    if (pointer !== undefined || event.button !== 0 || release) return
    release = C2.queue.hold()
    grid.focus({ preventScroll: true })
    pointer = event.pointerId
    grid.setPointerCapture(pointer)
    anchor = point = cell(event)
    moved = false
    grid.classList.add('dragging')
    paint(anchor, point)
  }
  grid.onpointermove = event => {
    if (event.pointerId !== pointer) return
    point = cell(event)
    if (anchor[0] !== point[0] || anchor[1] !== point[1]) moved = true
    paint(anchor, point)
  }
  grid.onpointerup = event => {
    if (event.pointerId !== pointer) return
    try {
      point = cell(event)
      const single = !moved && point[0] === anchor[0] && point[1] === anchor[1]
      current.size = paint(single ? [0, 0] : anchor, point)
      pointer = undefined
      grid.classList.remove('dragging')
      C2.resize(space, key, [...current.size])
    } finally { endHold() }
  }
  grid.onlostpointercapture = grid.onpointercancel = () => { if (pointer !== undefined) restore(); else endHold() }
  grid.onkeydown = event => {
    if (event.key === 'Escape' && pointer !== undefined) { event.stopPropagation(); restore(); return }
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key]
    if (!step) return
    event.preventDefault()
    current.size = (current.size || [1, 1]).map((v, i) => Math.max(1, Math.min(4, v + step[i])))
    restore()
    C2.resize(space, key, [...current.size])
  }
}

let toastTimer
function notify(message) {
  const el = $('#toast')
  el.textContent = message
  el.classList.add('show')
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => el.classList.remove('show'), 2600)
}

function popup(titleText, bodyHtml) {
  dialog.innerHTML = `<div class="dialog-title"><h2>${esc(titleText)}</h2>${button('dismiss', '', 'X', 'bare', '关闭窗口')}</div>${bodyHtml}`
  dialog.showModal()
}

function openPaymentsModal() {
  const fin = current.finance || ['0', '0', '0', '0']
  popup('项目收支', `<form id="money"><div class="amounts">${['已收', '待收', '已付', '待付'].map((label, i) =>
    `<label>${label}（元）<input type="number" min="0" step=".01" value="${fin[i]}" required></label>`).join('')}</div>
    <button type="submit" class="on">应用到演示</button></form>`)
  $('#money').onsubmit = e => {
    e.preventDefault()
    current.finance = Array.from(dialog.querySelectorAll('input'), i => i.value)
    dialog.close()
    draw()
  }
}

function toggleGallery(open) {
  const sheet = $('.v3')
  const old = $('.related')
  if (!sheet || !old) return
  const start = old.getBoundingClientRect().top
  const height = sheet.getBoundingClientRect().height
  const scroll = $('.well')?.scrollTop || 0
  const keyboardFocus = old.contains(document.activeElement) || document.activeElement?.matches('.recap')
  expanded = open
  sheet.classList.toggle('open', open)
  $('.recap').outerHTML = compactRow()
  old.outerHTML = revisedGallery(open)
  galleryWatcher?.disconnect()
  bindDetailControls()
  if ($('.well')) $('.well').scrollTop = scroll
  if (keyboardFocus) $('.fold-button')?.focus({ preventScroll: true })
  const panel = $('.related')
  sheet.getAnimations().forEach(a => a.cancel())
  const delta = start - panel.getBoundingClientRect().top
  if (!delta || matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const motion = { duration: 290, easing: 'cubic-bezier(.22,.75,.23,1)' }
  const end = sheet.getBoundingClientRect().height
  if (open) {
    sheet.style.setProperty('--header-height', $('.top').offsetHeight + 'px')
    sheet.classList.add('lifting')
    setTimeout(() => sheet.classList.remove('lifting'), motion.duration)
  }
  sheet.animate([{ height: height + 'px' }, { height: end + 'px' }], motion)
  panel.animate([{ transform: 'translateY(' + delta + 'px)' }, { transform: 'translateY(0)' }], motion)
  $(open ? '.recap' : '.info').animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, delay: 55, fill: 'backwards' })
}

function highlightSource(from) {
  if (!from) return
  const well = $('.well')
  const node = well?.querySelector(`[data-action="tile:${CSS.escape(String(from.id))}"]`)
  if (!node) return
  const bounds = well.getBoundingClientRect()
  const rect = node.getBoundingClientRect()
  if (rect.top < bounds.top || rect.bottom > bounds.bottom) {
    well.scrollTop += rect.top - bounds.top - (bounds.height - rect.height) / 2
  }
  const bottom = node.getBoundingClientRect().bottom
  if (bottom > window.innerHeight - 12) stage.scrollBy(0, bottom - window.innerHeight + 12)
  node.classList.add('origin')
  node.setAttribute('aria-label', node.title + '，刚刚查看')
}

function snapshot() {
  return {
    current,
    currentSpace,
    relation,
    page,
    expanded,
    scroll: stage.scrollTop,
    wellScroll: $('.well')?.scrollTop || 0,
  }
}

function previous() {
  if (typeof flushPendingProgress === 'function') flushPendingProgress()
  const departing = current
  const last = trail.pop()
  if (!last) return
  ;({ current, currentSpace, relation, page, expanded } = last)
  if (currentSpace && current) current.size = sizeIn(currentSpace, current.id)
  draw()
  if ($('.well')) $('.well').scrollTop = last.wellScroll || 0
  stage.scrollTop = last.scroll || 0
  const shouldHighlight = current.isCluster || current.isCategory ||
    (typeof membersOf === 'function' && membersOf(current.id).length > 0) ||
    related(relation).some(x => String(x.id) === String(departing.id))
  if (shouldHighlight) highlightSource(departing)
}

function spaceForRelatedJump(targetId) {
  const id = String(targetId)
  if (current && (current.isCluster || current.isCategory || membersOf(current.id).length > 0)) {
    const inner = insideSpace(current.id)
    if (spaceItems(inner).includes(id)) return inner
  }
  if (currentSpace && spaceItems(currentSpace).includes(id)) return currentSpace
  const act = activeSpace()
  if (spaceItems(act).includes(id)) return act
  return null
}

function spaceContainingProduct(targetId) {
  const id = String(targetId)
  const act = activeSpace()
  if (spaceItems(act).includes(id)) return act
  for (const [sp, list] of Object.entries(layout?.spaces || {})) {
    if (list.includes(id)) return sp
  }
  return null
}

stage.addEventListener('input', event => {
  const key = event.target.dataset.edit
  if (key && current) current[key] = event.target.value
})

stage.addEventListener('focusout', event => {
  const el = event.target
  if (el.closest('.rename') && el.tagName === 'INPUT' && AtlasBridge.demo) {
    current.name = el.value.trim() || current.name
    el.value = current.name
    saveLayout()
    renderDesk()
  }
})

document.addEventListener('keydown', event => {
  if (dialog.open || event.defaultPrevented || page !== 'detail') return
  if (event.target.matches('.rename input')) {
    if (event.key === 'Escape') event.target.value = current.name
    if (['Escape', 'Enter'].includes(event.key)) event.target.blur()
    return
  }
  if (event.key === 'Escape' && expanded) toggleGallery(false)
  else if (event.key === 'Escape') { event.preventDefault(); $('.close')?.click() }
})

$('#upload').onchange = event => {
  if (!AtlasBridge.demo) return
  const file = event.target.files[0]
  if (!file?.type.startsWith('image/')) return
  if (current.photo?.startsWith('blob:')) URL.revokeObjectURL(current.photo)
  current.photo = URL.createObjectURL(file)
  event.target.value = ''
  draw()
}

document.addEventListener('click', event => {
  const control = event.target.closest('[data-action]')
  if (!control) return
  const raw = control.dataset.action
  const idx = raw.indexOf(':')
  const action = idx < 0 ? raw : raw.slice(0, idx)
  const value = idx < 0 ? '' : raw.slice(idx + 1)
  switch (action) {
    case 'path':
      if (value.startsWith('cluster:')) {
        const cid = value.slice(8)
        openCluster(cid, spaceContainingProduct(cid))
      }
      return
    case 'fold': toggleGallery(!expanded); return
    case 'profit':
    case 'money': openPaymentsModal(); return
    case 'dismiss': dialog.close(); return
    case 'rename': $('.rename input')?.select(); return
    case 'cover': $('#upload').click(); return
    case 'memory': popup('项目记忆', `<p>${esc(current.note || '暂无项目记忆。')}</p>`); return
    case 'status':
      popup('修改状态', statuses.map((name, i) => button('state:' + i, status({ status: i }), '', current.status === i ? 'on' : '')).join(''))
      return
    case 'state':
      current.status = Number(value)
      dialog.close()
      draw()
      return
    case 'folder': notify('演示模式 · 工作目录'); return
    case 'code': notify('演示模式 · VS Code'); return
    case 'launch': notify('演示模式 · 启动目录'); return
    case 'recent': notify('演示模式 · ' + (recentFiles()[Number(value)]?.[0] || '文件')); return
    case 'percent': setPercent(Number(value)); return
    case 'scroll': scrollGallery(Number(value)); return
    case 'filter': relation = value; draw(); return
    case 'close': closeWorkspace(); return
    case 'back': previous(); return
    case 'tile': {
      if (page !== 'detail') {
        const sp = control.dataset.space || control.closest('[data-space]')?.dataset.space || activeSpace()
        openWorkspaceItem(value, itemFor(value), sp)
        return
      }
      const nextItem = itemFor(value)
      if (!nextItem) return
      if (trail.at(-1)?.current && String(trail.at(-1).current.id) === String(nextItem.id)) {
        previous()
        return
      }
      if (typeof flushPendingProgress === 'function') flushPendingProgress()
      trail.push(snapshot())
      const nextSpace = spaceForRelatedJump(value)
      currentSpace = nextSpace
      if (nextSpace) nextItem.size = sizeIn(nextSpace, nextItem.id)
      const prevWasGroup = current.isCluster || current.isCategory || membersOf(current.id).length > 0
      current = nextItem
      expanded = false
      if (prevWasGroup || membersOf(current.id).length) relation = defaultRelationFor(current)
      else if (!related(relation).length) relation = defaultRelationFor(current)
      page = 'detail'
      draw()
      return
    }
  }
})
