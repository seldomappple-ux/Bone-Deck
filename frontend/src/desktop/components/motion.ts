const rect = (n: HTMLElement) => n.getBoundingClientRect()
const easing = 'cubic-bezier(.22,1,.36,1)'
type Landing = {
  key: string
  held: DOMRect
  el: HTMLElement
  owner?: string
  target?: string
  tab?: string
  commit: boolean
}

function flip(n: HTMLElement, x: number, y: number, w: number, h: number, b: DOMRect) {
  if (
    !b.width ||
    !b.height ||
    Math.abs(x) + Math.abs(y) + Math.abs(w - b.width) + Math.abs(h - b.height) < 0.5
  )
    return
  n.animate(
    [
      {
        transformOrigin: '0 0',
        transform: `translate3d(${x}px,${y}px,0) scale(${w / b.width},${h / b.height})`,
      },
      { transformOrigin: '0 0', transform: 'none' },
    ],
    { id: 'desktop-landing', duration: 330, easing },
  )
}

// Capture before the optimistic render. Children compensate for the outer frame's FLIP.
export function capture(grid: HTMLElement | null) {
  if (!grid || matchMedia('(prefers-reduced-motion:reduce)').matches) return (_?: Landing) => {}
  const frames = () => Array.from(grid.querySelectorAll<HTMLElement>('[data-key]'))
  const children = () => Array.from(grid.querySelectorAll<HTMLElement>('[data-member]'))
  const before = new Map(frames().map((n) => [n.dataset.key!, rect(n)]))
  const members = new Map(children().map((n) => [n, rect(n)]))
  return (move?: Landing) => {
    if (move?.owner && move.target) before.set(move.owner, before.get(move.target)!)
    const after = new Map(frames().map((n) => [n, rect(n)]))
    const cells = new Map(children().map((n) => [n, rect(n)]))
    if (!move?.tab)
      for (const [n, b] of cells) {
        const group = n.closest<HTMLElement>('[data-key]')!,
          id = group.dataset.key!
        const start = before.get(id),
          end = after.get(group)
        if (!start || !end || !start.width || !start.height) continue
        let a = members.get(n)
        if (move) {
          if (n === move.el || (id === move.owner && n.dataset.member === move.key)) a = move.held
          else if (id === move.owner && move.target === n.dataset.member) a = before.get(move.target!)
        }
        if (!a) continue
        const sx = end.width / start.width,
          sy = end.height / start.height
        flip(
          n,
          (a.x - start.x) * sx + end.x - b.x,
          (a.y - start.y) * sy + end.y - b.y,
          a.width * sx,
          a.height * sy,
          b,
        )
      }
    for (const [node, b] of after) {
      const id = node.dataset.key!
      if (move?.tab && id !== move.key) continue
      const a = move && (node === move.el || (id === move.key && move.commit)) ? move.held : before.get(id)
      if (a) flip(node, a.x - b.x, a.y - b.y, a.width, a.height, b)
    }
  }
}
