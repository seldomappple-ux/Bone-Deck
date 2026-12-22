import type { Board, Size, SpaceDescriptor } from '../engine/layout'
declare global {
  type Item = {
    id: string
    name: string
    role?: string
    isCluster?: boolean
    readOnly?: boolean
    photo?: string
    version?: string
    glyph: string
    status: number | null
  }
  const desk: HTMLElement, inspector: HTMLElement, colors: string[], columns: number, page: string
  let desktopId: string
  const desktops: { id: string; name: string }[]
  const records: Item[]
  function canContain(parent: string, child: string): boolean
  const layout: {
    spaces: Record<string, string[]>
    boards: Record<string, Record<number, Board>>
    sizes: Record<string, Size>
    widths: Record<string, number>
    created?: Item[]
  }
  const AtlasBridge: {
    demo: boolean
    candidateCount?: number
    saveDesktop: (value: {
      auto_fill: boolean
      gesture: 'B' | 'C'
      hide_empty_groups?: boolean
    }) => Promise<unknown>
  }
  function itemFor(k: string): Item | undefined
  function icon(k: string): string
  function insideSpace(k: string): string
  function tileKey(sp: string, k: string): string
  function activeSpace(): SpaceDescriptor['id']
  function columnCount(): number
  function topKeys(): string[]
  function membersOf(k: string): string[]
  function draw(): void
  function renderDesk(): void
  function isFiltered(): boolean
  function byCategory(): boolean
  function remember(): void
  function saveLayout(): void
  function notify(msg: string): void
  function undo(): void
  function labAction(a: string): void
  function openCluster(key: string, sp: string): void
  function renderPreview(item?: Item): void
}

