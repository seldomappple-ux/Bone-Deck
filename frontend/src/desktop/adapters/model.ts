import {
  fit,
  growFrame,
  pairSize,
  restore,
  flow,
  reading,
  type Board,
  type Size,
  type SpaceDescriptor,
} from '../engine/layout'
import { CommitQueue } from '../store/state'
import { preferences } from '../store/preferences'
type Row = {
  space_id: string
  product_id: string
  section: string
  width: number | null
  height: number | null
}
type Operation = {
  op: string
  product?: { id: string; name: string; role: string; member_ids: string[] }
  category_kind?: string
  name?: string
  layout?: Partial<Row> & { x?: number; y?: number }
  container_id?: string
  product_id?: string
  view_id?: string
  product_ids?: string[]
}
type Api = {
  apply: (ops: Operation[]) => Promise<unknown>
  refresh: () => Promise<unknown>
  undo: () => Promise<unknown>
}
let live: Api, rollback: () => void
export const queue = new CommitQueue()
export function connect(api: Api, reload: () => void) {
  live = api
  rollback = reload
}
function recover(e: unknown, reloadFailed: boolean) {
  if (reloadFailed) queue.snapshot(rollback)
  notify(String(e))
}
export function undoLive() {
  queue
    .push(
      () => live.undo(),
      () => live.refresh(),
      recover,
    )
    .then((ok) => {
      if (ok) notify('已撤销上次操作')
    })
}
export function cluster(k: string) {
  const item = itemFor(k)
  return item?.role === 'organizer' || item?.isCluster || membersOf(k).length > 0
}
export function hydrate(rows: Row[]) {
  // Remember pre-C2 dimensions across a position-only write in this session.
  // A membership change or a cleared global lock invalidates the hint.
  const hints = new Map<string, Size>()
  for (const l of rows) {
    if (!l.section.startsWith('cols:')) continue
    const key = tileKey(l.space_id, l.product_id)
    const id = JSON.stringify(['c2-size', key, l.section, membersOf(l.product_id)])
    let hint: Size | undefined
    if (l.width && l.height) {
      hint = [Math.min(4, l.width), Math.min(4, l.height)]
      if (cluster(l.product_id))
        try {
          sessionStorage.setItem(id, JSON.stringify(hint))
        } catch {}
    } else if (cluster(l.product_id)) {
      try {
        hint = JSON.parse(sessionStorage.getItem(id) ?? 'null')
      } catch {}
    }
    if (
      Array.isArray(hint) &&
      hint.length === 2 &&
      hint.every((v) => Number.isInteger(v) && v >= 1 && v <= 4) &&
      (!hints.has(key) || l.section === 'cols:' + columns)
    )
      hints.set(key, hint)
  }
  layout.sizes = Object.fromEntries(hints)
  for (const [sp, ids] of Object.entries(layout.spaces)) {
    if (!sp.startsWith('card:')) continue
    const n = columns || columnCount()
    const board = layout.boards[sp]?.[n]
    if (!board) continue
    const order = new Map(reading(board, n).map((key, i) => [key, i]))
    ids.sort((a, b) => (order.get(a) ?? Infinity) - (order.get(b) ?? Infinity))
  }
  for (const l of rows) {
    if (l.section) continue
    const key = tileKey(l.space_id, l.product_id)
    if (l.width && l.height) layout.sizes[key] = [Math.min(4, l.width), Math.min(4, l.height)]
    else delete layout.sizes[key]
  }
}
export function size(sp: string, k: string): Size {
  const fixed = layout.sizes[tileKey(sp, k)]
  if (fixed) return [...fixed]
  if (!cluster(k) || sp.startsWith('inside:') || sp.startsWith('card:')) return [1, 1]
  return fit(membersOf(k).map((id) => size(insideSpace(k), id)))
}
export function describe(
  id: SpaceDescriptor['id'],
  n: number,
  projection: string[] | null,
): SpaceDescriptor {
  return {
    id,
    columns: n,
    keys: (projection ?? layout.spaces[id] ?? []).filter((k) => itemFor(k)),
    projection: !!projection,
    size: (k) => size(id, k),
    saved: layout.boards[id]?.[n] ?? {},
  }
}
function persist(board: Board, ops: Operation[]) {
  const sp = activeSpace()
  const boards = (layout.boards[sp] ??= {})
  const old = boards[columns] ?? {}
  const resized = new Set(ops.map((op) => op.layout?.product_id))
  for (const [product_id, r] of Object.entries(board)) {
    const prev = old[product_id],
      group = cluster(product_id)
    if (
      !resized.has(product_id) &&
      prev?.x === r.x &&
      prev.y === r.y &&
      (group || (prev.w === r.w && prev.h === r.h))
    )
      continue
    ops.push({
      op: 'set_layout',
      layout: {
        space_id: sp,
        product_id,
        section: 'cols:' + columns,
        x: r.x,
        y: r.y,
        width: group ? null : r.w,
        height: group ? null : r.h,
      },
    })
  }
  boards[columns] = board
  saveLayout()
  renderDesk()
  if (!AtlasBridge.demo && ops.length)
    queue.push(
      () => live.apply(ops),
      () => live.refresh(),
      recover,
    )
}
function releaseFrame(parent: string, ops: Operation[]) {
  const space_id = activeSpace()
  delete layout.sizes[tileKey(space_id, parent)]
  ops.push({
    op: 'set_layout',
    layout: { space_id, product_id: parent, section: '', width: null, height: null },
  })
}
export function drop(key: string, source: string, board: Board) {
  const ops: Operation[] = []
  if (AtlasBridge.demo) remember()
  if (source !== activeSpace()) {
    if (!source.startsWith('inside:') || !activeSpace().startsWith('tab:')) return
    const incoming = size(source, key)
    detach(source, key, ops)
    if (!topKeys().includes(key)) {
      topKeys().push(key)
      ops.push({ op: 'add_to_desktop', view_id: activeSpace().slice(4), product_ids: [key] })
      if (!cluster(key)) setSize(activeSpace(), key, incoming, ops)
    }
    // Keep the preview anchors until release, then fit the remaining members in the same batch.
    const remaining = new Set(topKeys())
    board = repack(
      board,
      reading(board, columns).filter((id) => remaining.has(id)),
      [key, key],
    )
  }
  persist(board, ops)
}
export function canResize(space: string, key: string) {
  if (!layout.spaces[space]?.includes(key)) return false
  if (space === activeSpace()) return true
  const seen = new Set<string>()
  const reachable = (owner: string): boolean => {
    if (seen.has(owner)) return false
    seen.add(owner)
    return insideSpace(owner) === space || membersOf(owner).some(reachable)
  }
  return topKeys().some(reachable)
}
export function resize(space_id: string, product_id: string, next: Size) {
  if (!canResize(space_id, product_id)) return notify('请在磁贴所属的桌面或集群中调整尺寸')
  if (size(space_id, product_id).join() === next.join()) return
  // Reflow the manual board, never the currently visible sorted projection.
  const before = restore(describe(activeSpace(), columns, null))
  if (AtlasBridge.demo) remember()
  const [width, height] = next
  const ops: Operation[] = [
    { op: 'set_layout', layout: { space_id, product_id, section: '', width, height } },
  ]
  layout.sizes[tileKey(space_id, product_id)] = next
  const parent = space_id.match(/^(?:inside|card):(.+)$/)?.[1]
  if (parent && topKeys().includes(parent)) {
    const locked = layout.sizes[tileKey(activeSpace(), parent)]
    if (locked) {
      const needed = fit(membersOf(parent).map((id) => size(insideSpace(parent), id)))
      if (next[0] > locked[0] || next[1] > locked[1] || needed[0] > locked[0] || needed[1] > locked[1]) {
        releaseFrame(parent, ops)
      }
    } else {
      releaseFrame(parent, ops)
    }
  }
  persist(repack(before, reading(before, columns)), ops)
}

