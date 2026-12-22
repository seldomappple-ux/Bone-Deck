import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import {
  ArrowDownWideNarrow, ArrowUpWideNarrow, ChevronLeft, ChevronRight,
  CircleGauge, Folder, Layers3, LayoutGrid, ListFilter, type LucideIcon,
} from 'lucide-react'
import { statuses, type Filters } from './api'
import { domainColor } from './Overview'

export type Field = 'domain' | 'group' | 'sort' | 'status' | 'project'
export type ShelfFilters = Filters & { project?: string }
type Choice = { value: string; label: string; patch: Partial<ShelfFilters>; color?: string }
type Dimension = {
  id: Field
  label: string
  icon: LucideIcon
  current: string
  choices: Choice[]
}

const groups = { cluster: '按集群', domain: '按领域', partner: '按合作方', none: '平铺' }
const hoverDelay = 65
const returnDelay = 700

export function dimensions(filters: ShelfFilters, domains: Record<string, string>, projects: string[] = [], projectLabels?: Record<string,string>, workbench = false): Dimension[] {
  const { sort, descending } = filters
  const effectiveSort = sort === 'worked' ? 'manual' : sort
  const sorting: Dimension = {
    id: 'sort', label: '排序', icon: ListFilter,
    current: effectiveSort,
    choices: [
      { value: 'manual', label: '默认排列', patch: { sort: 'manual', descending: true } },
      { value: 'updated', label: effectiveSort === 'updated' && !descending ? '最早更新' : '最近更新',
        patch: { sort: 'updated', descending: true } },
      { value: 'name', label: effectiveSort === 'name' && descending ? '名称倒序' : '名称顺序',
        patch: { sort: 'name', descending: false } },
    ],
  }
  if (filters.candidates) return [sorting]
  const states = { '': '全部', unfinished: '未完成', ...statuses }
  const statusField: Dimension = {
    id: 'status', label: '状态', icon: CircleGauge, current: filters.status,
    choices: (Object.keys(states) as Filters['status'][]).map(status =>
      ({ value: status, label: states[status], patch: { status } })),
  }
  return [
    {
      id: 'domain', label: '领域', icon: LayoutGrid, current: filters.domain,
      choices: Object.entries(domains).map(([domain, label], i) => ({
        value: domain, label, patch: { domain }, color: domain ? domainColor(domain, Math.max(i - 1, 0)) : undefined,
      })),
    },
    {
      id: 'group', label: '聚合', icon: Layers3, current: filters.group,
      choices: (Object.keys(groups) as Filters['group'][]).filter(group => workbench || group !== 'partner').map(group =>
        ({ value: group, label: workbench && group === 'cluster' ? 'Tab' : groups[group], patch: { group } })),
    },
    {
      id: 'project', label: '项目', icon: Folder, current: filters.project ?? '',
      choices: ['', ...projects].map(project =>
        ({ value: project, label: projectLabels?.[project] || project || '全部项目', patch: { project } })),
    },
    statusField, sorting,
  ]
}

function moveFocus(event: KeyboardEvent<HTMLElement>) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  const buttons = Array.from(event.currentTarget.querySelectorAll('button'))
  const index = buttons.indexOf(event.target as HTMLButtonElement)
  if (index < 0) return
  event.preventDefault()
  const step = event.key === 'ArrowRight' ? 1 : -1
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1 :
    (index + step + buttons.length) % buttons.length
  buttons[next].focus()
}

type Props = {
  filters: ShelfFilters
  workbench?: boolean
  order?: Field[]
  projects?: string[]
  projectLabels?: Record<string,string>
  domains: Record<string, string>
  change: (patch: Partial<ShelfFilters>) => void
}

