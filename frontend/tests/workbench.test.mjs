import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { startAtlas } from './server.mjs'
import { chromium } from 'playwright-core'

const sampleCover = fileURLToPath(new URL('../src/shell/assets/pcb-macro.jpg', import.meta.url))

test('workbench writes to disposable V2 Atlas and isolates demo', async t => {
  const server = await startAtlas('writable')
  t.after(server.close)
  const url = server.url + 'workbench-c2/'
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage()
  const errors = []
  p.on('pageerror', e => { errors.push(e.message); console.error(e) })
  p.setDefaultTimeout(7000)
  const $ = s => p.locator(s)
  const product = '#desk [data-key=project__alpha], #desk [data-member=project__alpha]'

  await p.goto(url)
  await p.getByText('从第一个项目开始').waitFor()
  await $('[data-desk=settings]').click()
  await $('[data-op="aiTab:scan"]').click()
  await $('[data-live=scan]').click()

  const row = name => $('[data-candidate=project__' + name + ']')
  await row('alpha').waitFor()
  assert.ok(await row('empty').locator('[data-live=admit]').isDisabled())
  await row('skip').locator('[data-live=ignore]').click()
  await row('skip').waitFor({ state: 'detached' })

  await row('alpha').locator('input').fill('test，local')
  await row('alpha').locator('[data-live=admit]').click()
  await $(product).waitFor()
  await $('[data-op=aiClose]').click()

  // Open product detail, verify files, open-file (allowed & restricted), explorer, vscode
  await $(product).click()
  await $('body.show-detail').waitFor()
  await $('#stage').getByText(/main\.py|PROGRESS\.md/).first().waitFor()
  const progressBtn = $('#stage [data-action^="recent:"]').filter({ hasText: 'PROGRESS.md' })
  if (await progressBtn.count()) {
    const opened = p.waitForResponse(r => r.url().endsWith('open-file'))
    await progressBtn.click()
    assert.equal((await opened).status(), 200)
  }
  const mainBtn = $('#stage [data-action^="recent:"]').filter({ hasText: 'main.py' })
  if (await mainBtn.count()) {
    await mainBtn.click()
    await $('#toast').filter({ hasText: /类型受限/ }).waitFor()
  }
  for (const [act, ep] of [['folder', 'open-explorer'], ['code', 'open-vscode']]) {
    const response = p.waitForResponse(r => r.url().endsWith(ep))
    await $('#stage [data-action=' + act + ']').click()
    assert.equal((await response).status(), 200)
  }

  // Rotate token -> 403 auto-retry -> 200 on rename
  const codes = []
  p.on('response', r => { if (r.url().endsWith('/apply')) codes.push(r.status()) })
  await server.rotate()
  await $('.rename input').fill('Renamed')
  await $('.rename input').blur()
  await $('#toast').filter({ hasText: '已保存名称' }).waitFor()
  assert.deepEqual(codes.slice(-2), [403, 200])

  // Change status to active
  await $('#stage [data-action=status]').click()
  await $('#popup [data-action="state:0"]').click()
  await $('#toast').filter({ hasText: '已更新状态' }).waitFor()

  // Save manual note
  await $('#stage [data-edit=note]').fill('manual')
  await $('#stage [data-edit=note]').blur()
  await $('#toast').filter({ hasText: '已保存笔记' }).waitFor()

  // Upload cover
  await $('#upload').setInputFiles(sampleCover)
  await $('#stage .cover img[src^="/media/"]').waitFor()

  // Reload and verify persistence
  await p.reload()
  await $(product).filter({ hasText: 'Renamed' }).click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), 'manual')
  assert.match(await $('#stage [data-action=status]').innerText(), /进行中/)
  await $('#stage .cover img[src^="/media/"]').waitFor()

  // Close detail and undo cover via Ctrl+Z
  await $('#stage .close').click()
  const undone = p.waitForResponse(r => r.url().endsWith('/api/undo'))
  await p.keyboard.press('Control+z')
  assert.equal((await undone).status(), 200)
  await $('#toast').filter({ hasText: '已撤销上次操作' }).waitFor()
  await $(product).click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage .cover img[src^="/media/"]').count(), 0)

  // Note conflict (409) from another tab
  const other = await browser.newPage()
  await other.goto(url)
  await other.locator(product).click()
  await other.locator('#stage [data-edit=note]').fill('remote')
  await other.locator('#stage [data-edit=note]').blur()
  await other.locator('#toast').filter({ hasText: '已保存笔记' }).waitFor()
  await $('#stage [data-edit=note]').fill('draft')
  await $('#stage [data-edit=note]').blur()
  await $('#toast').filter({ hasText: /版本冲突/ }).waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), 'draft')

  // Demo mode isolation: zero /api/ requests
  const requests = []
  p.on('request', r => { if (r.url().includes('/api/')) requests.push(r.url()) })
  await p.goto(url + '?demo=1')
  await $('#desk .tile').first().click()
  await $('body.show-detail').waitFor()
  assert.deepEqual(requests, [])
  assert.deepEqual(errors, [])
})

