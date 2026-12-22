import { contains, Dwell, type Hit, type Zone } from '../engine/intent'
import { flow, reading, reorder, restore, type Board } from '../engine/layout'
import { cluster, describe, size } from '../adapters/model'
import { preferences } from '../store/preferences'
import { tabPreviews } from './variants'

export function interaction(
  el: HTMLElement,
  grid: HTMLElement,
  source: string,
  key: string,
  base: Board,
  parent: HTMLElement | null,
) {
  const dwell = new Dwell()
  const memberDwell = new Dwell()
  let nested: { id: string; mode: Zone; node: HTMLElement } | undefined
  const group = parent?.dataset.key
  const inner = parent?.querySelector<HTMLElement>('.inside')
  const ids = layout.spaces[source]
  const kids = Array.from(inner?.querySelectorAll<HTMLElement>('[data-member]') ?? [])
  const innerCols = group ? base[group].w : 1
  const cells = inner ? flow(ids, innerCols, (k) => size(source, k)) : {}
  const nodes = Array.from(grid.querySelectorAll<HTMLElement>('[data-key]'))
  const eligible =
    (activeSpace().startsWith('tab:') && !cluster(key)) ||
    (source.startsWith('card:') && !cluster(key) && !key.startsWith('guide:'))
  const hits = eligible
    ? nodes.filter(
        (n) =>
          n !== el &&
          n !== parent &&
          n.dataset.key !== key &&
          !membersOf(n.dataset.key!).includes(key) &&
          canContain(n.dataset.key!, key),
      )
    : []
  const tabs = activeSpace().startsWith('tab:')
    ? Array.from(desk.querySelectorAll<HTMLElement>('.desk-status [data-filter-index]'))
    : []
  let over: HTMLElement | undefined, order: string[] | undefined, zone: Zone | undefined
  let insideTarget = -1
  let hover = '',
    since = 0,
    tab = '',
    cross: Board | undefined,
    preview: HTMLElement | undefined
  function resetInner() {
    memberDwell.reset()
    if (nested) {
      delete nested.node.dataset.hint
      delete nested.node.dataset.drop
      nested = undefined
    }
    if (order) for (const n of kids) if (n !== el) n.style.transform = ''
    order = undefined
    insideTarget = -1
  }
  function resetHit() {
    if (over) {
      delete over.dataset.drop
      delete over.dataset.hint
    }
    over = undefined
    zone = undefined
  }
  function clearTab() {
    if (preview) for (const n of preview.querySelectorAll<HTMLElement>('[data-key]')) n.style.translate = ''
    preview?.remove()
    preview = undefined
    tab = ''
    cross = undefined
    grid.classList.remove('away')
    for (const btn of tabs) delete btn.dataset.pending
  }
  function checkTab(x: number, y: number, step: number, gap: number) {
    const btn = tabs.find((n) => contains(n.getBoundingClientRect(), x, y))
    const id = btn ? desktops[Number(btn.dataset.filterIndex)]?.id : ''
    if (hover !== id) {
      hover = id
      since = performance.now()
    }
    if (id && id !== (tab || desktopId) && performance.now() - since >= 400) {
      clearTab()
      if (id !== desktopId) {
        preview = tabPreviews.get(id)
        if (preview) {
          tab = id
          grid.classList.add('away')
          desk.querySelector('.tab-preview')!.append(preview)
          desk.scrollTop = 0
          btn!.dataset.pending = 'true'
        }
      }
    }
    if (preview) {
      const sp = describe(`tab:${tab}`, columns, null),
        b = restore(sp)
      const r = preview.getBoundingClientRect()
      const col = Math.max(0, Math.min(columns - 1, Math.floor((x - r.left + gap / 2) / step)))
      const row = Math.max(0, Math.floor((y - r.top + gap / 2) / step))
      const sz = (k: string) => (k === key && !b[k] && !cluster(k) ? size(source, k) : sp.size(k))
      cross = btn
        ? b[key]
          ? b
          : flow([...reading(b, columns), key], columns, sz, b)
        : reorder(b, columns, key, col, row, sz)
      for (const n of preview.querySelectorAll<HTMLElement>('[data-key]')) {
        const k = n.dataset.key!,
          a = b[k],
          z = cross[k]
        n.style.translate = (z.x - a.x) * step + 'px ' + (z.y - a.y) * step + 'px'
      }
    }
    if (btn || preview) {
      resetHit()
      dwell.reset()
      resetInner()
      return true
    }
    return false
  }
  function inside(x: number, y: number) {
    resetHit()
    dwell.reset()
    if (!inner) return
    const clip = inner.getBoundingClientRect()
    if (!contains(clip, x, y)) {
      resetInner()
      return
    }
    if (y < clip.top + 16) inner.scrollTop -= 5
    if (y > clip.bottom - 16) inner.scrollTop += 5
    const css = getComputedStyle(inner),
      cell = parseFloat(css.getPropertyValue('--cell')),
      gap = parseFloat(css.rowGap)
    const step = cell + gap,
      left = clip.left + (inner.clientWidth - innerCols * step + gap) / 2
    const col = Math.floor((x - left + gap / 2) / step),
      row = Math.floor((y - clip.top + inner.scrollTop + gap / 2) / step)
    const to = ids.findIndex((k) => {
      const r = cells[k]
      return col >= r.x && col < r.x + r.w && row >= r.y && row < r.y + r.h
    })
    if (to < 0 || ids[to] === key) {
      resetInner()
      return
    }
    if (eligible && source.startsWith('inside:')) {
      const id = ids[to], r = cells[id]
      const zone = memberDwell.sample(preferences.gesture, {
        key: id, left: left + r.x * step, top: clip.top + r.y * step - inner.scrollTop,
        width: r.w * step - gap, height: r.h * step - gap, group: cluster(id),
      }, x, y, performance.now())
      if (zone && zone !== 'steady' && memberDwell.armed?.key === id && !membersOf(id).includes(key)) {
        if (order) for (const n of kids) if (n !== el) n.style.transform = ''
        order = undefined
        insideTarget = -1
        const node = kids[to]
        nested = { id, mode: zone, node }
        node.dataset.drop = zone
        node.dataset.hint = zone === 'join' ? '加入集群' : zone === 'child' ? '放入项目' : '合并集群'
        return
      }
      if (nested) resetInner()
    }
    if (insideTarget === to) return
    insideTarget = to
    order = ids.filter((k) => k !== key)
    order.splice(to, 0, key)
    const next = flow(order, innerCols, (k) => size(source, k))
    for (const n of kids) {
      if (n === el) continue
      const k = n.dataset.member!,
        a = cells[k],
        b = next[k]
      n.style.transform = 'translate3d(' + (b.x - a.x) * step + 'px,' + (b.y - a.y) * step + 'px,0)'
    }
  }
  function sample(x: number, y: number, step: number, gap: number) {
    resetInner()
    let hit: Hit | undefined
    for (const node of hits) {
      const k = node.dataset.key!,
        r = base[k]
      const box = {
        key: k,
        left: r.x * step,
        top: r.y * step,
        width: r.w * step - gap,
        height: r.h * step - gap,
        group: node.matches('.cluster'),
      }
      if (contains(box, x, y)) {
        hit = box
        break
      }
    }
    const next = dwell.sample(preferences.gesture, hit, x, y, performance.now())
    if (!next || next === 'steady') {
      resetHit()
      return !!next
    }
    const target = hits.find((n) => n.dataset.key === dwell.armed?.key)!
    if (over === target && zone === next) return true
    if (over !== target) resetHit()
    over = target
    zone = next
    over.dataset.drop = zone
    over.dataset.hint = zone === 'join' ? '加入集群' : zone === 'child' ? '放入项目' : '合并集群'
    return true
  }
  return {
    checkTab,
    inside,
    sample,
    reset() {
      resetHit()
      dwell.reset()
      resetInner()
    },
    result: () => ({ tab, cross, order, nested, target: over?.dataset.key, zone }),
    cleanup() {
      clearTab()
      resetHit()
      resetInner()
    },
  }
}
