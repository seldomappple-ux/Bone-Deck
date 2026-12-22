import { gesture, reorder, restore, type Board } from '../engine/layout'
import { combine, describe, drop, editMembers, placeOnTab, queue, sortMembers, size } from '../adapters/model'
import { interaction } from './gesture'
import { capture } from './motion'
let finish: ((save: boolean) => void) | undefined,
  lifted = false,
  blocked = false
export const cancel = () => finish?.(false)
export const active = () => lifted
export const suppress = () => blocked
const rect = (el: HTMLElement) => el.getBoundingClientRect()
const translate = (x: number, y: number) => `translate3d(${x}px,${y}px,0)`
function begin(e: PointerEvent) {
  if (finish || !e.isPrimary || e.button !== 0 || page !== 'desktop' || isFiltered() || queue.recovering)
    return
  const source = (e.target as Element).closest<HTMLElement>('[data-member],[data-key]')
  if (!source) return
  const el = source,
    grid = el.closest<HTMLElement>('.free')!
  const member = el.dataset.member,
    key = member ?? el.dataset.key!,
    space = el.dataset.space!
  if (member && !space.startsWith('inside:') && !space.startsWith('card:')) return
  const parent = member ? el.closest<HTMLElement>('.cluster') : null
  const s = describe(activeSpace(), columns, null),
    base = restore(s)
  const nodes = Array.from(grid.querySelectorAll<HTMLElement>('[data-key]'))
  const intent = interaction(el, grid, space, key, base, parent)
  const touch = e.pointerType === 'touch',
    start = performance.now()
  const controller = new AbortController(),
    signal = controller.signal
  signal.addEventListener('abort', queue.hold(), { once: true })
  let x = e.clientX,
    y = e.clientY,
    frame = 0,
    last = '',
    target = base,
    origin: DOMRect,
    step = 0
  let oldStyle = '',
    previousX = -1,
    previousY = -1,
    gap = 0
  const initialScroll = desk.scrollTop
  function show(next: Board) {
    if (next === target) return
    target = next
    for (const node of nodes) {
      if (node === el) continue
      const k = node.dataset.key!,
        a = base[k],
        b = next[k]
      const value = a.x === b.x && a.y === b.y ? '' : translate((b.x - a.x) * step, (b.y - a.y) * step)
      if (node.style.transform !== value) node.style.transform = value
    }
  }
  function paint(releasing = false) {
    if (!lifted) return
    el.style.transform = translate(x - e.clientX, y - e.clientY) + ' scale(var(--grip))'
    const {target: armed, nested} = intent.result()
    el.toggleAttribute('data-armed', !!armed || !!nested)
    const ratio = nested ? 0.55 : armed
      ? Math.min(
          0.78,
          ((base[armed].w * step - gap) * 0.59) / origin.width,
          ((base[armed].h * step - gap) * 0.59) / origin.height,
        )
      : 1.045
    el.style.setProperty('--grip', String(ratio))
    if (intent.checkTab(x, y, step, gap)) {
      last = ''
      show(base)
      return
    }
    const bounds = rect(desk)
    const speed = Math.max(0, 54 - (bounds.bottom - y)) - Math.max(0, 54 - (y - bounds.top))
    if (speed && !intent.result().zone && !parent?.contains(document.elementFromPoint(x, y)))
      desk.scrollTop += Math.max(-18, Math.min(18, speed * 0.28))
    const g = rect(grid)
    if (parent) {
      const p = rect(parent),
        left = g.left + base[parent.dataset.key!].x * step,
        top = g.top + base[parent.dataset.key!].y * step
      if (x >= left && x <= left + p.width && y >= top && y <= top + p.height) {
        last = ''
        show(base)
        intent.inside(x, y)
        return
      }
    }
    if (y < Math.max(bounds.top, g.top - 10) || x < g.left - 10 || x > g.right + 10) {
      intent.reset()
      last = ''
      show(base)
      return
    }
    if (intent.sample(x - g.x, y - g.y, step, gap) && (!releasing || intent.result().zone)) {
      last = ''
      show(base)

      return
    }
    if (space.startsWith('card:')) return
    const slot = (v: number, prev: number) =>
      prev >= 0 && Math.abs(v - prev - 0.5) < 0.59 ? prev : Math.max(0, Math.floor(v))
    const col = Math.min(columns - 1, slot((x - g.x + gap / 2) / step, previousX))
    const row = slot((y - g.y + gap / 2) / step, previousY)
    previousX = col
    previousY = row
    const id = col + ',' + row
    if (id === last) return
    last = id
    show(
      reorder(base, columns, key, col, row, (k) =>
        member && k === key && !base[key] ? size(space, k) : s.size(k),
      ),
    )
  }
  function tick() {
    paint()
    frame = requestAnimationFrame(tick)
  }
  function lift() {
    if (lifted || !finish) return
    lifted = true
    clearTimeout(timer)
    origin = rect(el)
    // A new grab takes over from the previous landing, including its transform.
    for (const animation of el.getAnimations()) {
      if (animation.id === 'desktop-landing') animation.cancel()
    }
    gap = parseFloat(getComputedStyle(grid).columnGap)
    step = (rect(grid).width + gap) / columns
    oldStyle = el.style.cssText
    for (const node of nodes) node.classList.add('flowing')
    grid.style.minHeight = rect(grid).height + step * 2 + 'px'
    grid.style.paddingBottom = step * 2 + 'px'
    el.setAttribute('popover', 'manual')
    el.showPopover()
    el.classList.add('lifted')
    Object.assign(el.style, {
      transformOrigin: e.clientX - origin.x + 'px ' + (e.clientY - origin.y) + 'px',
      left: origin.left + 'px',
      top: origin.top + 'px',
      width: origin.width + 'px',
      height: origin.height + 'px',
    })
    if (el.hasPointerCapture(e.pointerId) === false)
      try {
        el.setPointerCapture(e.pointerId)
      } catch {
        /* pointer ended */
      }
    tick()
  }
  const timer = window.setTimeout(() => {
    if (touch) lift()
  }, 300)
  finish = (save) => {
    clearTimeout(timer)
    controller.abort()
    finish = undefined
    if (!lifted) return
    cancelAnimationFrame(frame)
    if (save) paint(true)
    const animate = capture(grid)
    const action = intent.result()
    const held = rect(el)
    intent.cleanup()
    lifted = false
    blocked = true
    if (e.buttons && !save) {
      window.addEventListener('pointerup', () => setTimeout(() => (blocked = false), 0), {
        capture: true,
        once: true,
      })
    } else setTimeout(() => (blocked = false), 0)
    el.removeAttribute('data-armed')
    el.hidePopover()
    el.removeAttribute('popover')
    el.classList.remove('lifted')
    el.style.cssText = oldStyle
    for (const node of nodes) {
      node.classList.remove('flowing')
      if (node !== el) node.style.removeProperty('transform')
    }
    grid.style.minHeight = grid.style.paddingBottom = ''
    const commit = save && !!(target !== base || action.target || action.order || action.tab || action.nested)
    let owner: string | undefined
    if (save && action.tab && action.cross) placeOnTab(action.tab, key, space, action.cross)
    else if (save && action.target)
      owner = combine(
        space,
        key,
        action.target,
        action.zone === 'merge',
        base,
        Math.abs(y - e.clientY + desk.scrollTop - initialScroll) > Math.abs(x - e.clientX),
      )
    else if (save && action.nested) editMembers(space, key, action.nested.id, action.nested.mode)
    else if (save && action.order) sortMembers(space, action.order, base)
    else if (commit) drop(key, space, target)
    else desk.scrollTop = initialScroll
    animate({ key, el, held, owner, commit, target: action.target, tab: save ? action.tab : undefined })
  }
  window.addEventListener(
    'pointermove',
    (m) => {
      if (m.pointerId !== e.pointerId) return
      x = m.clientX
      y = m.clientY
      if (lifted) return
      const action = gesture(touch, Math.hypot(x - e.clientX, y - e.clientY), performance.now() - start)
      if (action === 'cancel') cancel()
      if (action === 'lift') lift()
    },
    { signal, capture: true },
  )
  window.addEventListener(
    'pointerup',
    (m) => {
      if (m.pointerId === e.pointerId) {
        x = m.clientX
        y = m.clientY
        finish?.(true)
      }
    },
    { signal, capture: true },
  )
  window.addEventListener('pointercancel', cancel, { signal })
  window.addEventListener('blur', cancel, { signal })
}
export function install() {
  window.addEventListener(
    'pointerdown',
    (e) => {
      if (e.isPrimary && finish) cancel()
      blocked = false
    },
    true,
  )
  desk.addEventListener('pointerdown', begin)
  desk.addEventListener('dragstart', (e) => e.preventDefault())
  desk.addEventListener(
    'touchmove',
    (e) => {
      if (lifted && e.cancelable) e.preventDefault()
    },
    { passive: false },
  )
  window.addEventListener(
    'keydown',
    (e) => {
      if (e.key === 'Escape' && finish) {
        e.preventDefault()
        e.stopImmediatePropagation()
        cancel()
        return
      }
      if (page !== 'desktop' || (e.target as Element).closest('input,textarea,[contenteditable],dialog'))
        return
      if (e.key === 'Escape' && isFiltered()) labAction('clear')
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        cancel()
        undo()
      }
    },
    true,
  )
}