test('local model, scoped history, V2 organizer review, conflict and undo', async t => {
  const { createServer } = await import('node:http')
  const calls = []
  const mock = createServer(async (req, res) => {
    let data = ''
    req.setEncoding('utf8')
    for await (const chunk of req) data += chunk
    const { messages } = JSON.parse(data)
    calls.push(messages)
    const ops = [
      { op: 'upsert_product', product: { id: 'org_tools', name: 'Tools', role: 'organizer', member_ids: ['project__alpha'] } },
      { op: 'add_to_desktop', view_id: 'home', product_ids: ['org_tools'] },
    ]
    const content = messages.length === 1
      ? 'OK'
      : '提案\n```json\n' + JSON.stringify({ answer: '建议归类', ops }) + '\n```'
    res.setHeader('Content-Type', 'application/json')
    res.end(JSON.stringify({ choices: [{ message: { content } }] }))
  })
  await new Promise(resolve => mock.listen(0, '127.0.0.1', resolve))
  t.after(() => mock.close())

  const server = await startAtlas('writable')
  t.after(server.close)
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage()
  p.setDefaultTimeout(7000)
  const url = server.url + 'workbench-c2/'
  const $ = s => p.locator(s)
  const alpha = '#desk [data-key=project__alpha], #desk [data-member=project__alpha]'
  const group = '#desk [data-group="org_tools"]'

  await p.goto(url)
  await $('[data-desk=settings]').click()
  await $('[data-op="aiTab:scan"]').click()
  await $('[data-live=scan]').click()
  for (const id of ['alpha', 'skip']) {
    await $('[data-candidate=project__' + id + '] [data-live=admit]').click()
    await $('#desk [data-key=project__' + id + ']').waitFor()
  }

  // Configure model + enable workspace access
  const loadedModel = p.waitForResponse(r => r.url().endsWith('/api/settings/ai') && r.request().method() === 'GET')
  await $('[data-op="aiTab:aiAccess"]').click()
  await loadedModel
  await $('#endpoint').fill('http://127.0.0.1:' + mock.address().port + '/chat')
  await $('#model').fill('mock')
  await $('[data-live=testModel]').click()
  await $('#toast').filter({ hasText: /连接成功/ }).waitFor()
  await $('[data-live=saveModel]').click()
  await $('#toast').filter({ hasText: '模型设置已保存' }).waitFor()
  await $('#workspace-access').check()
  await $('#toast').filter({ hasText: /已开启本机工作区 AI 授权/ }).waitFor()
  await $('[data-op=aiClose]').click()

  // Explicitly authorize project__alpha for AI (admitted projects default to allow_ai=false fail-closed!)
  await $(alpha).click()
  await $('body.show-detail').waitFor()
  await $('#stage [data-action=memory]').click()
  await $('#popup[open]').waitFor()
  const authResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await $('#perm-ai').check()
  assert.equal((await authResp).status(), 200)
  await $('#toast').filter({ hasText: /已开启此项目 AI 授权/ }).waitFor()
  await p.keyboard.press('Escape')
  await $('#stage .close').click()

  // Ask AI -> preview -> cancel -> reload (verify not applied)
  await $('[data-desk=chat]').click()
  async function ask(q) {
    await $('#live-ask').fill(q)
    await $('[data-live=send]').click()
    await $('.atlas-plan').waitFor()
    assert.match(await $('.atlas-plan').innerText(), /Tools/)
  }
  await ask('整理')
  await $('[data-live=cancelAI]').click()
  await p.reload()
  await $(alpha).waitFor()
  assert.equal(await $(group).count(), 0)

  // Resume from history, confirm, reload, undo via AI
  await $('[data-desk=chat]').click()
  await $('[data-op="aiTab:history"]').click()
  await $('.thread-row summary').first().click()
  await $('[data-live=resume]').first().click()
  await ask('继续')
  await $('[data-live=confirmAI]').click()
  await $(group).waitFor()
  await p.reload()
  await $(group).waitFor()

  // Undo AI proposal via chat
  await $('[data-desk=chat]').click()
  await $('#live-ask').fill('撤销')
  await $('[data-live=send]').click()
  await $('[data-live=undoAI]').click()
  await $('#toast').filter({ hasText: '提案已撤销' }).waitFor()
  await $(group).waitFor({ state: 'detached' })

  // Version conflict (409) when confirming stale proposal
  await ask('重试')
  const other = await browser.newPage()
  await other.goto(url)
  await other.locator(alpha).click()
  await other.locator('.rename input').fill('Changed')
  await other.locator('.rename input').blur()
  await other.locator('#toast').filter({ hasText: '已保存名称' }).waitFor()
  await $('[data-live=confirmAI]').click()
  await $('#toast').filter({ hasText: /版本冲突/ }).waitFor()
  assert.equal(await $(group).count(), 0)
})

