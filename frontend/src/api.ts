export const statuses = {
  active: '进行中', incubating: '孵化中', maintaining: '维护中',
  completed: '已完成', archived: '已归档',
}
export type Status = keyof typeof statuses
export type GroupBy = 'cluster' | 'domain' | 'partner' | 'none'
export type Filters = {
  q: string
  domain: string
  status: Status | 'unfinished' | ''
  group: GroupBy
  sort: 'updated' | 'worked' | 'name' | 'manual'
  descending: boolean
  candidates: boolean
}
export const defaults: Filters = {
  q: '', status: '', domain: '', group: 'cluster', sort: 'updated', descending: true, candidates: false,
}

export interface Item {
  id: string
  name: string
  status?: Status | null
  cover?: string | null
  cover_version?: string | null
  version?: string | null
  domains: string[]
  cluster_id?: string | null
  organization?: string | null
  client?: string | null
  summary?: string | null
  note?: string | null
  ai_summary?: string | null
  worked_at?: string | null
  latest_activity?: { date: string } | null
  background?: string[]
  recent_files?: { rel_path: string }[]
  memory_docs?: { summary?: string; stage?: string; next?: string; blocker?: string }[]
  hidden?: boolean
  unassigned?: boolean
}
interface SnapshotVersion {
  revision: string
  generated_at: string | null
}
export interface Layout {
  view_id: string
  section: string
  entity_type: 'cluster' | 'product'
  entity_id: string
  width: number
  height: number
}
interface Snapshot extends SnapshotVersion {
  products: Item[]
  clusters: Item[]
  layouts: Layout[]
  views: { id: string }[]
}
export interface Catalog extends SnapshotVersion {
  token: string
  demo: boolean
  products: Map<string, Item>
  clusters: Map<string, Item>
  layouts: Layout[]
  views: Set<string>
}
export interface Results extends SnapshotVersion {
  ids: string[]
  cluster_ids: string[]
  groups: { key: string; ids: string[] }[]
  overview: {
    activity_days: Record<string, number>
    domain_counts: Record<string, number>
    disk_bytes: number
    unmeasured: number
  }
}

async function request<T>(path: string, signal: AbortSignal, options?: RequestInit): Promise<T> {
  const response = await fetch('/api/' + path, { ...options, signal })
  if (!response.ok) throw new Error('请求失败（' + response.status + '）')
  const body = await response.json()
  if (path === 'meta') body.demo = response.headers.has('X-Deck-Demo')
  return body
}

export async function loadCatalog(signal: AbortSignal): Promise<Catalog> {
  const [meta, snapshot] = await Promise.all([
    request<{ write_token: string; demo?: boolean }>('meta', signal),
    request<Snapshot>('snapshot', signal),
  ])
  return {
    revision: snapshot.revision, generated_at: snapshot.generated_at,
    token: meta.write_token, demo: meta.demo === true,
    // The scanner applies the Product schema default to every unregistered directory.
    products: new Map(snapshot.products.map(item =>
      [item.id, item.unassigned ? { ...item, status: null } : item])),
    clusters: new Map(snapshot.clusters.map(item => [item.id, item])),
    layouts: snapshot.layouts,
    views: new Set(snapshot.views.map(v => v.id)),
  }
}

export async function saveLayout(catalog: Catalog, layout: Layout, group: GroupBy) {
  const ops: object[] = []
  if (!catalog.views.has(layout.view_id)) {
    const names = { cluster: '主桌面', none: '平铺', domain: '按领域', partner: '按合作方' }
    ops.push({ op: 'upsert_view', view: {
      id: layout.view_id, name: names[group], query: { group_by: group, sort: 'updated' },
    } })
  }
  // Only send the dimensions. Leave order, pins and manual positions untouched.
  ops.push({ op: 'set_layout', layout })
  const response = await fetch('/api/apply', {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Atlas-Token': catalog.token },
    body: JSON.stringify({ expected_revision: catalog.revision, ops }),
  })
  if (response.status === 409) throw new Error('布局已更新，请核对后再保存。')
  if (!response.ok) throw new Error('未能保存布局，请重试。')
}

export function browse(catalog: Catalog, filters: Filters, signal: AbortSignal) {
  const { q, domain, status, group, sort, candidates } = filters
  return request<Results>('query', signal, {
    method: 'POST',
    headers: { 'X-Atlas-Token': catalog.token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ query: {
      q: q.trim(), domain: domain || null, candidates,
      status: status && status !== 'unfinished' ? status : null,
      unfinished: status === 'unfinished', group_by: group,
      sort, descending: filters.descending,
    } }),
  })
}

// Keep media requests inside Atlas, even for hand-edited catalog entries.
export function coverUrl(item: Item) {
  const match = /^(covers|thumbs)\/([^/\\]+\.webp)$/i.exec(item.cover ?? '')
  if (!match) return
  return '/media/' + match[1] + '/' + encodeURIComponent(match[2])
    + (item.cover_version ? '?v=' + encodeURIComponent(item.cover_version) : '')
}