// Keep the moving highlight inside the scrolling surface, even with long domain names.
function Options({ field, change }: { field: Dimension; change: Props['change'] }) {
  const track = useRef<HTMLDivElement>(null)
  // Each dimension mounts at its saved position. Only a new choice should slide.
  const [sliding, setSliding] = useState(false)
  const [overflow, setOverflow] = useState(false)
  const [ends, setEnds] = useState({ left: true, right: true })

  useLayoutEffect(() => {
    const el = track.current!
    const selected = el.querySelector<HTMLButtonElement>('[aria-pressed=true]')
    const measure = () => {
      setOverflow(el.scrollWidth > el.clientWidth + 1)
      if (!selected) return
      const { offsetLeft, offsetWidth } = selected
      el.style.setProperty('--x', offsetLeft + 'px')
      el.style.setProperty('--w', offsetWidth + 'px')
      if (offsetLeft < el.scrollLeft || offsetLeft + offsetWidth > el.scrollLeft + el.clientWidth) {
        el.scrollLeft = offsetLeft - (el.clientWidth - offsetWidth) / 2
      }
    }
    const updateEnds = () => setEnds({
      left: el.scrollLeft <= 1,
      right: el.scrollLeft + el.clientWidth >= el.scrollWidth - 1,
    })
    function update() { measure(); updateEnds() }
    const observer = new ResizeObserver(update)
    observer.observe(el)
    for (const button of el.querySelectorAll('button')) observer.observe(button)
    el.addEventListener('scroll', updateEnds)
    update()
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', updateEnds)
    }
  }, [field.current, field.choices.length])

  function page(direction: number) {
    const el = track.current!
    el.scrollBy({ left: direction * el.clientWidth * .78,
      behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
  }
  return <div className="option-capsule" data-overflow={overflow}>
    {overflow && <button className="page-options" aria-label="上一组选项" disabled={ends.left} onClick={() => page(-1)}><ChevronLeft/></button>}
    <div className="option-track" role="group" aria-label={field.label + '选项'} ref={track}
      data-sliding={sliding} onKeyDown={moveFocus}
      onTransitionEnd={event => {
        if (event.target === event.currentTarget && event.propertyName === 'transform') setSliding(false)
      }}>
      {field.choices.map(choice =>
        <button key={choice.value} aria-pressed={field.current === choice.value}
          title={choice.label} onClick={() => {
            if (choice.value === field.current) return
            setSliding(true)
            change(choice.patch)
          }}>
          {choice.color && <i className="dot" style={{background:choice.color}}/>}
          <span className="clip">{choice.label}</span>
        </button>)}
    </div>
    {overflow && <button className="page-options" aria-label="下一组选项" disabled={ends.right} onClick={() => page(1)}><ChevronRight/></button>}
  </div>
}

export function FilterShelf({ workbench, filters, domains, change, projects, projectLabels, order = ['domain', 'group', 'sort'] }: Props) {
  const available = dimensions(filters, domains, projects, projectLabels, workbench)
  const fields = order.flatMap(id => available.filter(field => field.id === id))
  const [preferred, setFixed] = useState<Field>('sort')
  const [preview, setPreview] = useState<Field | null>(null)
  const fixed = fields.find(field => field.id === preferred) ?? fields.find(field => field.id === 'sort') ?? fields[0]
  const active = fields.find(field => field.id === preview) ?? fixed
  const controls = useRef<HTMLDivElement>(null)
  const timer = useRef<number | undefined>(undefined)
  const panelId = useId()
  const cancel = () => window.clearTimeout(timer.current)
  useEffect(() => cancel, [])

  function show(id: Field, delay = 0) {
    cancel()
    if (delay) timer.current = window.setTimeout(() => setPreview(id), delay)
    else setPreview(id)
  }

  function leave() {
    cancel()
    timer.current = window.setTimeout(() => {
      if (!controls.current?.querySelector(':focus-visible')) setPreview(null)
    }, returnDelay)
  }

  function focusActive() {
    controls.current?.querySelector<HTMLButtonElement>('.field[data-active=true]')?.focus()
  }

  const manual = filters.sort === 'manual'
  const direction = manual ? '默认顺序' : filters.descending ? '当前降序，切换为升序' : '当前升序，切换为降序'
  const Arrow = filters.descending ? ArrowDownWideNarrow : ArrowUpWideNarrow
  return <div className="filter-shelf" ref={controls} role="group" aria-label="工作台筛选"
    onPointerEnter={cancel} onPointerLeave={event => {
      if (event.pointerType === 'mouse') leave()
    }}
    onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget) && !event.currentTarget.matches(':hover')) leave()
    }}
    onKeyDown={event => {
      if (event.key === 'Escape') {
        cancel()
        setPreview(null)
        controls.current?.querySelector<HTMLButtonElement>('.field[aria-pressed=true]')?.focus()
      }
      if (event.key === 'ArrowUp') { event.preventDefault(); focusActive() }
    }}>
    <div className="fields" onKeyDown={event => {
      moveFocus(event)
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        controls.current?.querySelector<HTMLButtonElement>('.option-track [aria-pressed=true]')?.focus()
      }
    }}>
      {fields.map(({id, icon: Icon, label, current, choices}) => {
        const value = choices.find(c => c.value === current)?.label ?? current
        return <button key={id} className="field" data-field={id} aria-pressed={fixed.id === id} aria-controls={panelId}
          aria-label={label + '，' + value} data-active={active.id === id}
          onPointerEnter={event => { if (event.pointerType === 'mouse') show(id, hoverDelay) }}
          onPointerLeave={cancel}
          onFocus={event => { if (event.target.matches(':focus-visible')) show(id) }}
          onClick={() => { cancel(); setFixed(id); setPreview(null) }}>
          <Icon/><span>{label}</span>
        </button>
      })}
    </div>
    <div className="field-panel" id={panelId}>
      <Options key={active.id} field={active} change={change} />
      {active.id === 'sort' && <button className="direction" title={direction} aria-label={direction}
        disabled={manual} onClick={() => change({ descending: !filters.descending })}>
        <Arrow key={String(filters.descending)}/>
      </button>}
    </div>
  </div>
}
