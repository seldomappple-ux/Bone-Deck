/// <reference types="vite/client" />
import { createRoot } from 'react-dom/client'
import { FilterShelf, type ShelfFilters, type Field } from './FilterShelf'
import { Overview, Preview, type Distribution } from './Overview'
import { defaults, type Catalog, type Results, type Item } from './api'
import type { Tile } from './tiles'
import css from './style.css?inline'

interface Frame {
  filters: ShelfFilters
  order: Field[]
  side: 'left' | 'right'
  projects: string[]
  projectLabels?: Record<string,string>
  domains: string[]
  items: Item[]
  includesIndex?: boolean
  distribution?: Distribution
  overview?: Results['overview']
  preview?: Tile
  change: (patch: Partial<ShelfFilters>) => void
}

function Dashboard({ filters, domains, items, includesIndex, distribution, overview: measured, preview, change, order, side, projects, projectLabels }: Frame) {
  const labels = Object.fromEntries([['', '全部领域'], ...domains.map(d => [d, d])])
  const products = new Map(items.map(item => [item.id, item]))
  const domain_counts: Record<string, number> = {}
  for (const item of items) {
    for (const d of item.domains) domain_counts[d] = (domain_counts[d] || 0) + 1
  }
  const overview = measured ?? { domain_counts, activity_days: {}, disk_bytes: 0, unmeasured: items.length }
  const data: Pick<Catalog, 'products'> = { products }
  return <div className="dashboard" data-side={side}>
    <div className="context">{preview ? <Preview tile={preview}/> :
      <Overview data={data} results={{ ids: [...products.keys()], overview }} candidates={false}
        includesIndex={includesIndex} distribution={distribution}/>}</div>
    <FilterShelf workbench order={order} projects={projects} projectLabels={projectLabels} filters={filters} domains={labels} change={change}/>
  </div>
}

export function mount(host: HTMLElement) {
  // Isolate the original header typography and controls from the detail sheet's CSS.
  const shadow = host.attachShadow({ mode: 'open' })
  const style = document.createElement('style')
  style.textContent = css.replaceAll(':root', ':host') + `
    :host{background:transparent}
    @media(max-width:875px){.field svg.lucide{display:none}.field{padding-inline:6px}}
    @media(max-width:489px){.context{height:72px}.dashboard{padding-bottom:10px}}
  `
  const rootNode = document.createElement('div')
  shadow.append(style, rootNode)
  const root = createRoot(rootNode)
  return (frame: Frame) => root.render(<Dashboard {...frame}/>)
}
export { defaults }
export { statuses, coverUrl } from './api'
export { tilesFor } from './tiles'
export { dimensions } from './FilterShelf'
