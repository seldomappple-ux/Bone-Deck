import { useLayoutEffect, useRef, type CSSProperties } from 'react'
import { cell, flow, reading, type Board, type Rect, type SpaceDescriptor } from '../engine/layout'
import { cluster, size, describe } from '../adapters/model'
import { createPortal } from 'react-dom'
import { restore } from '../engine/layout'
import { tabPreviews } from './variants'
import { scrollCache } from '../store/state'

const position = ({ x, y, w, h }: Rect) => ({
  gridColumn: `${x + 1}/span ${w}`,
  gridRow: `${y + 1}/span ${h}`,
})
function Tile({ id, r, sp, member = false }: { id: string; r: Rect; sp: string; member?: boolean }) {
  const x = itemFor(id)
  if (!x) return null
  return (
    <button
      className={'tile' + (x.readOnly ? ' guide-card' : '')}
      data-action={'tile:' + id}
      title={x.name}
      data-key={member ? undefined : id}
      data-member={member ? id : undefined}
      data-space={sp}
      style={
        {
          ...position(r),
          '--w': r.w,
          '--h': r.h,
          '--state': colors[x.status ?? -1] || 'var(--low,#6b7085)',
        } as CSSProperties
      }
    >
      {x.photo ? (
        <img alt="" src={x.photo} draggable={false} />
      ) : (
        <span className="placeholder" dangerouslySetInnerHTML={{ __html: icon(x.glyph) }} />
      )}
      <b>{x.name}</b>
      {x.version && <em>{x.version}</em>}
    </button>
  )
}
function MiniTile({ id, sp }: { id: string; sp: string }) {
  const x = itemFor(id)
  if (!x) return null
  return (
    <button
      className={'tile mini-tile' + (x.readOnly ? ' guide-card' : '')}
      data-action={'tile:' + id}
      title={x.name}
      data-member={id}
      data-space={sp}
      style={
        {
          '--state': colors[x.status ?? -1] || 'var(--low,#6b7085)',
        } as CSSProperties
      }
    >
      {x.photo ? (
        <img alt="" src={x.photo} draggable={false} />
      ) : (
        <span className="placeholder" dangerouslySetInnerHTML={{ __html: icon(x.glyph) }} />
      )}
    </button>
  )
}
function Group({ id, r, s }: { id: string; r: Rect; s: SpaceDescriptor }) {
  const ref = useRef<HTMLDivElement>(null)
  const ids = s.sortedGroups?.get(id) ?? membersOf(id),
    sp = insideSpace(id),
    name = itemFor(id)!.name
  const inner = flow(ids, r.w, (k) => size(sp, k))
  const overflows = ids.some((k) => inner[k].y + inner[k].h > r.h)
  const fullIds: string[] = []
  const overflowIds: string[] = []
  if (overflows) {
    const lastX = r.w - 1,
      lastY = r.h - 1
    for (const k of ids) {
      const b = inner[k]
      const fits = b.y + b.h <= r.h
      const touchesCorner = b.x <= lastX && b.x + b.w > lastX && b.y <= lastY && b.y + b.h > lastY
      if (fits && !touchesCorner) fullIds.push(k)
      else overflowIds.push(k)
    }
  } else {
    fullIds.push(...ids)
  }
  const hasMoreBadge = overflowIds.length > 4
  const miniIds = hasMoreBadge ? overflowIds.slice(0, 3) : overflowIds.slice(0, 4)
  const moreCount = hasMoreBadge ? overflowIds.length - 3 : 0
  useLayoutEffect(() => {
    const el = ref.current!,
      cache = s.sortedGroups ? null : scrollCache(s.id, id, s.columns)
    let restored = false
    const measure = () => {
      if (!el.clientWidth || !el.clientHeight) return
      const gap = parseFloat(getComputedStyle(el).rowGap)
      const side = cell(el.clientWidth, el.clientHeight, r.w, r.h, gap)
      el.style.setProperty('--cell', side + 'px')
      el.toggleAttribute('data-small', side < 70)
      if (!restored) {
        el.scrollTop = overflows ? 0 : (cache?.read() ?? 0)
        restored = true
      }
    }
    measure()
    measure()

    const observer = new ResizeObserver(measure)
    observer.observe(el)
    const save = () => {
      if (!overflows) cache?.write(el.scrollTop)
    }
    el.addEventListener('scroll', save)
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', save)
    }
  }, [s.id, s.columns, id, r.w, r.h, ids.length, !!s.sortedGroups, ids[0], overflows])
  return (
    <section
      className="cluster"
      data-key={id}
      data-space={s.id}
      aria-label={name}
      style={position(r)}
      onClick={(e) => {
        if (!(e.target as Element).closest('button,.folder-quadrant')) openCluster(id, s.id)
      }}
    >
      <button className="group-label" data-group={id} data-space={s.id} aria-label={'打开集群 · ' + name}>
        <span dangerouslySetInnerHTML={{ __html: icon('Layers3') }} />
        <b>{name}</b>
        <small>{ids.length}</small>
      </button>
      <div
        className="inside"
        ref={ref}
        data-space={sp}
        data-overflow={overflows ? 'true' : undefined}
        style={{ '--ic': r.w, '--ir': r.h } as CSSProperties}
      >
        {fullIds.map((k) => (
          <Tile key={k} id={k} sp={sp} r={inner[k]} member />
        ))}
        {overflows && (
          <div
            className="folder-quadrant"
            style={{ gridColumn: `${r.w} / span 1`, gridRow: `${r.h} / span 1` }}
            onClick={(e) => e.stopPropagation()}
          >
            {miniIds.map((k) => (
              <MiniTile key={k} id={k} sp={sp} />
            ))}
            {hasMoreBadge && (
              <button
                type="button"
                className="folder-more"
                aria-label={`查看「${name}」其余 ${moreCount} 项`}
                title={`打开「${name}」集群详情`}
                onClick={(e) => {
                  e.stopPropagation()
                  openCluster(id, s.id)
                }}
              >
                +{moreCount}
              </button>
            )}
          </div>
        )}
      </div>
    </section>
  )
}