test('manual details, blank-field non-relation, null status/progress, responsive placement and undo', async t => {
  const server = await startAtlas('grid')
  t.after(server.close)
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage({ viewport: { width: 1280, height: 760 } })
  p.setDefaultTimeout(7000)
  const errors = []
  p.on('pageerror', e => { errors.push(e.message); console.error(e) })
  const $ = s => p.locator(s)
  const tile = id => $('#desk [data-key="' + id + '"]')
  const one = tile('one')

  await p.goto(server.url + 'workbench-c2/')
  await one.waitFor()
  await one.click()
  await $('body.show-detail').waitFor()

  // Null status -> 未设状态, null progress -> empty input, blank fields -> 0 false relations
  assert.match(await $('#stage [data-action=status]').innerText(), /未设状态/)
  assert.equal(await $('#stage .amount input').inputValue(), '')
  assert.equal(await $('#stage .title .meta time').count(), 0)
  assert.equal(await $('#stage [data-action="filter:project"] small').innerText(), '0')
  assert.equal(await $('#stage [data-action="filter:subject"] small').innerText(), '0')
  assert.equal(await $('#stage [data-action="filter:domain"] small').innerText(), '0')
  assert.equal(await $('#stage .well .tile').count(), 0)

  // Set progress to 0% explicitly and verify 0% is preserved vs unknown
  await $('#stage [data-action="percent:0"]').click()
  await $('#toast').filter({ hasText: '已保存进度' }).waitFor()
  await $('#stage [data-edit=next]').fill('review')
  await $('#stage [data-edit=next]').blur()
  await $('#toast').filter({ hasText: '已保存下一步' }).waitFor()

  await p.reload()
  await one.click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage .amount input').inputValue(), '0')
  assert.equal(await $('#stage [data-edit=next]').inputValue(), 'review')

  // Resize via 4x4 matrix (2x2) and verify reload persistence
  const cells = $('#stage .matrix i')
  const c0 = await cells.nth(0).boundingBox()
  const c5 = await cells.nth(5).boundingBox()
  const saved = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await p.mouse.move(c0.x + c0.width / 2, c0.y + c0.height / 2)
  await p.mouse.down()
  await p.mouse.move(c5.x + c5.width / 2, c5.y + c5.height / 2, { steps: 4 })
  await p.mouse.up()
  assert.equal((await saved).status(), 200)
  await $('#stage .close').click()
  await p.reload()
  await $('#desk [data-key=one][style*="span 2"]').waitFor()
  assert.deepEqual(errors, [])
})

test('schedule and static mobile preview use a disposable catalog', async t => {
  const server = await startAtlas('mobile')
  t.after(server.close)
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage()
  p.setDefaultTimeout(8000)
  const $ = s => p.locator(s)

  await p.goto(server.url + 'workbench-c2/')
  await $('#desk [data-key]').first().waitFor()
  await $('[data-desk=settings]').click()
  await $('[data-op="aiTab:scan"]').click()
  await $('[data-live=freq][data-f=weekly]').click()
  await $('[data-f=weekly].on').waitFor()
  await p.reload()
  await $('#desk [data-key]').first().waitFor()
  await $('[data-desk=settings]').click()
  await $('[data-op="aiTab:scan"]').click()
  await $('[data-f=weekly].on').waitFor()

  await $('[data-op="aiTab:sync"]').click()
  await $('[data-live=dry-run]').click()
  await $('#sync-state').filter({ hasText: /预演完成 · 新增 1/ }).waitFor()
  await $('[data-live=build-preview]').click()
  await $('#sync-state').filter({ hasText: /本地构建完成 · 新增 1/ }).waitFor()

  const mobile = await browser.newPage({ viewport: { width: 390, height: 844 } })
  mobile.setDefaultTimeout(5000)
  const urls = []
  mobile.on('request', req => urls.push(req.url()))
  const snapshot = mobile.waitForResponse(r => r.url().endsWith('/preview/data/snapshot.json'))
  await mobile.goto(server.url.slice(0, -1) + await $('a[href="/preview/"]').getAttribute('href'))
  assert.doesNotMatch(await (await snapshot).text(), /Secret item|secret-note|payments|amount_minor|ai_summary/)
  await mobile.getByText('Orchid', { exact: true }).click()
  await mobile.getByText(/下一步 · Water plants/).last().waitFor()
  await mobile.fill('#search', 'orch')
  await mobile.selectOption('#domain', 'Garden')
  await mobile.selectOption('#status', 'active')
  assert.equal(await mobile.locator('summary').count(), 1)
  await mobile.getByText(/67%/).click()
  await mobile.getByText(/下一步 · Water plants/).waitFor()
  assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= 390))
  await mobile.fill('#search', 'Secret item')
  assert.equal(await mobile.locator('summary').count(), 0)
  assert.deepEqual(urls.filter(url => url.includes('/api/')), [])

  await $('[data-live=publish]').click()
  await $('#sync-state').filter({ hasText: /仅本地构建（未配置远端）/ }).waitFor()
})