// Retain deliberate holes while allowing formerly occupied cells to close up.
function repack(base: Board, order: string[], replace?: [string, string]) {
  const n = columns,
    old = reading(base, n),
    anchors: Board = {}
  const original = (id: string): Size => [base[id].w, base[id].h]
  let packed = preferences.auto_fill ? flow(old, n, original) : base
  for (const id of old) {
    const r = base[id]
    if (!preferences.auto_fill) anchors[id] = r
    else if (packed[id].x !== r.x || packed[id].y !== r.y) {
      anchors[id] = r
      packed = flow(old, n, original, anchors)
    }
  }
  if (replace) anchors[replace[1]] = base[replace[0]]
  return flow(order, n, (k) => size(activeSpace(), k), anchors)
}
function setSize(sp: string, key: string, value: Size, ops: Operation[]) {
  layout.sizes[tileKey(sp, key)] = value
  ops.push({
    op: 'set_layout',
    layout: { space_id: sp, product_id: key, section: '', width: value[0], height: value[1] },
  })
}
function detach(source: string, key: string, ops: Operation[]) {
  layout.spaces[source] = layout.spaces[source].filter((id) => id !== key)
  if (source.startsWith('tab:')) {
    ops.push({ op: 'remove_from_desktop', view_id: source.slice(4), product_ids: [key] })
  } else {
    const parent = source.slice(7)
    ops.push({ op: 'remove_member', container_id: parent, product_id: key })
    // Only unplace an empty organizer on this tab. Work projects and their notes survive.
    if (
      preferences.hide_empty_groups &&
      !layout.spaces[source].length &&
      itemFor(parent)?.role === 'organizer' &&
      activeSpace().startsWith('tab:')
    ) {
      detach(activeSpace(), parent, ops)
    } else releaseFrame(parent, ops)
  }
  delete layout.sizes[tileKey(source, key)]
  for (const b of Object.values(layout.boards[source] ?? {})) delete b[key]
}
function createGroup(target: string, key: string, ops: Operation[]) {
  const owner = 'group-' + crypto.randomUUID()
  const name = '新集群 ' + (records.filter((r) => r.role === 'organizer').length + 1)
  const row = {
    id: owner,
    name,
    role: 'organizer',
    status: null,
    glyph: 'Layers3',
    project: name,
    domains: [],
    partners: [],
    domain: '集群',
    subject: '',
    file: '',
    note: '',
    next: '',
    cluster: '',
    photo: itemFor(target)?.photo || '',
    date: '',
    version: '',
    size: [1, 1],
  }
  records.push(row)
  if (AtlasBridge.demo) (layout.created ??= []).push(row)
  ops.push({
    op: 'upsert_product',
    product: { id: owner, name, role: 'organizer', member_ids: [target, key] },
  })
  return owner
}

