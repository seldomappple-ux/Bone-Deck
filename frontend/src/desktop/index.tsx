import { installGalleryDrag } from './components/gallery'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { Desktop } from './components/Desktop'
import { capture } from './components/motion'
import { describe, queue, resize as applySize } from './adapters/model'
import { restore, type SpaceDescriptor } from './engine/layout'
import { install, active } from './components/drag'
export { active, cancel, suppress } from './components/drag'
export { loadPreferences, editor, keepSortedGroups } from './store/preferences'
export { size, canResize, hydrate, connect, queue, undoLive as undo } from './adapters/model'
if (typeof window !== 'undefined') {
  window.addEventListener('beforeunload', (e) => {
    if (queue.state === 'saving') {
      e.preventDefault()
      e.returnValue = ''
    }
  })
}
let root: ReturnType<typeof createRoot>
export function render(
  sp: SpaceDescriptor['id'],
  n: number,
  projection: string[] | null,
  status: string,
  controls: string,
  sortedGroups?: Map<string, string[]>,
) {
  if (active()) return
  const s = describe(sp, n, projection),
    board = restore(s)
  s.sortedGroups = sortedGroups
  if (!root) {
    root = createRoot(desk)
    install()
    installGalleryDrag()
  }
  desk.style.setProperty('--n', String(n))
  flushSync(() => root.render(<Desktop s={s} board={board} status={status} controls={controls} />))
}
export function preview(item?: Item) {
  if (item) inspector.style.setProperty('--tone', colors[item.status ?? -1] || '#9694af')
}

export function resize(...args: Parameters<typeof applySize>) {
  const animate = capture(desk.querySelector('.lab-grid'))
  applySize(...args)
  animate()
}

