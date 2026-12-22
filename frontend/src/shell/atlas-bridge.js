// Clean C2 Atlas API bridge. Demo mode activates only by explicit ?demo=1 or non-C2 path.
const AtlasBridge = (() => {
  const demo = !location.pathname.startsWith('/workbench-c2/') ||
    new URLSearchParams(location.search).get('demo') === '1'
  if (!demo) document.documentElement.dataset.atlasLoading = '1'
  const baseScripts = ['detail.js', 'workspace.js', 'lab.js', 'filter-layout.js', 'assistant.js']
  const scripts = demo ? baseScripts : [...baseScripts, 'atlas-live.js']
  const version = new URL(document.currentScript.src).search
  for (const src of scripts) {
    const script = document.createElement('script')
    script.async = false
    script.src = src + version
    document.head.append(script)
  }
  if (demo) return { demo }

  let token, state, generation = 0
  let filters = { ...WorkBenchDashboard.defaults, sort: 'manual' }
  const events = new EventTarget()
  function emit(type, detail) {
    events.dispatchEvent(new CustomEvent(type, { detail }))
  }
  async function request(path, body, method = body ? 'POST' : 'GET', retry = true) {
    const headers = {}
    if (body) {
      headers['X-Atlas-Token'] = token
      if (!(body instanceof FormData)) headers['Content-Type'] = 'application/json'
    }
    const response = await fetch('/api/' + path, {
      method, headers,
      body: body instanceof FormData ? body : JSON.stringify(body),
    })
    if (response.status === 403 && body && retry) {
      token = (await request('meta')).write_token
      return request(path, body, method, false)
    }
    if (response.status === 403) throw Error('写入授权失效，请保留草稿并刷新页面。')
    if (response.status === 409 && path === 'tasks/sync') throw Error('已有同步任务正在运行。')
    if (response.status === 409) throw Error(path === 'tasks/scan'
      ? '已有扫描任务正在运行，请稍后刷新。'
      : '版本冲突，未覆盖已有修改。请复制草稿，刷新核对后再试。')
    if (!response.ok) {
      const detail = (await response.json().catch(() => ({}))).detail
      throw Error(typeof detail === 'string' ? detail : '请求失败（' + response.status + '）')
    }
    return response.json()
  }

  const index = rows => new Map(rows.map(row => [row.id, row]))
  async function refresh(patch = {}, full = true) {
    filters = { ...filters, ...patch }
    if (!state) full = true
    const seq = ++generation
    const { q, domain, status, group, sort, descending, project, subject, cluster } = filters
    const query = {
      q, domain: domain || null, group_by: group, sort, descending,
      status: status && status !== 'unfinished' ? status : null,
      unfinished: status === 'unfinished', cluster_id: cluster || null,
      project: project || null, subject: subject || null, candidates: false,
    }
    for (let attempt = 0; attempt < 3; attempt++) {
      const [snapshot, config, result, guide, domainCats, partnerCats] = await Promise.all([
        full ? request('snapshot') : state.snapshot,
        full ? request('config') : state.config,
        request('query', { query }),
        full ? request('project-guide').catch(() => state?.guide ?? null) : state.guide,
        full ? request('categories/domain').catch(() => state?.categories?.domain ?? null) : state.categories?.domain,
        full ? request('categories/partner').catch(() => state?.categories?.partner ?? null) : state.categories?.partner,
      ])
      if (seq !== generation) return
      if (snapshot.revision !== config.revision || snapshot.revision !== result.revision ||
          snapshot.generated_at !== result.generated_at) {
        full = true
        continue
      }
      const products = index(snapshot.products.filter(p => !p.unassigned && !p.hidden))
      const clusters = index(snapshot.clusters)
      const tiles = WorkBenchDashboard.tilesFor({ products, clusters }, result, group)
      state = {
        snapshot, config, filters, result, products, clusters, tiles, guide,
        categories: { domain: domainCats, partner: partnerCats },
        candidates: snapshot.products.filter(p => p.unassigned === true),
        ignored: config.config.ignored_paths,
      }
      emit('change', state)
      return state
    }
    throw Error('目录正在更新，请刷新核对。')
  }

  // V2 product/organizer editor using real product ID and explicit revision.
  function editor(type, id) {
    if (type !== 'product') throw Error('V2 仅支持编辑真实 product / organizer 记录')
    const item = state.products.get(id)
    const revision = state.snapshot.revision
    const encoded = encodeURIComponent(id)
    return {
      item,
      raw: state.config.config.products.find(row => row.id === id),
      save(changes) {
        return apply({ op: 'update_product', product_id: id, changes }, revision)
      },
      note(note) {
        return request('notes/' + encoded, {
          note, expected_revision: revision,
          expected_note_revision: item?.note_revision ?? 'missing',
        }, 'PUT')
      },
      cover(file) {
        const data = new FormData()
        data.set('file', file)
        data.set('expected_revision', revision)
        return request('covers/product/' + encoded, data)
      },
    }
  }
  async function apply(op, revision = state.snapshot.revision) {
    const res = await request('apply', { ops: Array.isArray(op) ? op : [op], expected_revision: revision })
    if (state?.snapshot && res?.revision) state.snapshot.revision = res.revision
    return res
  }
  async function monitor(task) {
    while (['queued', 'running'].includes(task.status)) {
      emit('task', task)
      await new Promise(resolve => setTimeout(resolve, 450))
      task = (await request('tasks/status')).scan
    }
    emit('task', task)
    await refresh()
  }
  return {
    demo, editor, apply, refresh,
    saveDesktop: value => request('settings/desktop', value, 'PUT'),
    on(type, fn) { events.addEventListener(type, e => fn(e.detail)) },
    getState: () => state,
    async start() {
      const meta = await request('meta')
      token = meta.write_token
      try { C2.loadPreferences(await request('settings/desktop')) }
      catch { C2.loadPreferences(null) }
      emit('task', meta.tasks.scan)
      await refresh()
      if (['queued', 'running'].includes(meta.tasks.scan.status)) await monitor(meta.tasks.scan)
    },
    schedule: () => request('settings/scan-schedule'),
    saveSchedule: frequency => request('settings/scan-schedule', { frequency }, 'PUT'),
    roots: () => request('settings/roots'),
    addRoot: (path, alias = null) => request('settings/roots', { path, alias }),
    removeRoot: alias => request('settings/roots/' + encodeURIComponent(alias), {}, 'DELETE'),
    pickFolder: () => request('settings/roots/pick', {}),
    pickStorage: () => request('settings/roots/pick?storage=true', {}),
    storage: () => request('settings/storage'),
    moveStorage: (source, path, revision) => request('settings/storage', { source, path, revision }),
    relations: productId => request('products/' + encodeURIComponent(productId) + '/relations'),
    discoverRelations: (body = {}) => request('relations/discover', body),
    admitGuide: (guideId, body = {}) => request('project-guide/admit/' + encodeURIComponent(guideId), body),
    async sync(options, report) {
      let job = await request('tasks/sync', options)
      const id = job.task_id
      while (['queued', 'running'].includes(job.status)) {
        report(job)
        await new Promise(resolve => setTimeout(resolve, 350))
        job = (await request('tasks/status')).sync
        if (job.task_id !== id) throw Error('同步任务已更换，请重新核对。')
      }
      if (job.status !== 'succeeded') throw Error(job.error || '同步失败')
      return job.result
    },
    async scan() {
      emit('task', await request('tasks/scan', { discover: false }))
      await monitor((await request('tasks/status')).scan)
    },
    openFile: (binding_id, rel_path) => request('actions/open-file', { binding_id, rel_path }),
    open: (app, binding_id) => request('actions/open-' + app, { binding_id }),
    openIndexedFolder: key => request('project-guide/open/' + encodeURIComponent(key), {}),
    model: () => request('settings/ai'),
    saveModel: settings => request('settings/ai', settings, 'PUT'),
    setAccess: workspace_access => request('settings/ai/access', { workspace_access }, 'PUT'),
    testModel: settings => request('settings/ai/test', settings),
    listModels: probe => request('settings/ai/models', probe),
    preview: body => request('ai/chat', { ...body, apply: false }),
    async previewStream(body, onDelta, retry = true) {
      const response = await fetch('/api/ai/chat/stream', {
        method: 'POST',
        headers: { 'X-Atlas-Token': token, 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...body, apply: false }),
      })
      if (response.status === 403 && retry) {
        token = (await request('meta')).write_token
        return this.previewStream(body, onDelta, false)
      }
      if (!response.ok) {
        const detail = (await response.json().catch(() => ({}))).detail
        throw Error(typeof detail === 'string' ? detail : '请求失败（' + response.status + '）')
      }
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buf = '', result = null
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buf += decoder.decode(value, { stream: true }).replaceAll('\r\n', '\n')
        let cut
        while ((cut = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, cut)
          buf = buf.slice(cut + 2)
          let event = 'message', data = ''
          for (const line of block.split('\n')) {
            if (line.startsWith('event:')) event = line.slice(6).trim()
            else if (line.startsWith('data:')) data += line.slice(5).trim()
          }
          if (!data) continue
          const parsed = JSON.parse(data)
          if (event === 'delta' && parsed.text) onDelta?.(parsed.text, false)
          else if (event === 'status' && parsed.text) onDelta?.(parsed.text, true)
          else if (event === 'error') throw Error(parsed.detail || '模型请求失败')
          else if (event === 'done') result = parsed
        }
      }
      if (!result) throw Error('模型响应中断')
      return result
    },
    confirm: (body, plan) => request('ai/chat', {
      ...body, apply: true, expected_revision: plan.revision, preview_id: plan.preview_id,
    }),
    undo: async (undo_id, expected_revision = state.snapshot.revision) => {
      const res = await request('undo', { undo_id, expected_revision })
      if (state?.snapshot && res?.revision) state.snapshot.revision = res.revision
      return res
    },
  }
})()