// The detail gallery has its own member order, independent of the tab projection.
export function editMembers(source: string, key: string, target: string, mode: 'move' | 'merge' | 'child' | 'join') {
  if (!source.startsWith('inside:') || key === target) return
  const parent = source.slice(7)
  const order = [...membersOf(parent)]
  const from = order.indexOf(key), to = order.indexOf(target)
  if (from < 0 || to < 0 || queue.recovering) return
  if (mode !== 'move' && (cluster(key) || !canContain(target, key) || membersOf(target).includes(key))) return
  if (AtlasBridge.demo) remember()
  const ops: Operation[] = []
  order.splice(from, 1)
  if (mode === 'move') {
    order.splice(to, 0, key)
  } else {
    const incoming = size(source, key)
    const owner = mode === 'merge' ? createGroup(target, key, ops) : target
    const dest = insideSpace(owner)
    const removed = [key]
    if (mode === 'merge') {
      removed.push(target)
      order[order.indexOf(target)] = owner
      layout.spaces[dest] = [target, key]
      setSize(dest, target, size(source, target), ops)
      ops.push({ op: 'add_member', container_id: parent, product_id: owner })
    } else {
      ;(layout.spaces[dest] ??= []).push(key)
      ops.push({ op: 'add_member', container_id: owner, product_id: key })
    }
    setSize(dest, key, incoming, ops)
    ops.push({ op: 'remove_member', container_id: parent, product_ids: removed })
    for (const id of removed) delete layout.sizes[tileKey(source, id)]
  }
  layout.spaces[source] = order
  ops.push({ op: 'reorder_members', container_id: parent, product_ids: order })
  saveLayout()
  draw()
  if (!AtlasBridge.demo) queue.push(() => live.apply(ops), () => live.refresh(), recover)
}

