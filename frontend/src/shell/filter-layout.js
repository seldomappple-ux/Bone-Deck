let cancelFilterMove
function layoutEditor() {
  const { order, side } = filterLayout
  const catalog = filterFields()
  const labels = Object.fromEntries(catalog.map(x => [x.id, x.label]))
  const glyphs = { domain: 'LayoutGrid', group: 'Layers3', project: 'Folder', sort: 'ArrowDownWideNarrow', status: 'Clock3' }
  const chip = id => `<button type="button" class="filter-chip" aria-pressed="false" data-chip="${id}">
    ${icon(glyphs[id])}${labels[id]}<i></i></button>`
  return `<section class="layout-editor">${C2.editor()}
    <div class="layout-heading"><h2>筛选布局</h2>${op('aiResetLayout', '恢复默认', 'RotateCcw', 'layout-reset')}</div>
    <p>左右拖动调整顺序。</p>
    <div class="layout-zone" data-zone="shelf">
      <div class="layout-heading"><h3>概览栏</h3><div class="layout-side">
        ${['left', 'right'].map(key => `<button data-op="aiSide:${key}" aria-pressed="${side === key}">${key === 'left' ? '左上角' : '右上角'}</button>`).join('')}
      </div></div>
      <div class="layout-slots">${order.map(chip).join('')}</div>
    </div>
  </section>`
}

function bindLayoutEditor(editor) {
  const chips = [...editor.querySelectorAll('[data-chip]')]
  const last = chips.length - 1
  let picked = null, dragging = null, skipClick = false
  function clear() {
    if (dragging) skipClick = true
    dragging?.ghost?.remove()
    dragging = null
    picked = null
    cancelFilterMove = null
    for (const chip of chips) {
      chip.classList.remove('moving', 'landing')
      chip.setAttribute('aria-pressed', 'false')
    }
  }
  function move(from, to) {
    clear()
    if (from === to || to < 0 || to > last) return
    const order = [...filterLayout.order]
    order.splice(to, 0, order.splice(from, 1)[0])
    const before = new Map(chips.map(c => [c.dataset.chip, c.getBoundingClientRect()]))
    const scroll = editor.parentElement.scrollTop
    applyFilterLayout({ ...filterLayout, order })
    drawAssistant()
    floater.querySelector('.assist-content').scrollTop = scroll
    floater.querySelector(`[data-chip="${order[to]}"]`).focus({ preventScroll: true })
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return
    for (const chip of floater.querySelectorAll('[data-chip]')) {
      const r = chip.getBoundingClientRect(), b = before.get(chip.dataset.chip)
      const dx = b.x - r.x + (b.width - r.width) / 2, dy = b.y - r.y
      if (dx || dy) chip.animate([{ transform: `translate(${dx}px,${dy}px)`, opacity: .45 }, { transform: 'none', opacity: 1 }],
        { duration: 210, easing: 'cubic-bezier(.2,.8,.25,1)' })
    }
  }
  function destination(e) {
    const node = document.elementFromPoint(e.clientX, e.clientY)
    const zone = node?.closest('[data-zone]')
    if (!zone || !editor.contains(zone) || node.closest('.layout-side')) return -1
    const slots = zone.querySelector('.layout-slots').getBoundingClientRect()
    return Math.max(0, Math.min(last, Math.floor((e.clientX - slots.left) * chips.length / slots.width)))
  }
  chips.forEach((chip, index) => {
    chip.onclick = e => {
      if (skipClick && e.detail) return
      if (picked !== null) return move(picked, index)
      picked = index
      chip.setAttribute('aria-pressed', 'true')
      cancelFilterMove = clear
    }
    chip.onkeydown = e => {
      if (dragging) return
      const targets = { ArrowLeft: index - 1, ArrowRight: index + 1 }
      const to = targets[e.key]
      if (to === undefined) return
      e.preventDefault()
      move(index, to)
    }
    chip.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0 || dragging) return
      skipClick = false
      chip.setPointerCapture(e.pointerId)
      dragging = { pointer: e.pointerId, x: e.clientX, y: e.clientY }
      cancelFilterMove = clear
    }
    chip.onpointermove = e => {
      if (dragging?.pointer !== e.pointerId) return
      const { clientX: x, clientY: y } = e
      if (!dragging.ghost) {
        if (Math.hypot(x - dragging.x, y - dragging.y) < 5) return
        skipClick = true
        picked = null
        for (const c of chips) c.setAttribute('aria-pressed', 'false')
        const ghost = chip.cloneNode(true)
        ghost.removeAttribute('data-chip')
        ghost.classList.add('chip-ghost')
        ghost.inert = true
        document.body.append(ghost)
        dragging.ghost = ghost
        chip.classList.add('moving')
      }
      dragging.ghost.style.transform = `translate(${x}px,${y}px) translate(-50%,-110%) rotate(-3deg)`
      const to = destination(e)
      chips.forEach((c, i) => c.classList.toggle('landing', i === to && i !== index))
    }
    chip.onpointerup = e => {
      if (dragging?.pointer !== e.pointerId) return
      if (dragging.ghost) return move(index, destination(e))
      dragging = null
      if (picked === null) cancelFilterMove = null
    }
    chip.onlostpointercapture = e => {
      if (dragging?.pointer === e.pointerId) clear()
    }
  })
}
