export type Size = [number, number]
export type Rect = { x: number; y: number; w: number; h: number }
export type Board = Record<string, Rect>
type Category = 'domain' | 'partner'
export interface SpaceDescriptor {
  id: `${'tab' | 'inside' | Category | 'card:domain' | 'card:partner'}:${string}` | `all:${Category}`
  columns: number
  keys: string[]
  projection: boolean
  sortedGroups?: Map<string, string[]>
  size: (key: string) => Size
  saved: Board
}
export function cell(w: number, h: number, cols: number, rows: number, gap: number) {
  return Math.max(24, Math.floor(Math.min((w - (cols - 1) * gap) / cols, (h - (rows - 1) * gap) / rows)))
}
export function gesture(touch: boolean, distance: number, elapsed: number) {
  if (touch) return distance > 10 ? 'cancel' : elapsed >= 300 ? 'lift' : 'wait'
  return distance >= 6 ? 'lift' : 'wait'
}
export function reading(board: Board, n: number) {
  return Object.keys(board).sort((a, b) => index(board[a], n) - index(board[b], n))
}
const index = (r: Rect, n: number) => r.y * n + r.x
// The cursor never backfills a hole above the preceding tile's origin.
export function flow(keys: string[], n: number, size: (key: string) => Size, anchors: Board = {}): Board {
  const board: Board = Object.create(null),
    occupied = new Set<number>()
  let cursor = 0
  for (const key of keys) {
    const [width, h] = size(key),
      w = Math.min(n, width)
    if (anchors[key]) cursor = Math.max(cursor, index(anchors[key], n))
    search: for (; ; cursor++) {
      if ((cursor % n) + w > n) continue
      for (let i = 0; i < h; i++)
        for (let j = 0; j < w; j++) if (occupied.has(cursor + i * n + j)) continue search
      break
    }
    board[key] = { x: cursor % n, y: Math.floor(cursor / n), w, h }
    for (let i = 0; i < h; i++) for (let j = 0; j < w; j++) occupied.add(cursor + i * n + j)
    cursor++
  }
  return board
}
export function restore(s: SpaceDescriptor) {
  const keys = [...new Set(s.keys)]
  const { saved, columns: n } = s
  if (!s.projection)
    keys.sort(
      (a, b) => (saved[a] ? index(saved[a], n) : Infinity) - (saved[b] ? index(saved[b], n) : Infinity),
    )
  return flow(keys, n, s.size, s.projection ? {} : saved)
}
export function reorder(
  board: Board,
  n: number,
  key: string,
  x: number,
  y: number,
  size: (k: string) => Size,
) {
  const order = reading(board, n)
  const hit = order.find((k) => {
    const r = board[k]
    return x >= r.x && x < r.x + r.w && y >= r.y && y < r.y + r.h
  })
  if (hit === key) return board
  const from = order.indexOf(key)
  const rest = order.filter((k) => k !== key)
  const target = { x: Math.min(x, n - Math.min(n, size(key)[0])), y, w: 1, h: 1 }
  const at = hit ? order.indexOf(hit) : rest.filter((k) => index(board[k], n) < index(target, n)).length
  // Preserve the prefix and intentional gaps beyond the moving interval.
  const anchors: Board = {}
  rest.splice(at, 0, key)
  rest.forEach((k, i) => {
    if (i < Math.min(from < 0 ? at : from, at) || i > Math.max(from, at)) anchors[k] = board[k]
  })
  if (!hit) anchors[key] = target
  return flow(rest, n, size, anchors)
}
export function pairSize(a: Size, b: Size, vertical: boolean): Size {
  if (vertical) return [Math.max(a[0], b[0]), Math.min(4, a[1] + b[1])]
  if (a[0] + b[0] > 4) return [4, Math.min(4, a[1] + b[1])]
  return [a[0] + b[0], Math.max(a[1], b[1])]
}

export function growFrame(frame: Size, sizes: Size[]): Size {
  const keys = sizes.map((_, i) => String(i))
  const minWidth = Math.max(frame[0], ...sizes.map((s) => s[0]))
  let best: Size = [4, 4]
  for (let w = minWidth; w <= 4; w++) {
    const cells = flow(keys, w, (k) => sizes[+k])
    const h = Math.max(frame[1], ...Object.values(cells).map((r) => r.y + r.h))
    if (
      h <= 4 &&
      (w * h < best[0] * best[1] ||
        (w * h === best[0] * best[1] && Math.abs(w - h) < Math.abs(best[0] - best[1])))
    )
      best = [w, h]
  }
  return best
}
export function fit(sizes: Size[]): Size {
  if (sizes.length === 1) return [...sizes[0]]
  const area = sizes.reduce((sum, [w, h]) => sum + w * h, 0)
  const w = Math.min(4, Math.max(1, Math.ceil(Math.sqrt(area)), ...sizes.map((s) => s[0])))
  const packed = flow(
    sizes.map((_, i) => String(i)),
    w,
    (k) => sizes[+k],
  )
  return [w, Math.min(4, Math.max(1, ...Object.values(packed).map((r) => r.y + r.h)))]
}
