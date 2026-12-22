// Clean V2 live Atlas adapter for Bone Deck C2.
// Zero legacy v1 cluster writes; category clusters attach organizer on first explicit edit.
(() => {
  if (AtlasBridge.demo) return
  const api = AtlasBridge
  const { coverUrl } = WorkBenchDashboard
  const ic = name => icons[name] || ''
  const domainGlyphs = {
    '建模': 'Box', '硬件': 'Cpu', '摄影': 'Aperture', '软件': 'CodeXml',
    '视频': 'Video', '设计': 'PanelsTopLeft', '平面设计': 'PanelsTopLeft', '文档': 'FileText',
    '渲染': 'Box', '嵌入式': 'Cpu',
  }
  const purposeLabels = {
    work: '工作目录',
    dedicated_assets: '专属素材',
    shared_assets: '共用素材',
    reference: '参考资料',
    delivery: '交付目录',
  }

  let atlasState = null
  let scanTask = null
  let syncMessage = ''
  let aiAfterScan = false
  let aiSending = false
  let inflight = null
  let pending = null
  let pendingAction = null
  let pendingActionPath = null
  let lastChange = null
  const attachLocks = new Map()

  const historyKey = 'bone-deck.atlas.chats.v1'
  let conversations = []
  try { conversations = JSON.parse(localStorage.getItem(historyKey) || '[]') } catch {}
  const newThread = () => ({ id: crypto.randomUUID(), mode: 'current', turns: [], updated: Date.now() })
  let thread = newThread()
  const undoKey = historyKey + '.undo'
  try { lastChange = JSON.parse(sessionStorage.getItem(undoKey)) } catch {}
  function rememberChange(change) {
    lastChange = change?.undo_id ? { undo_id: change.undo_id, revision: change.revision } : null
    try { sessionStorage.setItem(undoKey, JSON.stringify(lastChange)) } catch {}
  }

  const scanPill = document.createElement('div')
  scanPill.id = 'scan-pill'
  scanPill.className = 'scan-pill'
  scanPill.hidden = true
  document.body.append(scanPill)

  function paymentsTuple(item) {
    if (!item.payments?.length) return null
    const t = { received: 0, receivable: 0, paid: 0, payable: 0 }
    for (const p of item.payments) if (p.kind in t) t[p.kind] += p.amount_minor
    return [t.received / 100, t.receivable / 100, t.paid / 100, t.payable / 100].map(v => String(v))
  }

  function computeInheritedPartnersMap(productsMap, relationsList) {
    const parentsMap = new Map()
    for (const edge of relationsList || []) {
      if (edge.type !== 'part_of') continue
      if (!productsMap.has(edge.source_id) || !productsMap.has(edge.target_id)) continue
      if (!parentsMap.has(edge.source_id)) parentsMap.set(edge.source_id, [])
      parentsMap.get(edge.source_id).push(edge.target_id)
    }
    const directOf = p => {
      if (Array.isArray(p.partners)) return [...new Set(p.partners.map(v => v?.trim()).filter(Boolean))]
      return [...new Set([p.client, p.organization].map(v => v?.trim()).filter(Boolean))]
    }
    const result = new Map()
    for (const pid of productsMap.keys()) {
      const visited = new Set([pid])
      const queue = [...(parentsMap.get(pid) || [])].map(anc => [anc, [pid, anc]])
      const seen = new Set()
      const rows = []
      while (queue.length) {
        const [ancId, path] = queue.shift()
        if (visited.has(ancId)) continue
        visited.add(ancId)
        const anc = productsMap.get(ancId)
        if (!anc) continue
        for (const pname of directOf(anc)) {
          const k = pname + '::' + ancId
          if (!seen.has(k)) {
            seen.add(k)
            rows.push({ partner: pname, source_id: ancId, source_name: anc.name, path })
          }
        }
        for (const nxt of parentsMap.get(ancId) || []) {
          if (!visited.has(nxt)) queue.push([nxt, [...path, nxt]])
        }
      }
      result.set(pid, rows)
    }
    return result
  }

  // Fallback guide projection when backend projection wasn't provided (e.g. route-mocked tests).
  function guideProjection(state) {
    const byId = new Map()
    const links = []
    const candidates = new Set(state.candidates.filter(p => !p.hidden && p.disk_bytes).map(p => p.id))
    for (const item of state.guide?.projects || []) {
      const refs = item.refs || []
      for (const id of refs) {
        if (!state.products.has(id)) continue
        if (!byId.has(id)) byId.set(id, { domains: new Set(), partners: new Set() })
        const info = byId.get(id)
        for (const d of item.refDomains?.[id] ?? item.domains ?? []) info.domains.add(d)
        if (item.partnerLabel) info.partners.add(item.partnerLabel)
      }
      if (refs.length && !refs.every(id => candidates.has(id))) continue
      if (!item.domains?.length && !item.partnerLabel) continue
      links.push({
        id: 'guide:' + item.id, guideId: item.id, name: item.title, domains: item.domains || [],
        partners: item.partnerLabel ? [item.partnerLabel] : [], inheritedPartners: [],
        date: item.latest || '', worked: '', local: item, readOnly: true,
        note: item.advice?.[0] || '', next: '', version: '', subject: '',
        glyph: domainGlyphs[item.domains?.[0]] || 'FolderOpen',
        domain: item.domains?.[0] || '', project: item.title, cluster: '', size: [1, 1],
        _raw: {}, file: (item.keywords || []).join(' '),
      })
    }
    return { byId, links }
  }

  function mapProduct(p, hint, inherited) {
    const saved = (p.domains || []).filter(d => d !== '项目')
    const domains = saved.length ? saved : (p.domains_cleared ? [] : [...(hint?.domains || [])])
    const domain = domains[0] || '未分类'
    const directPartners = Array.isArray(p.partners)
      ? [...new Set(p.partners.map(v => v?.trim()).filter(Boolean))]
      : [...new Set([p.client, p.organization].map(v => v?.trim()).filter(Boolean))]
    if (p.partners == null && !directPartners.length && hint) directPartners.push(...hint.partners)
    const glyph = p.role === 'organizer' ? 'Layers3' : (domainGlyphs[domain] || 'FolderOpen')
    const stIdx = p.status ? statusKeys.indexOf(p.status) : -1
    const st = stIdx >= 0 ? stIdx : null
    const latest = (p.latest_activity?.date || p.worked_at || '').slice(0, 10)
    const worked = (p.worked_at || p.latest_activity?.date || '').slice(0, 10)
    const firstFile = p.recent_files?.[0]?.rel_path || p.bindings?.[0]?.path || '暂无文件'
    const firstMem = p.memory_docs?.[0]
    return {
      id: p.id,
      name: p.name,
      role: p.role || 'work',
      glyph,
      domain: p.role === 'organizer' && !saved.length ? '' : domain,
      domains,
      partners: directPartners,
      inheritedPartners: inherited || [],
      subject: p.subject || '',
      project: p.project || '',
      cluster: '',
      status: st,
      photo: coverUrl(p) || '',
      file: firstFile,
      note: p.note || '',
      next: p.next_step || firstMem?.next || '',
      progress: p.progress ?? null,
      date: latest,
      worked,
      size: [1, 1],
      version: p.version || '',
      finance: paymentsTuple(p),
      _raw: p,
    }
  }

  const desktopKey = 'bone-deck.active-desktop'
  try { desktopId = localStorage.getItem(desktopKey) || 'home' } catch {}
  switchProjection = () => hydrate(atlasState)

  function hydrate(nextState) {
    atlasState = nextState
    AtlasBridge.candidateCount = atlasState.candidates?.length || 0
    const { snapshot, products } = atlasState
    const prevCurrentId = current?.id
    const prevWasCategory = !!current?.isCategory

    desktops = snapshot.views.filter(v => v.desktop_ids != null)
    if (!desktops.length) desktops = [{ id: 'home', name: 'Tab一', desktop_ids: [...products.keys()] }]
    const active = desktops.find(v => v.id === desktopId) || desktops[0]
    desktopId = active.id
    try { localStorage.setItem(desktopKey, desktopId) } catch {}

    const proj = atlasState.guide?.projection
    const fallbackGuide = guideProjection(atlasState)
    const byId = proj?.registered_hints
      ? new Map(Object.entries(proj.registered_hints))
      : fallbackGuide.byId
    guideLinks = proj?.readonly_entries
      ? proj.readonly_entries.map(item => ({
          id: item.id, guideId: item.guide_id, name: item.title, domains: item.domains || [],
          partners: item.partners || [], inheritedPartners: [],
          date: item.latest || '', worked: '', local: item, readOnly: true,
          note: item.advice?.[0] || '', next: '', version: '', subject: '',
          glyph: domainGlyphs[item.domains?.[0]] || 'FolderOpen',
          domain: item.domains?.[0] || '', project: item.title, cluster: '', size: [1, 1],
          _raw: {}, file: (item.keywords || []).join(' '),
        }))
      : fallbackGuide.links
    domainNames = (snapshot.domain_names || []).filter(d => d !== '项目')
    clusters.clear()

    const inheritedMap = computeInheritedPartnersMap(products, snapshot.relations)
    records = [...products.values()].map(p => mapProduct(p, byId.get(p.id), inheritedMap.get(p.id)))

    const spaces = {}
    const sizes = {}
    const widths = {}
    const boards = {}

    for (const v of desktops) {
      spaces['tab:' + v.id] = [...(v.desktop_ids || [])].filter(id => products.has(id))
    }
    for (const p of products.values()) {
      if (p.member_ids?.length) {
        spaces['inside:' + p.id] = p.member_ids.filter(id => products.has(id))
      }
    }
    for (const l of snapshot.layouts || []) {
      if (!l.space_id || !l.product_id) continue
      const w = l.width ? Math.min(4, Math.max(1, l.width)) : null
      const h = l.height ? Math.min(4, Math.max(1, l.height)) : null
      if (w && h) {
        sizes[tileKey(l.space_id, l.product_id)] = [w, h]
        if (l.space_id.startsWith('tab:')) widths[l.product_id] = w
      }
      const m = /^cols:(\d+)$/.exec(l.section || '')
      if (m && l.x != null && l.y != null) {
        const n = Number(m[1])
        boards[l.space_id] ??= {}
        boards[l.space_id][n] ??= {}
        boards[l.space_id][n][l.product_id] = { x: l.x, y: l.y, w: w || 1, h: h || 1, manual: true }
      }
    }

    if (['domain', 'partner'].includes(filters.group) &&
        !tileChoices().some(c => c.value === filters[filters.group])) {
      filters[filters.group] = ''
    }

    // Hydrate category spaces (all:domain, all:partner, domain:*, partner:*, card:domain:*, card:partner:*)
    for (const kind of ['domain', 'partner']) {
      const catData = atlasState.categories?.[kind]
      const allKey = 'all:' + kind
      const byName = new Map()
      for (const c of catData?.categories || []) {
        byName.set(c.name, {
          name: c.name,
          member_ids: [...(c.member_ids || [])],
          organizer_id: c.organizer_id || null,
          card_layouts: c.card_layouts || [],
          desktop_layouts: c.desktop_layouts || [],
        })
      }
      if (!proj) {
        const ensureCat = name => {
          if (!byName.has(name)) byName.set(name, { name, member_ids: [], organizer_id: null, card_layouts: [], desktop_layouts: [] })
          return byName.get(name)
        }
        const addMember = (name, id) => {
          if (!name || name === '未分类' || name === '项目') return
          const entry = ensureCat(name)
          if (!entry.member_ids.includes(id)) entry.member_ids.push(id)
        }
        for (const r of records) {
          if (r.role === 'organizer') continue
          const vals = kind === 'domain' ? (r.domains || []) : effectivePartnersOf(r)
          for (const v of vals) addMember(v, r.id)
        }
        for (const g of guideLinks) {
          const vals = kind === 'domain' ? (g.domains || []) : (g.partners || [])
          for (const v of vals) addMember(v, g.id)
        }
      }
      const keysForAll = []
      for (const c of byName.values()) {
        const ck = kind + ':' + c.name
        const cardSpace = 'card:' + ck
        const memberIds = [...(c.member_ids || [])]
        if (!memberIds.length && !(kind === 'domain' ? domainNames : (snapshot.partner_names || [])).includes(c.name)) continue
        keysForAll.push(ck)
        spaces[ck] = memberIds
        spaces[cardSpace] = [...memberIds]
        const linkedOrg = c.organizer_id ? records.find(r => r.id === c.organizer_id) : null
        // Category clusters are editable in V2! Browsing creates no record; first edit attaches organizer on demand.
        clusters.set(ck, {
          isCluster: true,
          isCategory: true,
          id: ck,
          categoryKind: kind,
          categoryName: c.name,
          organizerId: c.organizer_id || null,
          readOnly: false,
          name: c.name,
          project: c.name,
          domain: kind === 'domain' ? c.name : '合作方',
          domains: kind === 'domain' ? [c.name] : [],
          partners: kind === 'partner' ? [c.name] : [],
          inheritedPartners: [],
          glyph: 'Layers3',
          photo: linkedOrg?.photo || memberIds.map(id => records.find(r => r.id === id)?.photo).find(Boolean) || '',
          size: [2, 2],
          date: linkedOrg?.date || '',
          status: linkedOrg ? linkedOrg.status : null,
          version: linkedOrg?.version || '',
          file: '',
          progress: linkedOrg ? linkedOrg.progress : null,
          note: linkedOrg?.note || '',
          next: linkedOrg?.next || '',
          finance: linkedOrg?.finance || null,
          _raw: linkedOrg?._raw || {},
        })
        for (const l of [...(c.card_layouts || []), ...(c.desktop_layouts || [])]) {
          if (!l.space_id || !l.product_id) continue
          const w = l.width ? Math.min(4, Math.max(1, l.width)) : null
          const h = l.height ? Math.min(4, Math.max(1, l.height)) : null
          if (w && h) sizes[tileKey(l.space_id, l.product_id)] = [w, h]
          const m = /^cols:(\d+)$/.exec(l.section || '')
          if (m && l.x != null && l.y != null) {
            const n = Number(m[1])
            boards[l.space_id] ??= {}
            boards[l.space_id][n] ??= {}
            boards[l.space_id][n][l.product_id] = { x: l.x, y: l.y, w: w || 1, h: h || 1, manual: true }
          }
        }
      }
      spaces[allKey] = keysForAll
      for (const l of catData?.all_layouts || []) {
        if (!l.space_id || !l.product_id) continue
        const w = l.width ? Math.min(4, Math.max(1, l.width)) : null
        const h = l.height ? Math.min(4, Math.max(1, l.height)) : null
        if (w && h) {
          sizes[tileKey(l.space_id, l.product_id)] = [w, h]
          widths[l.product_id] = w
        }
        const m = /^cols:(\d+)$/.exec(l.section || '')
        if (m && l.x != null && l.y != null) {
          const n = Number(m[1])
          boards[l.space_id] ??= {}
          boards[l.space_id][n] ??= {}
          boards[l.space_id][n][l.product_id] = { x: l.x, y: l.y, w: w || 1, h: h || 1, manual: true }
        }
      }
    }

    layout = { spaces, sizes, widths, boards, next: products.size + 1 }
    C2.hydrate(snapshot.layouts || [])

    if (page === 'detail' && prevCurrentId != null) {
      const nextCurr = prevWasCategory ? clusters.get(prevCurrentId)
        : (productById(prevCurrentId) || clusters.get(prevCurrentId) || guideLinks.find(x => x.id === prevCurrentId))
      if (nextCurr) {
        current = nextCurr
        if (currentSpace) current.size = sizeIn(currentSpace, current.id)
      } else { page = 'desktop'; trail = [] }
    } else if (records.length) {
      current = records[0]
    }

    document.documentElement.removeAttribute('data-atlas-loading')
    document.title = 'Bone Deck · 本机工作台'
    const activeEdit = document.activeElement?.closest?.('#stage [data-edit]')
    const draftEdit = activeEdit ? { key: activeEdit.dataset.edit, value: activeEdit.value } : null
    draw()
    if (draftEdit) {
      const nextEdit = document.querySelector(`#stage [data-edit="${draftEdit.key}"]`)
      if (nextEdit) { nextEdit.value = draftEdit.value; nextEdit.focus() }
    }
    if (!floater.hidden) drawAssistant()
  }

  // Real overview dashboard with physical-path deduplication.
  updateDashboard = function (preview) {
    if (!atlasState) return
    const { domains, projects } = filterSources()
    const list = projectionItems().filter(x => x.role !== 'organizer' && matchesSearch(x))
    const distribution = byCategory() ? {
      label: filters.group === 'partner' ? '合作方分布' : '领域分布', counts: Object.create(null),
    } : undefined
    const overview = { activity_days: {}, domain_counts: Object.create(null), disk_bytes: 0, unmeasured: 0 }
    const seenDirs = new Set()
    const dirOwners = new Map()
    for (const x of list) {
      for (const b of x._raw?.bindings || []) {
        const dkey = (x._raw.binding_resolved_paths?.[b.binding_id] || b.path || '').toLowerCase()
        if (!dkey) continue
        if (!dirOwners.has(dkey)) dirOwners.set(dkey, new Set())
        dirOwners.get(dkey).add(x.id)
      }
    }
    const sharedDirs = new Set([...dirOwners.entries()].filter(([, s]) => s.size > 1).map(([k]) => k))
    const countedSharedFallback = new Set()
    for (const x of list) {
      if (distribution) {
        const labels = partnerView() && effectivePartnersOf(x).length ? effectivePartnersOf(x)
          : [filters[filters.group] || categoryValues(x)[0] || categoryFallback()]
        for (const label of labels) distribution.counts[label] = (distribution.counts[label] || 0) + 1
      }
      for (const [day, count] of Object.entries(x._raw.activity_days || {})) {
        overview.activity_days[day] = (overview.activity_days[day] || 0) + count
      }
      for (const d of new Set(x.domains)) overview.domain_counts[d] = (overview.domain_counts[d] || 0) + 1
      const bBytes = x._raw?.binding_disk_bytes
      if (bBytes && Object.keys(bBytes).length) {
        for (const b of x._raw.bindings || []) {
          if (!(b.binding_id in bBytes)) continue
          const dkey = (x._raw.binding_resolved_paths?.[b.binding_id] || b.path || b.binding_id).toLowerCase()
          if (!seenDirs.has(dkey)) {
            seenDirs.add(dkey)
            overview.disk_bytes += bBytes[b.binding_id] || 0
          }
        }
      } else if (x._raw?.disk_bytes != null) {
        const pDirs = (x._raw.bindings || []).map(b => (x._raw.binding_resolved_paths?.[b.binding_id] || b.path || '').toLowerCase()).filter(Boolean)
        const hitShared = pDirs.filter(d => sharedDirs.has(d))
        if (hitShared.length) {
          const unseen = hitShared.filter(d => !countedSharedFallback.has(d))
          if (unseen.length) {
            overview.disk_bytes += x._raw.disk_bytes
            for (const d of unseen) countedSharedFallback.add(d)
          }
        } else {
          overview.disk_bytes += x._raw.disk_bytes
        }
      } else {
        overview.unmeasured++
      }
    }
    const items = list.map(x => ({
      id: x.id, name: x.name, status: x.status != null ? statusKeys[x.status] : null,
      cover: x._raw?.cover || null, cover_version: x._raw?.cover_version || null,
      version: x.version, domains: x.domains, cluster_id: null, summary: x.note, note: x.note,
      latest_activity: x._raw?.latest_activity || (x.date ? { date: x.date } : null),
      recent_files: x._raw?.recent_files || [],
      memory_docs: x._raw?.memory_docs || [],
    }))
    const tilePreview = preview ? {
      key: (preview.isCluster ? 'cluster:' : 'product:') + preview.id,
      item: {
        id: preview.id, name: preview.name, status: preview.status != null ? statusKeys[preview.status] : null,
        cover: preview._raw?.cover || null, cover_version: preview._raw?.cover_version || null,
        domains: preview.domain ? [preview.domain] : [], summary: preview.note,
        latest_activity: preview.date ? { date: preview.date } : null,
        background: preview._raw?.background || [],
        memory_docs: preview._raw?.memory_docs || [],
      },
      parent: preview.isCluster ? undefined : (preview.project || undefined),
    } : undefined
    dashboard({
      filters, domains, projects, items,
      includesIndex: list.some(x => x.guideId),
      distribution, overview,
      order: filterLayout.order, side: filterLayout.side,
      preview: tilePreview,
      change: changeFilters,
    })
  }

  // Real recent files, multi-bindings by purpose, real memory, real relations & candidates.
  recentFiles = function () {
    const raw = current?._raw
    if (raw?.recent_files?.length) {
      return raw.recent_files.slice(0, 4).map(f => [f.rel_path, f.mtime.slice(5, 10), 'FileText', f.binding_id])
    }
    return []
  }

  function primaryBinding(raw) {
    const list = raw?.bindings || []
    return list.find(b => !b.purpose || b.purpose === 'work') || list[0] || null
  }

  function bindingsHtml(raw) {
    const list = raw?.bindings || []
    if (!list.length) return ''
    return `<div class="bindings-list" aria-label="绑定目录与素材">${list.map(b => {
      const label = purposeLabels[b.purpose] || '工作目录'
      const showCode = !b.purpose || b.purpose === 'work'
      return `<div class="binding-row" data-binding-id="${esc(b.binding_id)}" data-purpose="${esc(b.purpose || 'work')}">
        <span class="binding-purpose">${esc(label)}</span>
        <span class="binding-path" title="${esc(b.path)}">${esc(b.path)}</span>
        <span class="binding-actions">
          <button type="button" class="bare" data-live="openBinding" data-binding-id="${esc(b.binding_id)}" title="打开 ${esc(label)}">${ic('FolderOpen')}打开</button>
          ${showCode ? `<button type="button" class="bare" data-live="codeBinding" data-binding-id="${esc(b.binding_id)}" title="用 VS Code 打开">${ic('CodeXml')}Code</button>` : ''}
        </span>
      </div>`
    }).join('')}</div>`
  }

  function localEntries() {
    if (current.local) return [current.local]
    return (atlasState.guide?.projects || []).filter(item => item.refs?.includes(current.id))
  }
  function localFolders(item) {
    const rows = [...(item.paths || []), ...(item.units || []).map(([name, key]) => ['工作模块', key, name])]
    return rows.map(([type, key, name]) => {
      const path = atlasState.guide.folders?.[key]
      if (!path) return ''
      return `<button data-live="localFolder" data-key="${esc(key)}" title="${esc(path)}">
        ${ic('FolderOpen')}<span><small>${esc(type)}</small>${esc(name)}</span>${ic('ArrowUpRight')}</button>`
    }).join('')
  }
  function localNotes(item) {
    const notes = [...(item.advice || []), ...(item.checks || [])]
    return notes.map(text => `<p>${esc(text)}</p>`).join('')
  }

  recentPanel = function () {
    if (current.guideId) {
      const rows = localFolders(current.local)
      return `<section class="recent"><h3>目录与素材</h3>
        <div class="local-folders">${rows || '未关联文件夹'}</div></section>`
    }
    const raw = current?._raw
    const files = recentFiles()
    const listHtml = files.length
      ? files.map(([name, time, glyph], i) =>
          button('recent:' + i, '<span>' + esc(name) + '</span><time>' + esc(time) + '</time>' + icon('ArrowUpRight'), glyph, '', name)
        ).join('')
      : '<div class="none">暂无最近文件</div>'
    const guide = !current.isCategory && localEntries().length
      ? '<button class="bare" data-live="localFiles">目录与素材</button>' : ''
    const primary = primaryBinding(raw)
    const launchHtml = primary ? launches() : ''
    return `<section class="recent"><h3>最近文件 ${guide}${current.date ? `<span>${esc(current.date.slice(5).replace('-', ' / '))}</span>` : ''}</h3>
      <div class="filelist">${listHtml}</div>${launchHtml}${bindingsHtml(raw)}</section>`
  }

  timeline = function (compact = false) {
    if (current.readOnly) {
      const notes = current.local ? localNotes(current.local) : ''
      return `<section class="timeline local-notes"><h3>工作记录 <span>${esc(current.date)}</span></h3>${notes || '<div class="none">暂无工作记录</div>'}</section>`
    }
    const raw = current?._raw
    const mems = raw?.memory_docs || []
    const context = raw?.background?.at(-1) || [raw?.owner, ...effectivePartnersOf(current)].filter(Boolean).join(' · ')
    const memBtn = button('memory', '项目记忆', 'History', 'bare')
    const memRows = mems.slice(0, 2).map((d, i) => `<div class="event">
      <time>${esc((d.updated_at || '').slice(5, 10) || '记忆')}</time>
      <span>${esc([d.stage, d.summary || d.excerpt].filter(Boolean).join(' · ') || d.source_path)}</span>
      ${compact && i === mems.length - 1 ? memBtn : ''}
    </div>`).join('')
    return `<section class="timeline"><h3>工作记录 <span>${esc(current.date || '')}</span> ${compact ? launchButton() : memBtn}</h3>
      <div class="event"><time>笔记</time><textarea data-edit="note" aria-label="最近进展" rows="2" placeholder="记下最新进展…">${esc(current.note || '')}</textarea></div>
      ${context ? `<div class="event"><time>背景</time><span>${esc(context)}</span>${compact && !mems.length ? memBtn : ''}</div>` : ''}
      ${memRows || (!context ? `<div class="event"><time>记忆</time><span>暂无项目记忆文档</span>${compact ? memBtn : ''}</div>` : '')}
      <div class="todo"><span>下一步</span><textarea data-edit="next" aria-label="下一步" rows="2" placeholder="准备接着做什么？">${esc(current.next || '')}</textarea></div>
    </section>`
  }

  const origMatches = matches
  matches = function (item, key) {
    if (String(item.id) === String(current.id)) return false
    if (key === 'lineage' || key === 'manual') {
      const rels = atlasState?.snapshot?.relations || []
      const types = key === 'lineage' ? ['evolved_from', 'forked_from'] : ['uses', 'companion_of', 'part_of']
      return rels.some(r => types.includes(r.type) &&
        ((r.source_id === current.id && r.target_id === item.id) || (r.target_id === current.id && r.source_id === item.id)))
    }
    return origMatches(item, key)
  }

  relationCandidatesHtml = function () {
    if (!current || current.readOnly || current.isCategory) return ''
    const cands = (atlasState?.snapshot?.relation_candidates || []).filter(
      c => c.source_id === current.id || c.target_id === current.id
    )
    const discoverBtn = `<button type="button" class="bare" data-live="discoverRelations">${ic('Sparkles')} 发现候选关联</button>`
    if (!cands.length) return `<div class="rel-candidates">${discoverBtn}</div>`
    const rows = cands.map(c => {
      const otherId = c.source_id === current.id ? c.target_id : c.source_id
      const other = productById(otherId)
      const label = other ? other.name : otherId
      return `<div class="rel-cand" data-cand-id="${esc(c.id)}">
        <strong>${esc(label)} · ${esc(c.relation_type)}</strong>
        <span>${esc(c.reason)}</span>
        ${c.uncertainties?.length ? `<small>疑点：${esc(c.uncertainties.join('；'))}</small>` : ''}
        <div class="rel-cand-ops">
          <button type="button" class="on" data-live="acceptCand" data-id="${esc(c.id)}">确认</button>
          <button type="button" class="bare" data-live="dismissCand" data-id="${esc(c.id)}">排除</button>
        </div>
      </div>`
    }).join('')
    return `<div class="rel-candidates"><h4>待确认候选关联 (${cands.length})</h4>${rows}${discoverBtn}</div>`
  }

  // ---- V2 Serialized Persistence with On-Demand Category Organizer Attach ----
  async function ensureRealRecordId(target) {
    if (!target || target.readOnly) throw Error('只读条目不支持直接编辑')
    if (!target.isCategory) return target.id
    if (target.organizerId) return target.organizerId
    const lockKey = target.categoryKind + ':' + target.categoryName
    if (attachLocks.has(lockKey)) return attachLocks.get(lockKey)
    const task = (async () => {
      await api.apply({
        op: 'attach_category_organizer',
        category_kind: target.categoryKind,
        name: target.categoryName,
      })
      const fresh = await api.refresh()
      const cat = fresh?.categories?.[target.categoryKind]?.categories?.find(c => c.name === target.categoryName)
      const orgId = cat?.organizer_id
      if (!orgId) throw Error('未能关联分类详情记录，请重试')
      target.organizerId = orgId
      return orgId
    })()
    attachLocks.set(lockKey, task)
    try { return await task } finally { attachLocks.delete(lockKey) }
  }

  function captureTarget(item = current) {
    if (!item) return null
    return {
      id: item.id,
      isCategory: !!item.isCategory,
      categoryKind: item.categoryKind || null,
      categoryName: item.categoryName || null,
      organizerId: item.organizerId || null,
      readOnly: !!item.readOnly,
    }
  }

  function enqueueWrite(runner, toastText, { refreshOnError = true } = {}) {
    return C2.queue.push(
      runner,
      () => api.refresh(),
      (err, reloadFailed) => {
        if (reloadFailed) C2.queue.snapshot(() => hydrate(atlasState))
        notify(err?.message || String(err))
      },
      refreshOnError,
    ).then(ok => {
      if (ok && toastText) notify(toastText)
      return ok
    })
  }

  // 1) Rename, Note, Next Step persistence (strictly V2 product/organizer or rename_category!)
  stage.addEventListener('focusout', e => {
    const el = e.target
    if (!current || current.readOnly) return
    const snapTarget = captureTarget(current)
    if (el.matches('.rename input')) {
      const nextName = el.value.trim()
      if (!nextName) { el.value = current.name; return }
      if (snapTarget.isCategory) {
        if (nextName === snapTarget.categoryName) return
        enqueueWrite(async () => {
          await api.apply({
            op: 'rename_category',
            category_kind: snapTarget.categoryKind,
            name: snapTarget.categoryName,
            new_name: nextName,
          })
          const nextKey = snapTarget.categoryKind + ':' + nextName
          if (current?.id === snapTarget.id) {
            current.id = nextKey
            current.name = nextName
            current.categoryName = nextName
          }
          if (filters[snapTarget.categoryKind] === snapTarget.categoryName) {
            filters[snapTarget.categoryKind] = nextName
          }
        }, '已重命名分类')
        return
      }
      if (nextName === current._raw?.name) return
      current.name = nextName
      enqueueWrite(() => api.apply({ op: 'update_product', product_id: snapTarget.id, changes: { name: nextName } }), '已保存名称')
      return
    }
    if (el.matches('[data-edit="note"]')) {
      const val = el.value
      if (val === (current._raw?.note || '') && (!snapTarget.isCategory || snapTarget.organizerId)) return
      if (val === '' && snapTarget.isCategory && !snapTarget.organizerId) return
      enqueueWrite(async () => {
        const realId = await ensureRealRecordId(snapTarget)
        await api.editor('product', realId).note(val)
      }, '已保存笔记', { refreshOnError: false })
      return
    }
    if (el.matches('[data-edit="next"]')) {
      const val = el.value.trim() || null
      if (val === (current._raw?.next_step || null) && (!snapTarget.isCategory || snapTarget.organizerId)) return
      if (val === null && snapTarget.isCategory && !snapTarget.organizerId) return
      enqueueWrite(async () => {
        const realId = await ensureRealRecordId(snapTarget)
        await api.apply({ op: 'update_product', product_id: realId, changes: { next_step: val } })
      }, '已保存下一步')
    }
  })

  // 2) Progress dial / slider / preset persistence with target capture & immediate flush on navigation!
  let progTimer = null
  let pendingProg = null
  window.flushPendingProgress = function flushPendingProgress() {
    if (!pendingProg) return
    clearTimeout(progTimer)
    progTimer = null
    const job = pendingProg
    pendingProg = null
    enqueueWrite(async () => {
      const realId = await ensureRealRecordId(job.target)
      await api.apply({ op: 'update_product', product_id: realId, changes: { progress: job.progress } })
    }, '已保存进度')
  }
  const origSetPercent = setPercent
  setPercent = function (value, source) {
    origSetPercent(value, source)
    if (!current || current.readOnly) return
    const target = captureTarget(current)
    const prog = current.progress
    if (pendingProg && pendingProg.target.id !== target.id) {
      window.flushPendingProgress()
    }
    pendingProg = { target, progress: prog }
    clearTimeout(progTimer)
    progTimer = setTimeout(() => window.flushPendingProgress(), 280)
  }

  // 3) Cover upload persistence (always /api/covers/product/{realId}, never undefined or cluster!)
  const uploadEl = box('upload')
  uploadEl.onchange = () => {
    const file = uploadEl.files[0]
    uploadEl.value = ''
    if (!file?.type.startsWith('image/') || !current || current.readOnly) return
    const snapTarget = captureTarget(current)
    enqueueWrite(async () => {
      const realId = await ensureRealRecordId(snapTarget)
      await api.editor('product', realId).cover(file)
    }, '封面已更新')
  }

  // 4) Real Payments Modal (preserves existing payment IDs and all untouched rows!)
  openPaymentsModal = function () {
    if (!current || current.readOnly) return
    const snapTarget = captureTarget(current)
    const existing = structuredClone(current._raw?.payments || [])
    const kindLabels = { received: '已收', receivable: '待收', paid: '已付', payable: '待付' }

    function renderRows(rows) {
      if (!rows.length) return '<div class="none">暂无收支流水，点击下方新增一条。</div>'
      return rows.map((p, idx) => `<div class="payment-row" data-idx="${idx}" data-pay-id="${esc(p.id || '')}">
        <select data-pf="kind">${Object.entries(kindLabels).map(([k, l]) => `<option value="${k}" ${p.kind === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
        <input data-pf="amount" type="number" min="0.01" step="0.01" value="${(p.amount_minor / 100).toFixed(2)}" required placeholder="金额">
        <input data-pf="currency" value="${esc(p.currency || 'CNY')}" maxlength="3" pattern="[A-Z]{3}" required>
        <input data-pf="party" value="${esc(p.party || '')}" required placeholder="往来方">
        <input data-pf="memo" value="${esc(p.memo || '')}" placeholder="备注（可选）">
        <button type="button" class="bare" data-remove-pay="${idx}" aria-label="删除流水">${ic('X')}</button>
      </div>`).join('')
    }

    function openDialog(rows) {
      const sumByCur = new Map()
      for (const p of rows) {
        const cur = p.currency || 'CNY'
        if (!sumByCur.has(cur)) sumByCur.set(cur, { received: 0, receivable: 0, paid: 0, payable: 0 })
        if (p.kind in sumByCur.get(cur)) sumByCur.get(cur)[p.kind] += p.amount_minor
      }
      const summaryHtml = [...sumByCur.entries()].map(([cur, t]) =>
        `<div class="balance"><span>${esc(cur)} 实际盈利</span><strong>${((t.received - t.paid) / 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}</strong></div>`
      ).join('')
      popup('项目收支', `<form id="money-form">
        ${summaryHtml}
        <div class="payment-list">${renderRows(rows)}</div>
        <div class="payment-actions">
          <button type="button" id="add-payment-row">${ic('Plus')} 新增流水</button>
          <button type="submit" class="on">保存收支</button>
        </div>
      </form>`)
      const collect = () => Array.from(dialog.querySelectorAll('.payment-row')).map(row => {
        const rawId = row.dataset.payId || ('pay-' + crypto.randomUUID().slice(0, 8))
        const kind = row.querySelector('[data-pf="kind"]').value
        const amount = Math.round(Number(row.querySelector('[data-pf="amount"]').value) * 100)
        const currency = row.querySelector('[data-pf="currency"]').value.trim().toUpperCase() || 'CNY'
        const party = row.querySelector('[data-pf="party"]').value.trim()
        const memo = row.querySelector('[data-pf="memo"]').value.trim() || null
        const entry = { id: rawId, kind, amount_minor: amount, currency, party }
        if (memo) entry.memo = memo
        return entry
      })
      dialog.querySelector('#add-payment-row').onclick = () => {
        const curRows = Array.from(dialog.querySelectorAll('.payment-row')).map(row => ({
          id: row.dataset.payId || ('pay-' + crypto.randomUUID().slice(0, 8)),
          kind: row.querySelector('[data-pf="kind"]').value,
          amount_minor: Math.max(100, Math.round((Number(row.querySelector('[data-pf="amount"]').value) || 0) * 100)),
          currency: row.querySelector('[data-pf="currency"]').value.trim().toUpperCase() || 'CNY',
          party: row.querySelector('[data-pf="party"]').value.trim(),
          memo: row.querySelector('[data-pf="memo"]').value.trim() || null,
        }))
        curRows.push({ id: 'pay-' + crypto.randomUUID().slice(0, 8), kind: 'received', amount_minor: 10000, currency: 'CNY', party: '', memo: null })
        openDialog(curRows)
      }
      dialog.querySelectorAll('[data-remove-pay]').forEach(btn => {
        btn.onclick = () => {
          const idx = Number(btn.dataset.removePay)
          const curRows = Array.from(dialog.querySelectorAll('.payment-row')).map(row => ({
            id: row.dataset.payId || '',
            kind: row.querySelector('[data-pf="kind"]').value,
            amount_minor: Math.max(1, Math.round((Number(row.querySelector('[data-pf="amount"]').value) || 0) * 100)),
            currency: row.querySelector('[data-pf="currency"]').value.trim().toUpperCase() || 'CNY',
            party: row.querySelector('[data-pf="party"]').value.trim(),
            memo: row.querySelector('[data-pf="memo"]').value.trim() || null,
          }))
          curRows.splice(idx, 1)
          openDialog(curRows)
        }
      })
      dialog.querySelector('#money-form').onsubmit = e => {
        e.preventDefault()
        const nextPayments = collect()
        if (nextPayments.some(p => !p.party || !Number.isInteger(p.amount_minor) || p.amount_minor <= 0)) {
          return notify('请填写有效的正数金额与往来方')
        }
        dialog.close()
        enqueueWrite(async () => {
          const realId = await ensureRealRecordId(snapTarget)
          await api.apply({ op: 'update_product', product_id: realId, changes: { payments: nextPayments } })
        }, '已保存收支')
      }
    }
    openDialog(existing)
  }

  // 5) Intercept detail actions (status, folder, code, recent, launch, memory + scoped permissions)
  document.addEventListener('click', e => {
    const liveBtn = e.target.closest('[data-live]')
    if (liveBtn) {
      e.stopImmediatePropagation()
      handleLive(liveBtn)
      return
    }
    const control = e.target.closest('[data-action]')
    if (!control || !atlasState) return
    const rawAct = control.dataset.action
    const idx = rawAct.indexOf(':')
    const action = idx < 0 ? rawAct : rawAct.slice(0, idx)
    const value = idx < 0 ? '' : rawAct.slice(idx + 1)
    const bindingId = primaryBinding(current?._raw)?.binding_id
    if (action === 'state') {
      e.stopImmediatePropagation()
      const nextStatus = statusKeys[Number(value)]
      dialog.close()
      const snapTarget = captureTarget(current)
      enqueueWrite(async () => {
        const realId = await ensureRealRecordId(snapTarget)
        await api.apply({ op: 'update_product', product_id: realId, changes: { status: nextStatus } })
      }, '已更新状态')
      return
    }
    if (action === 'folder' || action === 'launch') {
      e.stopImmediatePropagation()
      if (!bindingId) return notify('该项目暂无绑定工作目录')
      api.open('explorer', bindingId).then(() => notify('已打开工作目录')).catch(err => notify(err.message))
      return
    }
    if (action === 'code') {
      e.stopImmediatePropagation()
      if (!bindingId) return notify('该项目暂无绑定工作目录')
      api.open('vscode', bindingId).then(() => notify('已用 VS Code 打开')).catch(err => notify(err.message))
      return
    }
    if (action === 'recent') {
      e.stopImmediatePropagation()
      const f = recentFiles()[Number(value)]
      if (!f) return
      api.openFile(f[3], f[0]).then(() => notify('已打开 ' + f[0])).catch(err => notify(err.message))
      return
    }
    if (action === 'memory') {
      e.stopImmediatePropagation()
      const raw = current?._raw || {}
      const docs = raw?.memory_docs || []
      const inhText = (current.inheritedPartners || []).map(r => `${r.partner}（继承自 ${r.source_name}）`).join('、')
      const details = [
        ['负责人', raw.owner],
        ['合作方', partnerValues(current).join('、')],
        ['继承合作方', inhText],
        ['领域', (current.domains || []).join('、')],
      ].filter(([, v]) => v).map(([label, v]) => `<p>${label}　${esc(v)}</p>`).join('')
      const facts = (raw.background || []).map(fact => `<li>${esc(fact)}</li>`).join('')
      const background = details || facts ? `<section class="atlas-mem"><strong>项目背景</strong>${details}${facts ? '<ul>' + facts + '</ul>' : ''}</section>` : ''
      const html = docs.length
        ? docs.map(d => `<div class="atlas-mem"><strong>${esc(d.source_path)}</strong><p>${esc([d.stage, d.summary || d.excerpt, d.blocker && '阻碍 · ' + d.blocker, d.next && '下一步 · ' + d.next].filter(Boolean).join('\n'))}</p></div>`).join('')
        : ''
      const aiOn = raw.allow_ai === null || raw.allow_ai === undefined ? !raw.local_only : !!raw.allow_ai
      const pubOn = raw.allow_publish === null || raw.allow_publish === undefined ? !raw.local_only : !!raw.allow_publish
      const permHtml = (!current.readOnly && !current.isCategory && raw.id)
        ? `<div class="perm-row">
            <span>本机命令行 AI 已可整理全部项目</span>
            <label><input type="checkbox" id="perm-ai" ${aiOn ? 'checked' : ''}> 允许网页模型读取与整理此项目</label>
            <label><input type="checkbox" id="perm-pub" ${pubOn ? 'checked' : ''}> 允许公开发布</label>
          </div>`
        : ''
      popup('项目记忆', permHtml + ((background + html) || '<p>可通过 AI 对话补充这个项目的背景。</p>'))
      const snapTarget = captureTarget(current)
      const aiEl = dialog.querySelector('#perm-ai')
      const pubEl = dialog.querySelector('#perm-pub')
      if (aiEl) aiEl.onchange = () => enqueueWrite(() => api.apply({ op: 'update_product', product_id: snapTarget.id, changes: { allow_ai: aiEl.checked } }), aiEl.checked ? '已开启此项目网页模型授权' : '已关闭此项目网页模型授权')
      if (pubEl) pubEl.onchange = () => enqueueWrite(() => api.apply({ op: 'update_product', product_id: snapTarget.id, changes: { allow_publish: pubEl.checked } }), pubEl.checked ? '已允许公开发布' : '已关闭公开发布')
      return
    }
  }, true)

  // Connect C2 CommitQueue & undo!
  C2.connect(api, () => hydrate(atlasState))
  onUndo = C2.undo

  /* ---- Real Assistant & Real Settings inside #float ---- */
  assistantTabs.chat = {
    chat: ['AI 对话', 'Sparkles'],
    history: ['历史对话', 'History'],
    model: ['对话模型', 'Network'],
  }
  assistantTabs.settings = {
    desktop: ['桌面设置', 'LayoutGrid'],
    storage: ['数据存储', 'HardDrive'],
    scan: ['目录扫描', 'ScanLine'],
    sync: ['数据同步', 'RefreshCw'],
    aiAccess: ['AI 与授权', 'Network'],
  }

  tabs = function () {
    const items = Object.entries(assistantTabs[assist.scope]).map(([k, [name, glyph]]) =>
      op('aiTab:' + k, name, glyph, k === assist.tab ? 'on' : '', name)).join('')
    const sw = assist.scope === 'settings'
      ? `<button type="button" data-live="openChat" class="bare assist-switch" aria-label="切换到 AI 对话" title="切换到 AI 对话">${ic('Sparkles')}</button>`
      : `<button type="button" data-live="openSettings" class="bare assist-switch" aria-label="切换到设置" title="切换到设置">${ic('Settings2')}</button>`
    return `<div class="assist-tabs">${items}${sw}</div>`
  }

  function describeOp(opObj) {
    const prod = id => (atlasState.products.get(id) || atlasState.candidates.find(p => p.id === id))?.name + ' (' + id + ')'
    const tabName = desktops.find(v => v.id === opObj.view_id)?.name || opObj.view_id
    switch (opObj.op) {
      case 'create_desktop': return '新建 Tab · ' + opObj.name + ' · ' + (opObj.product_ids?.length || 0) + ' 项'
      case 'rename_desktop': return '重命名 Tab · ' + tabName + ' → ' + opObj.name
      case 'delete_desktop': return '删除 Tab 及布局，保留项目 · ' + tabName
      case 'add_to_desktop': case 'remove_from_desktop':
        return (opObj.op === 'add_to_desktop' ? '加入 Tab' : '移出 Tab') + ' · ' + tabName + ' · ' + opObj.product_ids.length + ' 项'
      case 'add_domain': return '新建领域 · ' + opObj.name
      case 'delete_domain': return '删除领域及全部关联 · ' + opObj.name
      case 'assign_domain': case 'unassign_domain':
        return (opObj.op === 'assign_domain' ? '加入领域' : '移出领域') + ' · ' + opObj.name + ' · ' + opObj.product_ids.length + ' 项\n' + opObj.product_ids.map(prod).join('、')
      case 'add_partner': return '新建合作方 · ' + opObj.name
      case 'delete_partner': return '删除合作方 · ' + opObj.name
      case 'assign_partner': case 'unassign_partner':
        return (opObj.op === 'assign_partner' ? '登记合作方' : '移出合作方') + ' · ' + opObj.name + ' · ' + opObj.product_ids.length + ' 项'
      case 'rename_category': return '重命名分类 · ' + opObj.name + ' → ' + opObj.new_name
      case 'pin_category_member': return '展示放入分类 · ' + opObj.name + ' · ' + (opObj.product_ids?.length || 1) + ' 项'
      case 'hide_category_member': return '展示移出分类 · ' + opObj.name + ' · ' + (opObj.product_ids?.length || 1) + ' 项'
      case 'upsert_product': return '新建整理集群 · ' + (opObj.product?.name || opObj.product?.id)
      case 'add_member': return '放入集群 · ' + prod(opObj.container_id)
      case 'remove_member': return '移出集群 · ' + prod(opObj.container_id)
      case 'admit_product': return '收录候选 · ' + prod(opObj.product_id)
      case 'set_cover': return '设置封面 · ' + prod(opObj.product_id)
      case 'add_tags': return '加标签 · ' + prod(opObj.product_id) + ' · ' + opObj.tags.join('、')
      case 'remember_fact': return (opObj.previous_fact ? '更正背景' : '补充背景') + ' · ' + prod(opObj.product_id) +
        '\n' + (opObj.previous_fact ? opObj.previous_fact + ' → ' : '') + opObj.fact
      case 'forget_fact': return '删除背景 · ' + prod(opObj.product_id) + '\n' + opObj.fact
      case 'update_product': {
        const labels = {
          owner: '负责人', partners: '合作方', client: '客户', organization: '合作机构',
          domains: '领域', project: '项目', subject: '对象', status: '状态',
          progress: '进度', next_step: '下一步', ai_summary: 'AI 摘要',
        }
        const item = atlasState.products.get(opObj.product_id)
        const display = value => Array.isArray(value) ? value.join('、') || '无' : value ?? '未填写'
        const edits = Object.entries(opObj.changes).map(([field, value]) =>
          (labels[field] || field) + '　' + display(item?.[field]) + ' → ' + display(value))
        return '更新项目 · ' + prod(opObj.product_id) + '\n' + edits.join('\n')
      }
      case 'add_relation': return '建立关系 · ' + prod(opObj.relation.source_id) + ' -[' + opObj.relation.type + ']-> ' + prod(opObj.relation.target_id)
      case 'remove_relation': return '移除关系 · ' + prod(opObj.relation.source_id) + ' -[' + opObj.relation.type + ']-> ' + prod(opObj.relation.target_id)
      case 'propose_relation_candidate': return '候选关联建议 · ' + prod(opObj.candidate.source_id) + ' ↔ ' + prod(opObj.candidate.target_id)
      case 'accept_relation_candidate': return '确认候选关联 · ' + opObj.candidate_id
      case 'dismiss_relation_candidate': return '排除候选关联 · ' + opObj.candidate_id
      case 'exclude_relation': return '排除关系 · ' + prod(opObj.exclusion.source_id) + ' ↔ ' + prod(opObj.exclusion.target_id)
      default: return opObj.op
    }
  }

  const quickPrompts = [
    ['整理归类', '按用途新建 Tab 并整理已授权项目', 'Layers3'],
    ['发现候选', '帮我分析待收录的候选目录并建议分类', 'ScanLine'],
    ['查看进度', '总结目前进行中的项目和下一步计划', 'Clock3'],
    ['挑封面', '帮我看看项目缩略图，挑一张好看的设为封面', 'ImagePlus'],
  ]

  function focusedProduct() {
    if (page === 'detail') return !current?.isCategory && !current?.guideId ? current?._raw : null
    return atlasState?.products.get(thread.lastProductId)
  }

  chatBody = function () {
    const showInflight = inflight && inflight.threadId === thread.id
    const body = thread.turns.map(m => `<div class="${m.role === 'user' ? 'question' : 'answer'}">${esc(m.content)}</div>`).join('')
    const emptyWelcome = !thread.turns.length && !showInflight ? `
      <div class="project-commands">
        ${quickPrompts.map(([label, q, glyph]) => `<button type="button" class="suggestion" data-live="quick" data-q="${esc(q)}">${ic(glyph)}<span>${esc(label)}</span></button>`).join('')}
      </div>` : ''
    const cands = atlasState?.candidates?.length || 0
    const total = atlasState?.products.size || 0
    const focus = focusedProduct()
    return `
      <div class="thread-head">
        ${focus ? `<span class="chat-focus">${page === 'detail' ? '当前项目' : '上次更新'} · ${esc(focus.name)}</span>`
          : `<span>${total} 个项目${cands ? ' · ' + cands + ' 个候选' : ''}</span>`}
        <button type="button" data-live="newChat" class="bare">${ic('Plus')} 新对话</button>
      </div>
      <div class="chat-scroll">
        ${emptyWelcome}
        ${body}
        ${showInflight ? `<div class="question">${esc(inflight.question)}</div><div class="answer" id="live-answer">${esc(inflight.answer)}</div>` : ''}
        ${pendingAction === 'request_access' ? `<section class="atlas-plan"><div class="atlas-plan-head"><strong>${ic('KeyRound')} 需要本机工作区授权</strong></div>
          <div class="atlas-row"><button type="button" data-live="grantAccess" class="atlas-primary">${ic('Check')} 允许 AI 访问本机工作区</button><button type="button" data-live="dismissAction" class="bare">暂不</button></div></section>` : ''}
        ${pendingAction === 'add_root' && pendingActionPath ? `<section class="atlas-plan"><div class="atlas-plan-head"><strong>${ic('FolderOpen')} 授权并扫描新目录</strong></div>
          <p class="atlas-sub">${esc(pendingActionPath)}</p>
          <div class="atlas-row"><button type="button" data-live="approveRoot" class="atlas-primary">${ic('Check')} 授权并开始扫描</button><button type="button" data-live="dismissAction" class="bare">取消</button></div></section>` : ''}
        ${pendingAction === 'start_scan' ? `<section class="atlas-plan"><div class="atlas-plan-head"><strong>${ic('ScanLine')} 准备扫描本机目录</strong></div>
          <div class="atlas-row"><button type="button" data-live="aiStartScan" class="atlas-primary">${ic('ScanLine')} 开始后台扫描</button><button type="button" data-live="dismissAction" class="bare">取消</button></div></section>` : ''}
        ${pendingAction === 'confirm_undo' ? `<section class="atlas-plan"><div class="atlas-plan-head"><strong>${ic('Undo2')} 确认撤销上次操作</strong></div>
          <div class="atlas-row"><button type="button" data-live="undoAI" class="atlas-primary">${ic('Undo2')} 确认撤销</button><button type="button" data-live="dismissAction" class="bare">取消</button></div></section>` : ''}
        ${pending ? `<section class="atlas-plan">
          <div class="atlas-plan-head"><strong>${ic('Sparkles')} 提案预览 · ${pending.plan.ops.length} 项</strong></div>
          <ol style="max-height:170px;overflow-y:auto">${pending.plan.ops.map(o => {
            const thumb = o.op === 'set_cover' ? coverUrl({ cover: o.cover }) : null
            return '<li>' + esc(describeOp(o)) + (thumb ? `<img class="atlas-plan-thumb" alt="" src="${esc(thumb)}">` : '') + '</li>'
          }).join('')}</ol>
          <div class="atlas-row"><button type="button" data-live="confirmAI" class="atlas-primary">${ic('Check')} 确认执行</button><button type="button" data-live="cancelAI" class="bare">取消</button></div>
        </section>` : ''}
      </div>
      <div class="atlas-composer">
        <textarea rows="1" aria-label="提问" placeholder="告诉我项目的背景、合作方或所属领域…" id="live-ask"></textarea>
        <button type="button" data-live="send" aria-label="发送" ${pending || aiSending ? 'disabled' : ''}>${ic('Send')}</button>
      </div>`
  }

  historyBody = function () {
    const rows = conversations.map((t, i) => {
      let lastIdx = -1
      for (let k = t.turns.length - 1; k >= 0; k--) if (t.turns[k]?.role === 'user') { lastIdx = k; break }
      const lastQ = (lastIdx >= 0 ? t.turns[lastIdx].content : t.turns[0]?.content) || '空对话'
      const lastA = (lastIdx >= 0 ? t.turns[lastIdx + 1]?.content : t.turns[1]?.content || '').split('\n')[0] || '查看记录'
      const date = new Date(t.updated || Date.now())
      const time = date.toDateString() === new Date().toDateString()
        ? date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
        : date.toLocaleDateString('zh-CN', { month: 'numeric', day: 'numeric' })
      return `<details class="thread-row">
        <summary class="thread-line">
          <span class="thread-title" data-summary="${esc(lastA.slice(0, 80))}"><span>${esc(lastQ.slice(0, 80))}</span></span>
          <span class="thread-actions">
            <time datetime="${date.toISOString()}">${time}</time>
            <button type="button" class="resume" data-live="resume" data-index="${i}">继续</button>
          </span>
        </summary>
        <div class="thread-log-open">${t.turns.map(m => `<div class="${m.role === 'user' ? 'question' : 'answer'}">${esc(m.content)}</div>`).join('')}</div>
      </details>`
    }).join('')
    return `<div class="thread-head"><h2>历史对话</h2><button type="button" data-live="newChat" class="bare">${ic('Plus')} 新对话</button></div>
      <div class="chat-scroll history-list">${rows || '<p>暂无历史对话记录。</p>'}</div>`
  }

  let cachedModel = null, cachedSchedule = null, cachedRoots = null
  let storageInfo, storageError = '', storageBusy = false, storageTarget = ''
  settingsBody = function () {
    switch (assist.tab) {
      case 'desktop': return layoutEditor()
      case 'storage': {
        const title = '<h2>核心数据存储位置</h2>'
        if (!storageInfo) return title + '<p>' + esc(storageError || '正在读取…') + '</p>'
        return title + `<section class="storage-panel">
          <div><h3>当前目录</h3><code>${esc(storageInfo.path)}</code></div>
          <p>保存项目记录、布局、笔记、封面、缩略图和本机设置。切换位置不会移动项目源文件。</p>
          ${!storageInfo.selectable ? '<p>此服务已指定数据目录，无法在网页切换。</p>' : `
          <label for="storage-path">新目录</label>
          <input id="storage-path" value="${esc(storageTarget)}" placeholder="输入新路径或选择空文件夹" autocomplete="off" ${storageBusy ? 'disabled' : ''}>
          <div class="storage-actions">
            <button type="button" data-live="pickStorage" ${storageBusy ? 'disabled' : ''}>${ic('FolderOpen')} 选择文件夹</button>
            <button type="button" data-live="moveStorage" class="atlas-primary" ${storageBusy ? 'disabled' : ''}>复制并切换</button>
          </div>
          <p>请选择私人目录，避开扫描范围。校验完成后自动刷新，原目录保留为备份。切换期间请暂停其他助手的写入。</p>
          <p role="status">${esc(storageBusy ? '正在复制和校验，请勿关闭页面…' : storageError)}</p>`}
        </section>`
      }
      case 'history': return historyBody()
      case 'model':
      case 'aiAccess': {
        const cfg = cachedModel || { configured: false, workspace_access: false }
        return `<h2>AI 与本机授权</h2>
          <div class="atlas-access-box">
            <label class="atlas-toggle">
              <input type="checkbox" id="workspace-access" ${cfg.workspace_access ? 'checked' : ''} ${cfg.configured ? '' : 'disabled'}>
              <span>允许网页模型访问工作区元信息（仍受单项目授权限制）</span>
            </label>
          </div>
          <h3>模型连接</h3>
          <div class="choices">
            <button type="button" data-live="preset" data-p="ollama">本地 Ollama</button>
            <button type="button" data-live="preset" data-p="lmstudio">本地 LM Studio</button>
            <button type="button" data-live="preset" data-p="openai">OpenAI 兼容</button>
          </div>
          <div class="atlas-model">
            <label>Endpoint<input id="endpoint" value="${esc(cfg.endpoint || '')}" placeholder="https://api.example.com"></label>
            <label>API Key<input type="password" autocomplete="new-password" id="api-key" placeholder="${cfg.has_key ? '••••••••••••（已加密保存，留空沿用）' : '本地模型可留空'}"></label>
            <div class="atlas-model-field">
              <div class="atlas-model-head">
                <label for="model">Model</label>
                <button type="button" data-live="fetchModels" class="bare">${ic('RefreshCw')} 获取可用模型</button>
              </div>
              <input id="model" list="model-list" value="${esc(cfg.model || '')}" placeholder="点击「获取可用模型」选择">
              <datalist id="model-list"></datalist>
              <div id="model-picks" class="atlas-model-picks" hidden></div>
            </div>
          </div>
          <div class="atlas-row">
            <button type="button" data-live="saveModel" class="atlas-primary">${ic('Check')} 保存设置</button>
            <button type="button" data-live="testModel">${ic('Network')} 测试连接</button>
          </div>`
      }
      case 'scan': {
        const cands = atlasState?.candidates || []
        const ready = cands.filter(p => p.recent_files.length).length
        const freq = cachedSchedule?.frequency || 'off'
        const roots = cachedRoots || []
        return `<h2>目录扫描与授权</h2>
          <h3>已授权目录 · ${roots.length}</h3>
          <div class="atlas-ignored">
            ${roots.map(r => `<div class="credential"><span>${esc(r.path)}</span>${r.custom ? `<button type="button" data-live="removeRoot" data-alias="${esc(r.alias)}" class="bare">移除</button>` : '<small style="color:var(--low)">默认</small>'}</div>`).join('') || '<p>正在读取…</p>'}
          </div>
          <div class="atlas-row">
            <button type="button" data-live="pickRoot" class="atlas-primary">${ic('FolderOpen')} 选择文件夹</button>
            <input id="new-root-path" placeholder="或输入路径，如 D:\\Photo" style="flex:1;min-width:140px;border:1px solid var(--edge);border-radius:9px;background:#14161f;color:inherit;padding:7px 10px;font:12.5px inherit">
            <button type="button" data-live="addRoot">添加</button>
          </div>
          <h3>定时扫描</h3>
          <div class="choices">
            ${[['off', '关闭'], ['daily', '每天'], ['weekly', '每周']].map(([k, v]) =>
              `<button type="button" data-live="freq" data-f="${k}" class="${freq === k ? 'on' : ''}">${v}</button>`).join('')}
          </div>
          <div class="scan-run">
            <button type="button" data-live="scan" class="on">${ic('ScanLine')} 立即后台扫描</button>
          </div>
          <div class="thread-head">
            <h3>候选目录 · ${cands.length}</h3>
            ${ready ? `<button type="button" data-live="admitAll" class="atlas-primary">${ic('Plus')} 一键收录全部（${ready}）</button>` : ''}
          </div>
          <div class="atlas-cand-list">
            ${cands.map(p => `<section class="scan-result atlas-cand" data-candidate="${esc(p.id)}">
              <div class="atlas-cand-head"><strong>${esc(p.name)}</strong><span>${p.recent_files.length ? p.recent_files.length + ' 个文件' : '空目录'}</span></div>
              <div class="atlas-cand-path">${esc(p.bindings[0].path)}</div>
              <div class="atlas-row"><input aria-label="标签" placeholder="标签（逗号分隔，可选）"></div>
              <div class="atlas-row"><button type="button" data-live="admit" class="on" ${p.recent_files.length ? '' : 'disabled'}>收录</button><button type="button" data-live="ignore" class="bare">忽略</button></div>
            </section>`).join('') || '<p>暂无待收录候选目录。</p>'}
          </div>`
      }
      case 'sync': {
        return `<h2>数据同步与手机只读</h2>
          <div class="sync-grid"><span>聊天与人工笔记</span><b>仅本机</b><span>收支明细</span><b>仅本机</b><span>公开布局与进度</span><b>只读快照</b></div>
          <div class="choices">
            <button type="button" data-live="dry-run">预演变更</button>
            <button type="button" data-live="build-preview">构建本地手机预览</button>
            <button type="button" data-live="publish" class="on">${ic('RefreshCw')} 同步发布</button>
          </div>
          <div class="atlas-row"><a class="atlas-link" href="/preview/" target="_blank" rel="noopener">${ic('ArrowUpRight')} 打开手机只读预览</a></div>
          <p id="sync-state">${esc(syncMessage)}</p>`
      }
      default: return chatBody()
    }
  }

  const origDrawAssistant = drawAssistant
  drawAssistant = function () {
    origDrawAssistant()
    const askEl = box('live-ask')
    if (askEl) {
      const autoGrow = () => {
        askEl.style.height = '32px'
        const h = Math.min(120, Math.max(32, askEl.scrollHeight))
        askEl.style.height = h + 'px'
        askEl.style.overflowY = askEl.scrollHeight > 120 ? 'auto' : 'hidden'
      }
      askEl.value = thread.draft || ''
      autoGrow()
      askEl.oninput = () => { thread.draft = askEl.value; autoGrow() }
      askEl.onkeydown = e => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault()
          floater.querySelector('[data-live="send"]')?.click()
        }
      }
      const sc = floater.querySelector('.chat-scroll')
      if (sc) sc.scrollTop = sc.scrollHeight
    }
    const accessEl = box('workspace-access')
    if (accessEl) {
      accessEl.onchange = () => api.setAccess(accessEl.checked).then(r => {
        cachedModel = r
        notify(r.workspace_access ? '已开启本机工作区 AI 授权' : '已关闭本机工作区 AI 授权')
      }).catch(err => notify(err.message))
    }
    const picks = box('model-picks')
    if (picks) {
      picks.onclick = e => {
        const b = e.target.closest('[data-pick-model]')
        if (!b) return
        box('model').value = b.dataset.pickModel
        for (const x of picks.querySelectorAll('button')) x.classList.toggle('on', x === b)
      }
    }
    if ((assist.tab === 'model' || assist.tab === 'aiAccess') && !cachedModel) {
      api.model().then(cfg => { cachedModel = cfg; if (!floater.hidden && (assist.tab === 'model' || assist.tab === 'aiAccess')) drawAssistant() }).catch(() => {})
    }
    const pathInput = box('storage-path')
    if (pathInput) pathInput.oninput = () => { storageTarget = pathInput.value }
    if (assist.tab === 'storage' && !storageInfo && !storageError) {
      api.storage().then(data => { storageInfo = data }).catch(err => { storageError = err.message })
        .finally(() => { if (!floater.hidden && assist.tab === 'storage') drawAssistant() })
    }
    if (assist.tab === 'scan' && !cachedSchedule) {
      api.schedule().then(s => { cachedSchedule = s; if (!floater.hidden && assist.tab === 'scan') drawAssistant() }).catch(() => {})
    }
    if (assist.tab === 'scan' && !cachedRoots) {
      api.roots().then(r => { cachedRoots = r.roots; if (!floater.hidden && assist.tab === 'scan') drawAssistant() }).catch(() => {})
    }
  }

  async function sendPrompt(msg, { mode = 'all', silentUserLabel } = {}) {
    if (aiSending) return
    const focus = mode === 'all' ? focusedProduct() : null
    if (!silentUserLabel && /^(请|帮我|把)?(刚才|上次|上一步|这个|那次|本次)?(的)?(提案|修改|操作)?(撤销|撤回|回退|还原)(一下|吧|掉)?[!！。.?？]*$|^(undo|revert)$/i.test(msg.trim())) {
      thread.turns.push({ role: 'user', content: msg }, { role: 'assistant', content: '好的，确认要撤销上次执行的操作吗？' })
      thread.draft = ''
      thread.updated = Date.now()
      pendingAction = 'confirm_undo'
      conversations = [structuredClone(thread), ...conversations.filter(t => t.id !== thread.id)].slice(0, 30)
      drawAssistant()
      try { localStorage.setItem(historyKey, JSON.stringify(conversations)) } catch {}
      return
    }
    aiSending = true
    pendingAction = null
    const revision = atlasState.snapshot.revision
    const ids = [...atlasState.products.keys()]
    const scope = JSON.stringify([revision, mode, ids, filters.group === 'cluster' ? desktopId : null, focus?.id || null])
    const history = thread.scope === scope ? thread.turns.slice(thread.start).slice(-20).map(m => ({ ...m, content: m.content.slice(0, 8000) })) : []
    const body = {
      message: msg, history, expected_revision: revision,
      active_space_id: activeSpace(),
      ...(focus ? { active_product_id: focus.id } : {}),
      ...(filters.group === 'cluster' ? { active_desktop_id: desktopId } : {}),
      context_ids: ids, include_all_allowed: true, discover: mode === 'discover',
    }
    const displayQ = silentUserLabel || msg
    const targetThread = thread
    inflight = { threadId: targetThread.id, question: displayQ, answer: '…' }
    targetThread.draft = ''
    if (!floater.hidden && assist.tab === 'chat') drawAssistant()
    let streamed = ''
    try {
      const plan = await api.previewStream(body, (piece, isStatus) => {
        if (isStatus) {
          inflight.answer = streamed ? streamed + '\n（' + piece + '）' : piece
          const el = floater.querySelector('#live-answer')
          if (el) el.textContent = inflight.answer
          return
        }
        streamed += piece
        inflight.answer = streamed
        const el = floater.querySelector('#live-answer')
        if (el) {
          el.textContent = streamed
          const sc = floater.querySelector('.chat-scroll')
          if (sc) sc.scrollTop = sc.scrollHeight
        }
      })
      if (!plan.configured) throw Error('请先在左侧「对话模型」中配置模型')
      if (targetThread.scope !== scope) targetThread.start = targetThread.turns.length
      Object.assign(targetThread, { scope, mode: 'all', draft: '', updated: Date.now() })
      targetThread.turns.push({ role: 'user', content: displayQ }, { role: 'assistant', content: plan.ops?.length ? '待确认的提案 · ' + plan.answer : plan.answer })
      pending = plan.ops?.length ? { body, plan, targetThread } : null
      pendingAction = plan.action || null
      pendingActionPath = plan.action_path || null
      inflight = null
      conversations = [structuredClone(targetThread), ...conversations.filter(t => t.id !== targetThread.id)].slice(0, 30)
      if (!floater.hidden && assist.tab === 'chat') drawAssistant()
      try { localStorage.setItem(historyKey, JSON.stringify(conversations)) } catch {}
    } catch (err) {
      if (inflight) {
        const el = floater.querySelector('#live-answer')
        if (el && !streamed) el.textContent = '请求失败：' + err.message
        inflight = null
      }
      notify(err.message)
    } finally {
      aiSending = false
      const btn = floater.querySelector('[data-live="send"]')
      if (btn && !pending) btn.disabled = false
    }
  }

  let creatingTab = false
  async function createTab() {
    if (creatingTab) return
    const digits = '零一二三四五六七八九十'
    let n = desktops.length + 1, name
    do { name = 'Tab' + (digits[n] || n); n++ } while (desktops.some(v => v.name === name))
    const view_id = 'desk-' + crypto.randomUUID()
    creatingTab = true
    try {
      await api.apply({ op: 'create_desktop', view_id, name })
      desktopId = view_id
      sortQuery = $('.query input').value = ''
      filters = initialFilters()
      await api.refresh()
      desk.scrollTop = 0
    } finally { creatingTab = false }
  }

  async function handleLive(btn) {
    const act = btn.dataset.live
    try {
      if (act === 'pickStorage' || act === 'moveStorage') {
        if (storageBusy || !storageInfo?.selectable) return
        if (act === 'pickStorage') {
          const chosen = await api.pickStorage()
          if (chosen.path && box('storage-path')) box('storage-path').value = storageTarget = chosen.path
          return
        }
        storageTarget = box('storage-path').value.trim()
        if (!storageTarget) return notify('请先选择新目录')
        if (C2.queue.state === 'saving') return notify('请等待桌面保存完成')
        if (!window.confirm(`将核心数据从\n${storageInfo.path}\n复制到\n${storageTarget}\n\n包括模型配置等私人数据。校验成功后切换并刷新页面，原目录保留。继续吗？`)) return
        storageBusy = true
        drawAssistant()
        try {
          await api.moveStorage(storageInfo.path, storageTarget, atlasState.snapshot.revision)
          location.reload()
        } catch (err) {
          storageBusy = false
          storageError = err.message
          drawAssistant()
        }
        return
      }
      if (act === 'openBinding') {
        await api.open('explorer', btn.dataset.bindingId)
        return notify('已打开目录')
      }
      if (act === 'codeBinding') {
        await api.open('vscode', btn.dataset.bindingId)
        return notify('已用 VS Code 打开')
      }
      if (act === 'discoverRelations') {
        const res = await api.discoverRelations({
          product_ids: current ? [current.id] : undefined,
          include_unauthorized: false,
          persist: true,
          expected_revision: atlasState.snapshot.revision,
        })
        await api.refresh()
        return notify(res.candidates.length ? `发现 ${res.candidates.length} 条候选关联（待确认）` : '暂未发现新的候选关联')
      }
      if (act === 'acceptCand') {
        return enqueueWrite(() => api.apply({ op: 'accept_relation_candidate', candidate_id: btn.dataset.id }), '已确认并写入正式关联')
      }
      if (act === 'dismissCand') {
        return enqueueWrite(() => api.apply({ op: 'dismiss_relation_candidate', candidate_id: btn.dataset.id, reason: '用户排除' }), '已排除该候选关联')
      }
      if (act === 'localProject') {
        const project = guideLinks.find(x => x.guideId === btn.dataset.id)
        if (!project) return
        return openWorkspaceItem(project.id, project, null)
      }
      if (act === 'localFolder') return await api.openIndexedFolder(btn.dataset.key)
      if (act === 'localFiles') {
        const entries = localEntries()
        return popup('目录与素材', entries.map(item =>
          `<section class="local-notes">${entries.length > 1 ? '<h3>' + esc(item.title) + '</h3>' : ''}
            <div class="local-folders">${localFolders(item)}</div>${localNotes(item)}</section>`).join(''))
      }
      if (act === 'newTab') return await createTab()
      if (act === 'openChat') return openAssistant('chat')
      if (act === 'openSettings') return openAssistant('desktop')
      if (act === 'openScan') return openAssistant('scan')
      if (act === 'newChat') { thread = newThread(); pending = null; pendingAction = null; return drawAssistant() }
      if (act === 'quick') {
        const el = box('live-ask')
        if (el) { el.value = btn.dataset.q; el.dispatchEvent(new Event('input')); el.focus() }
        return
      }
      if (act === 'send') {
        const msg = box('live-ask')?.value.trim()
        if (!msg) return
        return await sendPrompt(msg)
      }
      if (act === 'resume') {
        thread = structuredClone(conversations[btn.dataset.index])
        pending = null
        return openAssistant('chat')
      }
      if (act === 'dismissAction') { pendingAction = null; pendingActionPath = null; return drawAssistant() }
      if (act === 'approveRoot') {
        const targetPath = pendingActionPath
        pendingAction = null
        pendingActionPath = null
        const res = await api.addRoot(targetPath)
        cachedRoots = res.roots
        aiAfterScan = true
        drawAssistant()
        notify('已授权目录 ' + targetPath + '，正在后台扫描…')
        api.scan().catch(err => notify(err.message))
        return
      }
      if (act === 'pickRoot') {
        notify('请在系统弹窗中选择文件夹…')
        const picked = await api.pickFolder()
        if (!picked?.path) return
        const res = await api.addRoot(picked.path)
        cachedRoots = res.roots
        drawAssistant()
        notify('已添加授权目录，正在后台扫描…')
        api.scan().catch(err => notify(err.message))
        return
      }
      if (act === 'addRoot') {
        const p = box('new-root-path')?.value.trim()
        if (!p) return notify('请先输入或选择目录路径')
        const res = await api.addRoot(p)
        cachedRoots = res.roots
        drawAssistant()
        notify('已添加授权目录，正在后台扫描…')
        api.scan().catch(err => notify(err.message))
        return
      }
      if (act === 'removeRoot') {
        const res = await api.removeRoot(btn.dataset.alias)
        cachedRoots = res.roots
        drawAssistant()
        api.scan().catch(() => {})
        return notify('已移除授权目录')
      }
      if (act === 'aiOnboard') {
        openAssistant('chat')
        cachedModel = await api.model()
        if (!cachedModel.configured) { openAssistant('model'); return notify('请先配置对话模型') }
        pendingAction = cachedModel.workspace_access ? 'start_scan' : 'request_access'
        return drawAssistant()
      }
      if (act === 'grantAccess') {
        cachedModel = await api.setAccess(true)
        pendingAction = 'start_scan'
        notify('已开启本机工作区授权')
        return drawAssistant()
      }
      if (act === 'aiStartScan') {
        pendingAction = null
        aiAfterScan = true
        drawAssistant()
        notify('已在后台开始扫描，完成后 AI 将自动汇报')
        api.scan().catch(err => notify(err.message))
        return
      }
      if (act === 'confirmAI') {
        const { body, plan, targetThread } = pending
        btn.disabled = true
        let res
        try { res = await api.confirm(body, plan) } catch (err) { btn.disabled = false; throw err }
        rememberChange(res.change)
        pending = null
        await api.refresh()
        drawAssistant()
        if (res.verification && !res.verification.verified) {
          return notify('修改已提交，但后端回读核验存在差异，请核对当前结果。')
        }
        if (atlasState.snapshot.revision !== res.change?.revision) return notify('目录有新变化，请核对当前结果')
        const changed = new Set(plan.ops.flatMap(op => op.product_id ? [op.product_id] : op.product_ids || []))
        if (changed.size) targetThread.lastProductId = changed.size === 1 ? [...changed][0] : null
        const scope = JSON.parse(targetThread.scope)
        scope[0] = res.change.revision
        if (!body.active_product_id) scope[4] = targetThread.lastProductId || null
        targetThread.scope = JSON.stringify(scope)
        targetThread.turns.push({ role: 'assistant', content: '提案已执行，工作台已同步。' })
        conversations = [structuredClone(targetThread), ...conversations.filter(t => t.id !== targetThread.id)]
        try { localStorage.setItem(historyKey, JSON.stringify(conversations)) } catch {}
        drawAssistant()
        return notify('提案已执行')
      }
      if (act === 'cancelAI') {
        const { targetThread } = pending
        targetThread.turns.push({ role: 'assistant', content: '提案已取消，没有写入项目。' })
        conversations = [structuredClone(targetThread), ...conversations.filter(t => t.id !== targetThread.id)]
        try { localStorage.setItem(historyKey, JSON.stringify(conversations)) } catch {}
        pending = null
        return drawAssistant()
      }
      if (act === 'undoAI') {
        if (lastChange) { await api.undo(lastChange.undo_id, lastChange.revision); rememberChange(null) }
        else await api.undo()
        pendingAction = null
        await api.refresh()
        drawAssistant()
        return notify('提案已撤销')
      }
      if (act === 'preset') {
        const map = {
          ollama: ['http://127.0.0.1:11434/v1/chat/completions', 'qwen2.5:14b'],
          lmstudio: ['http://127.0.0.1:1234/v1/chat/completions', 'local-model'],
          openai: ['https://api.openai.com/v1/chat/completions', 'gpt-4o-mini'],
        }
        const [ep, mdl] = map[btn.dataset.p]
        box('endpoint').value = ep
        if (!box('model').value) box('model').value = mdl
        return
      }
      if (act === 'fetchModels') {
        const ep = box('endpoint').value.trim()
        if (!ep) return notify('请先填写 Endpoint')
        notify('正在获取可用模型…')
        const r = await api.listModels({ endpoint: ep, api_key: box('api-key').value || undefined })
        if (r.ok && r.models.length) {
          box('model-list').innerHTML = r.models.map(m => `<option value="${esc(m)}">`).join('')
          const cur = box('model').value.trim()
          const picks = box('model-picks')
          picks.innerHTML = r.models.map(m => `<button type="button" data-pick-model="${esc(m)}" class="${m === cur ? 'on' : ''}">${esc(m)}</button>`).join('')
          picks.hidden = false
          if (!cur) box('model').value = r.models[0]
          notify(`已获取 ${r.models.length} 个模型 · ${r.elapsed_ms} ms`)
        } else notify((r.error || '未获取到模型') + ' · ' + r.elapsed_ms + ' ms')
        return
      }
      if (act === 'saveModel') {
        cachedModel = await api.saveModel({
          endpoint: box('endpoint').value.trim(),
          model: box('model').value.trim(),
          api_key: box('api-key').value || undefined,
        })
        drawAssistant()
        return notify('模型设置已保存')
      }
      if (act === 'testModel') {
        notify('正在测试连接…')
        const r = await api.testModel({
          endpoint: box('endpoint').value.trim(),
          model: box('model').value.trim(),
          api_key: box('api-key').value || undefined,
        })
        return notify((r.ok ? '连接成功' : r.error) + ' · ' + r.elapsed_ms + ' ms')
      }
      if (act === 'freq') {
        cachedSchedule = await api.saveSchedule(btn.dataset.f)
        drawAssistant()
        return notify('定时扫描已更新')
      }
      if (act === 'scan') {
        notify('已在后台开始扫描')
        api.scan().catch(err => notify(err.message))
        return
      }
      if (act === 'admitAll') {
        const ops = atlasState.candidates.filter(p => p.recent_files.length)
          .map(p => ({ op: 'admit_product', product_id: p.id, tags: [] }))
        if (!ops.length) return notify('没有可收录目录')
        return enqueueWrite(() => api.apply(ops), `已收录 ${ops.length} 个项目`)
      }
      if (act === 'admit' || act === 'ignore') {
        const row = btn.closest('[data-candidate]')
        const cand = atlasState.candidates.find(p => p.id === row.dataset.candidate)
        if (!cand) return
        if (act === 'admit') {
          const tags = (row.querySelector('input')?.value || '').split(/[,，]/).map(t => t.trim()).filter(Boolean)
          return enqueueWrite(() => api.apply({ op: 'admit_product', product_id: cand.id, tags }), '已收录 ' + cand.name)
        }
        await api.apply({ op: 'ignore_path', path: cand.bindings[0].path })
        api.scan().catch(() => {})
        return notify('已忽略目录')
      }
      if (act === 'dry-run' || act === 'build-preview' || act === 'publish') {
        syncMessage = '正在处理…'
        drawAssistant()
        const opts = { dry_run: act === 'dry-run', local_only_build: act === 'build-preview', skip_scan: true }
        const res = await api.sync(opts, job => { syncMessage = job.message || '处理中…'; drawAssistant() })
        const diff = `新增 ${res.added_products.length} · 更新 ${res.updated_products.length} · 移除 ${res.removed_products.length}`
        syncMessage = act === 'dry-run' ? '预演完成 · ' + diff
          : act === 'build-preview' ? '本地构建完成 · ' + diff
          : (res.deployed ? '同步发布完成 · ' : '仅本地构建（未配置远端） · ') + diff
        drawAssistant()
        return
      }
    } catch (err) {
      notify(err.message)
    }
  }

  api.on('change', state => C2.queue.snapshot(() => hydrate(state)))
  api.on('task', task => {
    scanTask = task
    const busy = task && ['queued', 'running'].includes(task.status)
    scanPill.hidden = !busy
    if (busy) scanPill.textContent = task.message || '正在扫描工作区…'
    if (aiAfterScan && task?.status === 'succeeded') {
      aiAfterScan = false
      const cands = atlasState?.candidates?.filter(p => p.recent_files.length) || []
      if (cands.length) {
        sendPrompt(`刚完成扫描，发现 ${cands.length} 个候选目录，请帮我分析并给出分类收录建议。`, { mode: 'discover', silentUserLabel: '分析新扫描的候选目录' })
      } else {
        notify('扫描完成，没有新的非空候选目录')
      }
    }
  })

  api.start().catch(() => {
    document.documentElement.removeAttribute('data-atlas-loading')
    notify('无法加载工作台，请刷新重试。')
  })
})()
