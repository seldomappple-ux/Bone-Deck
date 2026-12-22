// Top bar, search, and hover preview (#inspect) for the C2 workbench.
let workspace = 'L', hovered = null, previewTimer
const desk = document.getElementById('desk')
const deckBar = document.getElementById('deck-bar')
const inspector = document.getElementById('inspect')

function renderBar() {
  deckBar.innerHTML = `<div class="identity" title="Bone Deck"><img alt="" width="29" src="deck.svg">BONE DECK</div>
    <span class="source"><i></i>${AtlasBridge.demo ? '演示数据' : '本机 Atlas'}</span>
    <div class="query">${icon('Search')}<input type="search" autocomplete="off" placeholder="搜索项目、归属或笔记" aria-label="全局搜索"><kbd>/</kbd><div class="hits" hidden></div></div>
    <button data-desk="chat" class="chat" aria-label="AI 对话">${icon('Sparkles')}<span>AI 对话</span></button>
    <button data-desk="settings" aria-label="桌面设置" class="bare">${icon('Settings2')}</button>`
}

const floatingPreview = () => workspace === 'L' && page === 'detail'

function previewPathLabel(obj) {
  const count = typeof membersOf === 'function' ? membersOf(obj.id).length : 0
  if (obj.isCluster || obj.isCategory || obj.role === 'organizer' || count > 0) {
    return `集群 · ${count} 个成员`
  }
  const parents = typeof containersContaining === 'function' ? containersContaining(obj.id) : []
  const parts = []
  if (parents.length) parts.push(parents.map(c => c.name).join(' / '))
  if (obj.project) parts.push(obj.project)
  return parts.join(' · ')
}

function renderPreview(item = null) {
  if (typeof C2 !== 'undefined' && C2.active()) return
  hovered = item
  if (page === 'desktop') {
    inspector.replaceChildren()
    if (typeof updateDashboard === 'function') updateDashboard(item)
    return
  }
  const obj = item || current
  inspector.dataset.hover = String(!!item)
  if (floatingPreview()) {
    inspector.setAttribute('aria-hidden', String(!item))
    if (!item) {
      if (typeof updateDashboard === 'function') updateDashboard(null)
      return
    }
    inspector.dataset.animated = 'true'
  } else {
    inspector.removeAttribute('aria-hidden')
    delete inspector.dataset.animated
  }
  if (!obj) return
  if (typeof C2 !== 'undefined') C2.preview(item)
  if (typeof updateDashboard === 'function') updateDashboard(item)

  const path = previewPathLabel(obj)
  const metaParts = [status(obj)]
  if (obj.domain && obj.domain !== '未分类') metaParts.push(esc(obj.domain))
  const versionHtml = obj.version ? `<span>${esc(obj.version)}</span>` : ''
  const dateHtml = obj.date ? `<time>${esc(obj.date)}</time>` : ''
  const hasProgress = obj.progress != null && Number.isFinite(Number(obj.progress))
  const progressHtml = hasProgress
    ? `<div class="peek-progress"><strong>${obj.progress}%</strong><span><i style="width:${obj.progress}%"></i></span></div>`
    : ''
  const fileHtml = obj.file && obj.file !== '暂无文件'
    ? `<div>${icon('FileText')}<span>${esc(obj.file)}</span></div>`
    : ''
  const isGroup = obj.isCluster || obj.isCategory || obj.role === 'organizer' || (typeof membersOf === 'function' && membersOf(obj.id).length > 0)
  inspector.innerHTML = `<div class="peek">
    <div class="peek-id">
      <div class="thumb">${picture(obj)}</div>
      <div><div class="peek-tag">${item ? '磁贴预览' : isGroup ? '当前集群' : '当前项目'}${path ? `<span>${esc(path)}</span>` : ''}</div>
        <h2>${esc(obj.name)}</h2>
        <div class="peek-meta">${metaParts.join(' · ')} ${versionHtml}</div>
      </div>
    </div>
    ${(obj.note || obj.date) ? `<div class="peek-note"><h3>最近工作 ${dateHtml}</h3><p>${esc(obj.note) || '暂无工作记录'}</p></div>` : ''}
    ${(obj.next || fileHtml) ? `<div class="peek-next"><h3>下一步</h3><p>${esc(obj.next) || '待安排'}</p>${fileHtml}</div>` : ''}
    ${progressHtml}
  </div>`
}

