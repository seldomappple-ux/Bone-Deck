import { Dwell, type Zone } from '../engine/intent'
import { cluster, editMembers, queue } from '../adapters/model'
import { preferences } from '../store/preferences'

const labels = { move: '调序', merge: '合并', child: '放入项目', join: '放入集群' }
const idOf = (el: HTMLElement) => el.dataset.action!.slice(5)

export function installGalleryDrag() {
  let cancel: (() => void) | undefined
  document.addEventListener('dragstart', e => {
    if ((e.target as Element).closest('.well.members')) e.preventDefault()
  })
  window.addEventListener('keydown', e => {
    if (cancel && e.key === 'Escape') {
      e.stopImmediatePropagation()
      cancel()
    } else if (page === 'detail' && (e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' &&
      !(e.target as Element).closest('input,textarea,[contenteditable],dialog') &&
      document.querySelector('#stage .well.members[data-space^="inside:"]')) {
      e.preventDefault()
      undo()
    }
  }, true)
  document.addEventListener('pointerdown', e => {
    const tile = (e.target as Element).closest<HTMLElement>('#stage .well.members[data-space^="inside:"] .tile')
    if (!tile || cancel || e.button || !e.isPrimary || queue.recovering) return
    const well = tile.parentElement!, source = well.dataset.space!, key = idOf(tile)
    const dwell = new Dwell(), events = new AbortController(), signal = events.signal
    const release = queue.hold(), touch = e.pointerType === 'touch'
    let x = e.clientX, y = e.clientY, frame = 0, startScroll = well.scrollTop
    let target: HTMLElement | undefined, mode: Zone | 'move' = 'move'
    const hint = document.createElement('span')
    hint.className = 'affordance'
    function sample() {
      const el = document.elementFromPoint(x, y)?.closest<HTMLElement>('.tile')
      const next = el && el !== tile && el.parentElement === well ? el : undefined
      if (target !== next) {
        target?.removeAttribute('data-drop')
        hint.remove()
        target = next
        dwell.reset()
      }
      if (!target) return
      const id = idOf(target), { left, top, width, height } = target.getBoundingClientRect()
      const zone = !cluster(key) && !membersOf(id).includes(key) &&
        dwell.sample(preferences.gesture, {key:id, left, top, width, height, group:cluster(id)}, x, y, performance.now())
      mode = !zone || zone === 'steady' ? 'move' : zone
      if (target.dataset.drop !== mode) {
        target.dataset.drop = mode
        hint.textContent = labels[mode]
        target.append(hint)
      }
    }
    function tick() {
      if (!tile!.isConnected) return finish(false)
      const rect = well.getBoundingClientRect()
      if (x > rect.left && x < rect.right && y > rect.top && y < rect.bottom)
        well.scrollTop += y < rect.top + 24 ? -6 : y > rect.bottom - 24 ? 6 : 0
      tile!.style.transform = 'translate3d(' + (x-e.clientX) + 'px,' + (y-e.clientY+well.scrollTop-startScroll) + 'px,0) scale(1.045)'
      sample()
      frame = requestAnimationFrame(tick)
    }
    function lift() {
      if (!tile!.isConnected) return finish(false)
      tile!.setPointerCapture(e.pointerId)
      tile!.classList.add('gallery-lift')
      tick()
    }
    const timer = touch ? window.setTimeout(lift, 300) : 0
    function finish(save: boolean) {
      events.abort()
      cancel = undefined
      clearTimeout(timer)
      release()
      if (!frame) return
      cancelAnimationFrame(frame)
      tile!.classList.remove('gallery-lift')
      tile!.style.removeProperty('transform')
      target?.removeAttribute('data-drop')
      hint.remove()
      const block = (event: MouseEvent) => {
        if (event instanceof PointerEvent && event.pointerId === e.pointerId) { event.preventDefault(); event.stopImmediatePropagation() }
      }
      window.addEventListener('click', block, true)
      setTimeout(() => window.removeEventListener('click', block, true), 100)
      if (save && target) editMembers(source, key, idOf(target), mode)
    }
    cancel = () => finish(false)
    window.addEventListener('pointermove', ev => {
      if (ev.pointerId !== e.pointerId) return
      x = ev.clientX
      y = ev.clientY
      const distance = Math.hypot(x-e.clientX, y-e.clientY)
      if (!frame && touch && distance > 10) finish(false)
      else if (!frame && !touch && distance >= 6) lift()
    }, {signal})
    window.addEventListener('pointerup', ev => {
      if (ev.pointerId !== e.pointerId) return
      if (frame) { x = ev.clientX; y = ev.clientY; sample() }
      finish(true)
    }, {signal})
    window.addEventListener('pointercancel', ev => { if (ev.pointerId === e.pointerId) finish(false) }, {signal})
    window.addEventListener('blur', cancel, {signal})
  })
}

