import { Activity, Boxes, HardDrive } from 'lucide-react'
import type { Catalog, Results } from './api'
import { statuses } from './api'
import { dateOf, summaryOf, type Tile } from './tiles'

function Heatmap({ activity }: { activity: Record<string, number> }) {
  const now = Date.now()
  const days = Array.from({ length: 7 * 18 }, (_, i) => {
    const date = new Date(now - (125 - i) * 86400000).toISOString().slice(0, 10)
    return { date, count: activity[date] || 0 }
  })
  const peak = Math.log1p(Math.max(1, ...days.map(day => day.count)))
  return <div className="heatmap" aria-label="近 18 周文件修改分布（UTC）">
    {days.map(({ date, count }) => <i key={date} title={date + ' · ' + count + ' 个文件'}
      style={count ? { background: '#bd9dff', opacity: 0.22 + 0.78 * Math.log1p(count) / peak } : undefined} />)}
  </div>
}

const accents: Record<string, string> = {
  软件: 'var(--violet)', 硬件: 'var(--amber)', 建模: 'var(--mint)', 设计: 'var(--rose)',
}

export function domainColor(name: string, index: number) {
  return accents[name] ?? ['#8ab4f8','#f6a297','#91dfdf','#c8d789','#9395aa'][index % 5]
}

export type Distribution = { counts: Record<string, number>; label: string }
function DistributionChart({ counts, label }: Distribution) {
  const all = Object.entries(counts).sort((a, b) => b[1] - a[1])
  const entries = all.length <= 4 ? all : [...all.slice(0, 3),
    ['其他', all.slice(3).reduce((sum, [, n]) => sum + n, 0)] as [string, number]]
  const total = all.reduce((sum, [, n]) => sum + n, 0)
  let offset = 0
  const slices = entries.map(([name, count], i) => {
    const start = offset
    offset += 100 * count / total
    return { name, count, start, length: offset - start, color: domainColor(name, i) }
  })
  if (!total) return null
  return <section className="domains" aria-label={label}
    title={all.map(([name,n]) => name + ' · ' + n).join('\n')}>
    <svg className="donut" viewBox="0 0 64 64" fill="none" aria-hidden="true">
      {slices.map(({ start, length, color }) =>
        <circle key={start} cx="32" cy="32" r="26" strokeWidth="9" stroke={color}
          pathLength="100" strokeDasharray={Math.max(.3, length - (slices.length > 1 ? 1.4 : 0)) + ' 100'}
          strokeDashoffset={-start} />)}
    </svg>
    <div className="legend">{slices.map(({ name, count, color }, i) =>
      <span key={i}><i className="dot" style={{ background: color }}/><span className="clip">{name}</span><b>{count}</b></span>)}</div>
  </section>
}

function disk(bytes: number) {
  const exp = bytes > 0 ? Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 4) : 0
  return <>{(bytes / 1024 ** exp).toFixed(exp ? 1 : 0)}<small>{['B','KB','MB','GB','TB'][exp]}</small></>
}

export function Overview({ data, results, candidates, includesIndex, distribution }: {
  includesIndex?: boolean
  distribution?: Distribution
  data: Pick<Catalog, 'products'>; results: Pick<Results, 'ids' | 'overview'>; candidates: boolean
}) {
  const { ids, overview } = results
  const { activity_days, domain_counts, disk_bytes, unmeasured } = overview
  const active = ids.filter(id => data.products.get(id)?.status === 'active').length
  return <div className="overview">
    <section>
      <h3><Boxes />{candidates ? '候选目录' : includesIndex ? '入口总数' : '项目总数'}</h3>
      <div className="value">{ids.length}</div>
      {!candidates && <span className="active-count"><i className="dot"/>进行中 {active}</span>}
    </section>
    <DistributionChart counts={distribution?.counts ?? domain_counts} label={distribution?.label ?? '领域分布'}/>
    <section className="activity">
      <h3><Activity />文件活动 <small>近 18 周</small></h3>
      <Heatmap activity={activity_days} />
    </section>
    <section title={unmeasured ? unmeasured + ' 个项目未统计' : '已扫描文件的逻辑大小'}>
      <h3><HardDrive />文件占用{unmeasured > 0 && <small>部分未统计</small>}</h3>
      <div className="value">{unmeasured === ids.length ? '—' : disk(disk_bytes)}</div>
    </section>
  </div>
}

export function Preview({ tile }: { tile: Tile }) {
  const { item, members, parent } = tile
  const memory = item.memory_docs?.[0]
  const background = item.background?.map(f => f.trim()).filter(Boolean).join('；') || '暂无项目背景'
  const next = memory?.next || memory?.blocker
  const info = [parent, item.organization, item.client, ...item.domains, dateOf(item)].filter(Boolean)
  return <div className="preview" data-status={item.status}>
    <section>
      <h2 className="clip">{item.name}</h2>
      <p className="clip">{item.status && <span className="state">{statuses[item.status]}</span>}
        {members && members.length + ' 项 '}{info.join(' · ')}</p>
    </section>
    <section>
      <h3>最近工作{memory?.stage && <span className="clip">{memory.stage}</span>}</h3>
      <p className="clamp">{summaryOf(item) || members?.map(x => x.item.name).join('、') || '暂无工作摘要'}</p>
      {next && <p className="clip" title={next}>{memory?.next ? '下一步' : '当前阻碍'} · {next}</p>}
    </section>
    <section>
      <h3>项目背景</h3>
      <p className="clamp" title={background}>{background}</p>
    </section>
  </div>
}