function Tiles({ s, board }: { s: SpaceDescriptor; board: Board }) {
  return reading(board, s.columns).map((id) =>
    cluster(id) && (!s.projection || s.sortedGroups?.has(id)) ? (
      <Group key={id} id={id} s={s} r={board[id]} />
    ) : (
      <Tile key={id} id={id} sp={s.id} r={board[id]} />
    ),
  )
}
export function Desktop({
  s,
  board,
  status,
  controls,
}: {
  s: SpaceDescriptor
  board: Board
  status: string
  controls: string
}) {
  desk.dataset.renders = String(Number(desk.dataset.renders || 0) + 1)
  const tabs = s.id.startsWith('tab:') && !s.projection ? desktops.filter((t) => t.id !== desktopId) : []
  for (const id of tabPreviews.keys()) if (!tabs.some((t) => t.id === id)) tabPreviews.delete(id)
  return (
    <>
      {(status || controls) && (
        <div className="lab-line">
          <div
            className={'desk-status' + (byCategory() ? ' categories' : '')}
            dangerouslySetInnerHTML={{ __html: status }}
          />
          {controls && <span dangerouslySetInnerHTML={{ __html: controls }} />}
        </div>
      )}
      <div className={'lab-grid ' + (s.projection ? 'compact' : 'free')} data-space={s.id}>
        <Tiles s={s} board={board} />
      </div>
      <div className="tab-preview" />
      {tabs.map(({ id }) => {
        const dest = describe(`tab:${id}`, s.columns, null)
        const host = tabPreviews.get(id) ?? document.createElement('div')
        tabPreviews.set(id, host)
        host.className = 'lab-grid free'
        host.dataset.space = dest.id
        return createPortal(<Tiles s={dest} board={restore(dest)} />, host, id)
      })}
      {!s.keys.length && (
        !AtlasBridge.demo && !records.length && !s.projection ? (
          <section className="atlas-empty">
            <div className="atlas-empty-icon" dangerouslySetInnerHTML={{ __html: icon('Sparkles') }} />
            <h2>从第一个项目开始</h2>
            <p>授权 AI 扫描并帮你批量归类，或手动查看候选目录一键收录。</p>
            <div className="atlas-empty-actions">
              <button type="button" className="atlas-primary" data-live="aiOnboard">
                <span dangerouslySetInnerHTML={{ __html: icon('Sparkles') }} /> 让 AI 引导扫描并整理
              </button>
              <button type="button" className="atlas-ghost" data-live="openScan">
                <span dangerouslySetInnerHTML={{ __html: icon('ScanLine') }} /> 查看候选目录（{AtlasBridge.candidateCount ?? 0}）
              </button>
            </div>
          </section>
        ) : (
          <p className="no-results">
            {s.projection ? '没有匹配的项目' : '此桌面暂无项目'}{' '}
            {s.projection && <button className="reset-filters" data-op="resetFilters">清除筛选</button>}
          </p>
        )
      )}
    </>
  )
}
