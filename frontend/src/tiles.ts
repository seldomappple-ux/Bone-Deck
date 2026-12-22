import type { Catalog, GroupBy, Item, Results } from './api'

export interface Tile {
  key: string
  item: Item
  parent?: string
  members?: Tile[]
}

export function tilesFor(data: Catalog, result: Results, group: GroupBy) {
  const tiles: Tile[] = []
  const product = (id: string): Tile => {
    const item = data.products.get(id)!
    return { key: 'product:' + id, item, parent: data.clusters.get(item.cluster_id ?? '')?.name }
  }
  // Order the mix by first appearance in the sorted results, including ungrouped items.
  const rank = new Map(result.ids.map((id, index) => [id, index]))
  const represented = new Set<string>()
  for (const { key, ids } of result.groups) {
    if (!key || group === 'none') {
      tiles.push(...ids.map(product))
      continue
    }
    const item = group === 'cluster' ? data.clusters.get(key) : undefined
    if (item) represented.add(key)
    tiles.push({
      key: group + ':' + key,
      item: item ?? { id: key, name: key, domains: [] },
      members: ids.map(product),
    })
  }
  // A cluster note may match even when no product does.
  if (group === 'cluster') {
    for (const id of result.cluster_ids) {
      if (!represented.has(id)) {
        tiles.push({ key: 'cluster:' + id, item: data.clusters.get(id)!, members: [] })
      }
    }
  }
  const order = (tile: Tile) => rank.get(tile.members ? tile.members[0]?.item.id : tile.item.id) ?? Infinity
  return tiles.sort((a, b) => order(a) - order(b))
}

export function summaryOf(item: Item) {
  return item.summary || item.note || item.memory_docs?.[0]?.summary || item.ai_summary
}

export function dateOf(item: Item) {
  return (item.latest_activity?.date || item.worked_at)?.slice(0, 10)
}
