import { test } from 'node:test'
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'
import { startAtlas } from './server.mjs'

test('v2 workbench: 4 placements, local resize, empty container, corner expand/collapse, undo, narrow & demo', async t => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage({ viewport: { width: 1280, height: 800 } })
  p.setDefaultTimeout(7000)
  const errors = []
  p.on('pageerror', e => { errors.push(e.message); console.error(e) })
  const $ = s => p.locator(s)
  const url = server.url + 'workbench-c2/'

  await p.goto(url)
  await $('#desk [data-space="tab:home"][data-key="a"]').waitFor()
  await $('#desk [data-space="inside:group-a"][data-member="p"]').waitFor()
  await $('#desk [data-space="tab:home"][data-key="group-b"]').waitFor()

  // Verify migrated notes & null status on group-a ("摄影") and 0% progress on p ("外壳建模")
  await $('#desk [data-group="group-a"]').click()
  await $('body.show-detail').waitFor()
  assert.match(await $('#stage [data-action=status]').innerText(), /未设状态/)
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '保留手写笔记')

  // Resize cluster group-a to 3x3 and verify: (1) zero overlap with neighboring tiles after refresh & reload,
  // (2) inner 1x1 tile stays square (width ≈ height).
  const gCells = $('#stage .matrix i')
  const gc0 = await gCells.nth(0).boundingBox()
  const gc10 = await gCells.nth(10).boundingBox() // col 2, row 2 -> 3x3
  const gResizeResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  const gRefreshResp = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
  await p.mouse.move(gc0.x + gc0.width / 2, gc0.y + gc0.height / 2)
  await p.mouse.down()
  await p.mouse.move(gc10.x + gc10.width / 2, gc10.y + gc10.height / 2, { steps: 4 })
  await p.mouse.up()
  assert.equal((await gResizeResp).status(), 200)
  await gRefreshResp
  await $('#stage .close').click()
  await p.reload()
  await $('#desk [data-space="tab:home"][data-key="group-a"]').waitFor()
  const topBoxes = await $('#desk .free > [data-key]').evaluateAll(els =>
    els.map(el => ({ key: el.dataset.key, ...el.getBoundingClientRect().toJSON() }))
  )
  for (let i = 0; i < topBoxes.length; i++) {
    for (let j = i + 1; j < topBoxes.length; j++) {
      const a = topBoxes[i], b = topBoxes[j]
      const overlap = a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1
      assert.equal(overlap, false, `Overlap detected between ${a.key} and ${b.key}`)
    }
  }
  const innerBox = await $('#desk [data-space="inside:group-a"][data-member="p"]').boundingBox()
  assert.ok(Math.abs(innerBox.width - innerBox.height) <= 2, `Inner tile should be square: ${innerBox.width}x${innerBox.height}`)
  // Undo cluster resize so subsequent assertions use original coordinates
  const undoResize = p.waitForResponse(r => r.url().endsWith('/api/undo'))
  const afterUndoResize = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
  await p.keyboard.press('Control+z')
  assert.equal((await undoResize).status(), 200)
  await afterUndoResize

  await $('#desk [data-space="tab:home"][data-key="a"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '绕线器原项目笔记')
  await $('#stage .close').click()

  await $('#desk [data-space="inside:group-a"][data-member="p"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage .amount input').inputValue(), '0')
  await $('#stage .close').click()

  // Create Tab二 and drag p from inside:group-a to Tab二, then copy p to tab:home & inside:group-b
  await $('#desk [data-live=newTab]').click()
  await $('#desk [aria-pressed=true]').filter({ hasText: 'Tab二' }).waitFor()
  await $('#desk .desk-status button').filter({ hasText: '主桌面' }).click()
  await $('#desk [data-space="inside:group-a"][data-member="p"]').waitFor()

  // Drag p onto Tab二 button (hover >= 400ms to preview Tab二, then drop) -> adds p to Tab二 while keeping p in inside:group-a
  const addTabResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  const pSrcBox = await $('#desk [data-space="inside:group-a"][data-member="p"]').boundingBox()
  const tab2Box = await $('#desk .desk-status button').filter({ hasText: 'Tab二' }).boundingBox()
  await p.mouse.move(pSrcBox.x + pSrcBox.width / 2, pSrcBox.y + pSrcBox.height / 2)
  await p.mouse.down()
  await p.mouse.move(tab2Box.x + tab2Box.width / 2, tab2Box.y + tab2Box.height / 2, { steps: 6 })
  await p.waitForTimeout(520)
  await $('.tab-preview .free').waitFor()
  await p.mouse.move(pSrcBox.x + 80, pSrcBox.y + 80, { steps: 4 })
  await p.mouse.up()
  assert.equal((await addTabResp).status(), 200)
  await p.waitForTimeout(350)

  // Switch to Tab二, resize p to 3x2 locally, and verify Tab一 size is unaffected!
  await $('#desk .desk-status button').filter({ hasText: 'Tab二' }).click()
  await $('#desk [data-space="tab:Tab二"], #desk [data-key="p"]').first().waitFor()
  await $('#desk [data-key="p"]').click()
  await $('body.show-detail').waitFor()
  const cells = $('#stage .matrix i')
  const c0 = await cells.nth(0).boundingBox()
  const c6 = await cells.nth(6).boundingBox() // col 2 (0-indexed), row 1 -> 3x2
  const resizeResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  const refreshed = p.waitForResponse(r => r.url().endsWith('/api/categories/partner'))
  await p.mouse.move(c0.x + c0.width / 2, c0.y + c0.height / 2)
  await p.mouse.down()
  await p.mouse.move(c6.x + c6.width / 2, c6.y + c6.height / 2, { steps: 4 })
  await p.mouse.up()
  assert.equal((await resizeResp).status(), 200)
  await refreshed

  // Edit p's note in Tab二 -> verify shared across placements
  await $('#stage [data-edit=note]').fill('四处共享笔记')
  await $('#stage [data-edit=note]').blur()
  await $('#toast').filter({ hasText: '已保存笔记' }).waitFor()
  await $('#stage .close').click()
  await $('#desk [data-key="p"][style*="span 3"]').waitFor()

  // Switch back to 主桌面: p inside group-a still has 1x1 size and sees the shared note!
  await $('#desk .desk-status button').filter({ hasText: '主桌面' }).click()
  await $('#desk [data-space="inside:group-a"][data-member="p"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '四处共享笔记')
  assert.equal(await $('#stage .sizing output').innerText(), '1 × 1')
  await $('#stage .close').click()

  // Toggle hide_empty_groups OFF so dragging p out keeps group-a visible as an empty organizer
  await $('[data-desk=settings]').click()
  const emptyToggle = $('[data-pref=empty]')
  if (await emptyToggle.getAttribute('aria-pressed') === 'true') {
    const prefSaved = p.waitForResponse(r => r.url().endsWith('/settings/desktop') && r.request().method() === 'PUT')
    await emptyToggle.click()
    assert.equal((await prefSaved).status(), 200)
  }
  await p.keyboard.press('Escape')

  // Drag p OUT of inside:group-a onto empty desktop cell -> group-a stays as empty organizer (NOT deleted!)
  const pNode = $('#desk [data-space="inside:group-a"][data-member="p"]')
  const grid = $('#desk .free')
  const pb = await pNode.boundingBox()
  const gb = await grid.boundingBox()
  const dragOutResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await p.mouse.move(pb.x + pb.width / 2, pb.y + pb.height / 2)
  await p.mouse.down()
  await p.mouse.move(gb.x + gb.width - 60, gb.y + 80, { steps: 10 })
  await p.mouse.up()
  assert.equal((await dragOutResp).status(), 200)
  await p.waitForTimeout(350)

  // Reload and assert empty organizer group-a still exists with its note & null status
  await p.reload()
  await $('#desk [data-space="tab:home"][data-key="group-a"]').waitFor()
  assert.equal(await $('#desk [data-space="inside:group-a"] [data-member]').count(), 0)
  await $('#desk [data-group="group-a"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '保留手写笔记')
  assert.match(await $('#stage [data-action=status]').innerText(), /未设状态/)
  await $('#stage .close').click()

  // Undo via Ctrl+Z -> restores p back inside group-a!
  const undoResp = p.waitForResponse(r => r.url().endsWith('/api/undo'))
  await p.keyboard.press('Control+z')
  assert.equal((await undoResp).status(), 200)
  await $('#desk [data-space="inside:group-a"][data-member="p"]').waitFor()

  // Drag v2 onto a's top-left corner ("放入内部") -> expands work product a into a container WITHOUT writing part_of!
  const v2Node = $('#desk [data-space="tab:home"][data-key="v2"]')
  const aNode = $('#desk [data-space="tab:home"][data-key="a"]')
  const v2b = await v2Node.boundingBox()
  const ab = await aNode.boundingBox()
  const cornerReq = p.waitForRequest(r => r.url().endsWith('/api/apply'))
  const cornerResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await p.mouse.move(v2b.x + v2b.width / 2, v2b.y + v2b.height / 2)
  await p.mouse.down()
  await p.mouse.move(ab.x + ab.width / 2, ab.y + ab.height / 2, { steps: 5 })
  await p.waitForTimeout(520)
  await p.mouse.move(ab.x + 14, ab.y + 14, { steps: 4 })
  await p.waitForTimeout(100)
  await p.mouse.up()
  const sentOps = (await cornerReq).postDataJSON().ops
  assert.equal((await cornerResp).status(), 200)
  assert.equal(sentOps.some(o => o.op === 'add_relation' || o.op === 'move_product'), false)
  assert.equal(sentOps.some(o => o.op === 'add_member' && o.container_id === 'a' && o.product_id === 'v2'), true)

  // Reload: a is now an expanded container with v2 inside, and a's note is intact
  await p.reload()
  await $('#desk [data-space="inside:a"][data-member="v2"]').waitFor()
  await $('#desk [data-group="a"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '绕线器原项目笔记')
  await $('#stage .close').click()

  // Drag v2 back out of inside:a onto desktop -> a collapses back to ordinary tile
  const v2In = $('#desk [data-space="inside:a"][data-member="v2"]')
  const v2ib = await v2In.boundingBox()
  const gb2 = await $('#desk .free').boundingBox()
  const collapseResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await p.mouse.move(v2ib.x + v2ib.width / 2, v2ib.y + v2ib.height / 2)
  await p.mouse.down()
  await p.mouse.move(gb2.x + gb2.width - 60, gb2.y + 80, { steps: 10 })
  await p.mouse.up()
  assert.equal((await collapseResp).status(), 200)
  await p.reload()
  await $('#desk [data-space="tab:home"][data-key="a"]').waitFor()
  assert.equal(await $('#desk [data-space="inside:a"]').count(), 0)

  // Verify formal relations in snapshot were NEVER altered (still 2: p part_of a, v2 evolved_from a)
  const snap = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  assert.equal(snap.relations.length, 2)
  assert.deepEqual(
    snap.relations.map(r => [r.type, r.source_id, r.target_id]),
    [['part_of', 'p', 'a'], ['evolved_from', 'v2', 'a']]
  )

  // Narrow viewport (390px) check: renders without horizontal overflow or errors
  await p.setViewportSize({ width: 390, height: 844 })
  await p.waitForTimeout(300)
  assert.ok(await p.evaluate(() => document.documentElement.scrollWidth <= 390))

  // Demo mode uses same gesture engine with zero /api/ requests
  const apiCalls = []
  p.on('request', r => { if (r.url().includes('/api/')) apiCalls.push(r.url()) })
  await p.goto(url + '?demo=1')
  await $('#desk .free [data-key]').first().waitFor()
  assert.deepEqual(apiCalls, [])
  assert.deepEqual(errors, [])
})