function renderDesk() {}

function drawWorkspace() {
  clearTimeout(previewTimer)
  const oldLayout = document.body.dataset.workspace
  document.body.dataset.workspace = workspace
  document.body.classList.toggle('show-detail', page === 'detail')
  for (const el of [deckBar, inspector, desk]) el.hidden = false
  if (oldLayout !== workspace || !deckBar.children.length) renderBar()
  hideResults()
  renderDesk()
  renderPreview()
  stage.className = 'workspace-layer'
  stage.innerHTML = page === 'detail' ? detailSheet() : ''
  if (page === 'detail') {
    bindDetailControls()
    if (!current.readOnly && currentSpace) bindMatrix()
    stage.scrollTop = 0
    if (typeof syncAssistant === 'function') syncAssistant()
  }
}

function openWorkspaceItem(id, item, sourceSpace) {
  if (typeof flushPendingProgress === 'function') flushPendingProgress()
  const target = item || itemFor(id)
  if (!target) return
  if (page === 'detail' && current !== target) trail.push(snapshot())
  currentSpace = sourceSpace !== undefined ? sourceSpace : activeSpace()
  if (currentSpace) target.size = sizeIn(currentSpace, target.id)
  current = target
  page = 'detail'
  relation = membersOf(target.id).length > 0 || target.isCategory || target.isCluster ? 'members' : defaultRelationFor(target)
  expanded = false
  draw()
}

function closeWorkspace() {
  if (typeof flushPendingProgress === 'function') flushPendingProgress()
  expanded = false
  trail = []
  page = 'desktop'
  draw()
  const input = $('.query input')
  if (input) input.value = sortQuery
  if (typeof syncAssistant === 'function') syncAssistant()
}

function hideResults() {
  const hits = deckBar.querySelector('.hits')
  if (hits) hits.hidden = true
}

function searchDeck(query) {
  if (page !== 'detail') {
    sortQuery = query.trim()
    hideResults()
    refresh()
    return
  }
  const text = query.trim().toLowerCase()
  const list = records.filter(obj =>
    [obj.name, obj.project, ...(obj.domains || []), ...(obj.partners || []), obj.note, obj.next, obj.file]
      .join(' ').toLowerCase().includes(text)
  )
  const hits = $('.hits')
  hits.hidden = false
  hits.innerHTML = list.slice(0, 7).map(x =>
    `<button data-result="${esc(x.id)}">${icon(x.glyph)}<span>${esc(x.name)}</span><small>${esc(x.domain || '')}</small></button>`
  ).join('') || '<p>没有匹配的项目</p>'
}

function dismissSearch() {
  hideResults()
  $('.query input').value = ''
  $('.query input').blur()
}

function deskAction(type) {
  openAssistant(type === 'chat' ? 'chat' : 'desktop')
}

function peekTarget(el) {
  if (!el?.closest || (typeof C2 !== 'undefined' && C2.active())) return null
  const group = el.closest('#desk [data-group]')
  if (group) return itemFor(group.dataset.group) || null
  const node = el.closest('.well .tile, #desk .tile, .hits [data-result]')
  if (!node) return null
  const id = node.dataset.result ?? node.dataset.action?.slice(5)
  return itemFor(id) || null
}