export function combine(
  source: string,
  key: string,
  target: string,
  merge: boolean,
  base: Board,
  vertical: boolean,
) {
  if (cluster(key)) return
  const sp = activeSpace()
  if (sp.startsWith('all:') && source.startsWith('card:')) {
    const kind = sp.slice(4)
    const to = insideSpace(target)
    if (to === source || membersOf(target).includes(key)) return
    const fromName = source.slice(6 + kind.length)
    const ops: Operation[] = [
      { op: 'hide_category_member', category_kind: kind, name: fromName, product_ids: [key] },
      {
        op: 'pin_category_member',
        category_kind: kind,
        name: target.slice(kind.length + 1),
        product_ids: [key],
      },
    ]
    layout.spaces[source] = layout.spaces[source].filter((k) => k !== key)
    layout.spaces[to].push(key)
    persist(repack(base, reading(base, columns)), ops)
    return target
  }
  if (!sp.startsWith('tab:') || !canContain(target, key) || membersOf(target).includes(key)) return
  if (AtlasBridge.demo) remember()
  const ops: Operation[] = [],
    incoming = size(source, key),
    oldSize = size(sp, target)
  let owner = target
  if (merge) {
    owner = createGroup(target, key, ops)
    detach(sp, target, ops)
    topKeys().push(owner)
    ops.push({ op: 'add_to_desktop', view_id: sp.slice(4), product_ids: [owner] })
    layout.spaces[insideSpace(owner)] = [target, key]
    setSize(insideSpace(owner), target, oldSize, ops)
    setSize(sp, owner, pairSize(oldSize, incoming, vertical), ops)
  } else {
    ;(layout.spaces[insideSpace(owner)] ??= []).push(key)
    ops.push({ op: 'add_member', container_id: owner, product_id: key })
    const frame = growFrame(
      oldSize,
      membersOf(owner).map((id) => (id === key ? incoming : size(insideSpace(owner), id))),
    )
    setSize(sp, owner, frame, ops)
  }
  detach(source, key, ops)
  setSize(insideSpace(owner), key, incoming, ops)
  const remaining = new Set(topKeys())
  const order = reading(base, columns)
    .filter((k) => source !== sp || k !== key)
    .map((k) => (k === target ? owner : k))
    .filter((k) => remaining.has(k))
  persist(repack(base, order, [target, owner]), ops)
  return owner
}
export function sortMembers(source: string, order: string[], base: Board) {
  if (source.startsWith('card:')) {
    layout.spaces[source] = order
    const cells = flow(order, base[source.slice(5)].w, (k) => size(source, k))
    const ops = order.map((product_id) => ({
      op: 'set_layout',
      layout: {
        space_id: source,
        product_id,
        section: 'cols:' + columns,
        x: cells[product_id].x,
        y: cells[product_id].y,
      },
    }))
    persist(repack(base, reading(base, columns)), ops)
    return
  }
  if (!source.startsWith('inside:')) return
  if (AtlasBridge.demo) remember()
  layout.spaces[source] = order
  persist(repack(base, reading(base, columns)), [
    { op: 'reorder_members', container_id: source.slice(7), product_ids: order },
  ])
}
export function placeOnTab(tab: string, key: string, source: string, board: Board) {
  if (AtlasBridge.demo) remember()
  const ops: Operation[] = []
  const sp = 'tab:' + tab
  if (!layout.spaces[sp].includes(key)) {
    ops.push({ op: 'add_to_desktop', view_id: tab, product_ids: [key] })
    layout.spaces[sp].push(key)
    if (!cluster(key)) setSize(sp, key, size(source, key), ops)
  }
  desktopId = tab
  if (!AtlasBridge.demo)
    try {
      localStorage.setItem('bone-deck.active-desktop', tab)
    } catch {}
  persist(restore({ ...describe(activeSpace(), columns, null), saved: board }), ops)
}