function trackPreview(event) {
  if (!workspace || dialog.open || event.pointerType === 'touch') return
  const target = peekTarget(event.target)
  if (!target) return
  clearTimeout(previewTimer)
  if (target !== hovered) renderPreview(target)
  if (floatingPreview()) {
    const card = event.target.closest('.tile,[data-result],[data-group]')
    const stageTop = stage.getBoundingClientRect().top
    inspector.dataset.lower = String(!!card && card.getBoundingClientRect().top < stageTop + inspector.offsetHeight + 20)
  }
}

function endPreview(event) {
  if (!workspace || !hovered || !peekTarget(event.target) || peekTarget(event.relatedTarget)) return
  clearTimeout(previewTimer)
  previewTimer = setTimeout(() => renderPreview(), floatingPreview() ? 65 : 140)
}

// Exposed edges of the desktop can be inspected while detail is open; clicks on shade close detail.
let underlayTile = null
document.addEventListener('pointermove', e => {
  if (!workspace || page !== 'detail' || e.pointerType === 'touch' || dialog.open) return
  if (!e.target.matches('.workspace-layer,.workspace-layer>.detail-frame')) {
    if (underlayTile && !peekTarget(e.target) && hovered === underlayTile) renderPreview()
    underlayTile = null
    return
  }
  const node = Array.from(desk.querySelectorAll('.tile,.group-label')).find(tile => {
    const clip = (tile.closest('.inside') || desk).getBoundingClientRect()
    if (e.clientY < clip.top || e.clientY >= clip.bottom || e.clientY < desk.getBoundingClientRect().top) return false
    const r = tile.getBoundingClientRect()
    return e.clientX >= r.left && e.clientX < r.right && e.clientY >= r.top && e.clientY < r.bottom
  })
  underlayTile = peekTarget(node)
  if (underlayTile !== hovered) {
    clearTimeout(previewTimer)
    inspector.dataset.lower = 'false'
    renderPreview(underlayTile)
  }
})

function clearFloatingPreview() {
  if (!floatingPreview()) return
  clearTimeout(previewTimer)
  underlayTile = null
  renderPreview()
}
window.addEventListener('blur', clearFloatingPreview)
document.documentElement.addEventListener('pointerleave', clearFloatingPreview)
document.addEventListener('pointerover', trackPreview)
document.addEventListener('pointerout', endPreview)
document.addEventListener('focusin', trackPreview)
document.addEventListener('focusout', endPreview)
document.addEventListener('input', e => {
  if (!workspace) return
  if (e.target.matches('.query input')) searchDeck(e.target.value)
  else if (e.target.closest('.info,.rename,.meter')) requestAnimationFrame(() => renderPreview())
})
document.addEventListener('focusout', e => {
  if (workspace && e.target.matches('.rename input')) renderPreview()
})
document.addEventListener('keydown', e => {
  if (!workspace || dialog.open || e.isComposing) return
  if (e.key === '/' && !e.target.matches('input,textarea')) {
    e.preventDefault()
    $('.query input').focus()
    searchDeck($('.query input').value)
  }
  if (e.key === 'Escape' && (!$('.hits').hidden || e.target.matches('.query input'))) {
    e.preventDefault()
    dismissSearch()
    renderPreview()
  }
  if (e.key === 'Enter' && e.target.matches('.query input')) $('.hits:not([hidden]) button')?.click()
})
document.addEventListener('click', e => {
  if (!workspace) return
  const target = e.target
  const btn = target.closest('button')
  if (!target.closest('.query')) hideResults()
  if (target.matches('.query input')) searchDeck(target.value)
  if (btn?.dataset.desk) deskAction(btn.dataset.desk)
  if (btn?.dataset.result !== undefined) {
    dismissSearch()
    const space = spaceContainingProduct(btn.dataset.result)
    openWorkspaceItem(btn.dataset.result, itemFor(btn.dataset.result), space)
  }
  if (target.matches('.workspace-layer,.workspace-layer>.detail-frame')) closeWorkspace()
  if (btn?.matches('[data-action^="percent:"],[data-action="fold"]')) requestAnimationFrame(() => renderPreview())
})
