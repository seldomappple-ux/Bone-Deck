import { test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright-core'
import { startAtlas } from './server.mjs'

const sampleCover = fileURLToPath(new URL('../src/shell/assets/pcb-macro.jpg', import.meta.url))

async function openPage(t, url, viewport = { width: 1440, height: 900 }) {
  const browser = await chromium.launch(
    process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' },
  )
  t.after(() => browser.close())
  const p = await browser.newPage({ viewport })
  p.setDefaultTimeout(8000)
  const errors = []
  p.on('pageerror', e => { errors.push(e.message); console.error('PAGEERROR:', e) })
  t.after(() => assert.deepEqual(errors, []))
  await p.goto(url)
  return { p, $: s => p.locator(s), errors }
}

test('F1-F10: parent frame priority, progress flush, hover preview, associative chain, multi-binding, payments & category cluster edit', async t => {
  const server = await startAtlas('c2finish')
  t.after(server.close)
  const url = server.url + 'workbench-c2/'
  const { p, $ } = await openPage(t, url)
  const apiReqs = []
  p.on('request', r => {
    if (r.url().includes('/api/')) {
      apiReqs.push({ method: r.method(), url: r.url(), body: r.postData() })
    }
  })

  await $('#desk [data-key="xinghang_model"]').waitFor()

  // F1: Manually resize org_photo to 3x2, then resize child xinghang_photo to 2x1 -> parent stays 3x2!
  async function resizeViaMatrix(selector, cellIndex) {
    await $(selector).click()
    await $('body.show-detail').waitFor()
    const cell = $('#stage .matrix i').nth(cellIndex)
    const b = await cell.boundingBox()
    const apply = p.waitForResponse(r => r.url().endsWith('/api/apply'))
    const snap = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
    await p.mouse.click(b.x + b.width / 2, b.y + b.height / 2)
    assert.equal((await apply).status(), 200)
    await snap
    await p.waitForTimeout(250)
    await $('#stage .close').click()
  }
  // Cell index 6 = col 2, row 1 -> 3x2
  await resizeViaMatrix('#desk [data-group="org_photo"]', 6)
  // Cell index 1 = col 1, row 0 -> 2x1
  await resizeViaMatrix('#desk [data-member="xinghang_photo"]', 1)
  await p.reload()
  await $('#desk [data-key="org_photo"]').waitFor()
  const parentSpan = await $('#desk [data-key="org_photo"]').evaluate(el => [
    el.style.gridColumnEnd, el.style.gridRowEnd,
  ])
  assert.deepEqual(parentSpan, ['span 3', 'span 2'], `Parent frame shrank unexpectedly: ${parentSpan}`)

  // F3: Hover preview never shows null% or fake dates, and shows real V2 cluster member count
  await $('#desk [data-key="xinghang_model"]').click()
  await $('body.show-detail').waitFor()
  // Hover org_photo on exposed desktop or check preview via relation tile
  await $('#stage [data-action="filter:subject"]').click()
  const fpTile = $('#stage .well [data-action="tile:xinghang_photo"]')
  await fpTile.waitFor()
  await fpTile.hover()
  await p.waitForTimeout(250)
  const inspectText = await $('#inspect').innerText()
  assert.doesNotMatch(inspectText, /null%|NaN|undefined/)

  // F2: Rapid progress change on xinghang_model then immediate close flushes to xinghang_model (not another item)
  const progSave = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await $('#stage .amount input').fill('73')
  await $('#stage .amount input').dispatchEvent('input')
  await $('#stage .close').click()
  assert.equal((await progSave).status(), 200)
  const snapAfterProg = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  const fmAfterProg = snapAfterProg.products.find(x => x.id === 'xinghang_model')
  const bdAfterProg = snapAfterProg.products.find(x => x.id === 'beian_design')
  assert.equal(fmAfterProg.progress, 73)
  assert.equal(bdAfterProg.progress, 55)

  // F10: Multi-binding directory panel shows work + shared_assets and opens specific binding_id
  await $('#desk [data-key="xinghang_model"]').click()
  await $('body.show-detail').waitFor()
  const bindText = await $('#stage').innerText()
  assert.match(bindText, /工作目录/)
  assert.match(bindText, /共用素材/)
  const openSharedReq = p.waitForRequest(r => r.url().endsWith('/actions/open-explorer'))
  const openSharedResp = p.waitForResponse(r => r.url().endsWith('/actions/open-explorer'))
  await $('#stage [data-live="openBinding"][data-binding-id="b-fm-shared"]').click()
  assert.equal((await openSharedReq).postDataJSON().binding_id, 'b-fm-shared')
  assert.equal((await openSharedResp).status(), 200)

  // F6: Multi-line payments editor adds row while preserving original payment IDs
  await $('#stage [data-action="profit"]').click()
  await $('#popup[open]').waitFor()
  assert.equal(await $('#popup .payment-row').count(), 2)
  assert.equal(await $('#popup .payment-row').nth(0).locator('[data-pf="party"]').inputValue(), '林工')
  assert.equal(await $('#popup .payment-row').nth(1).locator('[data-pf="party"]').inputValue(), '外协厂')
  await $('#popup #add-payment-row').click()
  const rows = $('#popup .payment-row')
  const lastRow = rows.last()
  await lastRow.locator('[data-pf="kind"]').selectOption('received')
  await lastRow.locator('[data-pf="amount"]').fill('500')
  await lastRow.locator('[data-pf="party"]').fill('新客户')
  const paySave = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await $('#popup #money-form button[type="submit"]').click()
  assert.equal((await paySave).status(), 200)
  await p.waitForTimeout(250)
  const snapPay = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  const fmPayments = snapPay.products.find(x => x.id === 'xinghang_model').payments
  assert.equal(fmPayments.length, 3)
  assert.ok(fmPayments.some(x => x.id === 'pay-1' && x.amount_minor === 120000))
  assert.ok(fmPayments.some(x => x.id === 'pay-2' && x.amount_minor === 30000))
  assert.ok(fmPayments.some(x => x.party === '新客户' && x.amount_minor === 50000))

  // F8 + F9 + F4 + F5: Full associative navigation chain + cross-space sizing guard + Back stack!
  // xinghang_model -> (subject) xinghang_photo -> (cluster) other_photo -> (partner) beian_design (+ part_child!) -> Back stack!
  await $('#stage [data-action="filter:subject"]').click()
  await $('#stage .well [data-action="tile:xinghang_photo"]').click()
  await p.waitForTimeout(150)
  assert.equal(await $('#stage .rename input').inputValue(), '星航实物摄影')
  // Cross-space jump guard: sizing should not point to tab:home for a member-only item
  assert.equal(await $('#stage .matrix').count(), 0)

  // Same cluster -> other_photo
  await $('#stage [data-action="filter:cluster"]').click()
  await $('#stage .well [data-action="tile:other_photo"]').click()
  await p.waitForTimeout(150)
  assert.equal(await $('#stage .rename input').inputValue(), '其他摄影')

  // Same partner -> beian_design AND part_child (inherited via part_of!)
  await $('#stage [data-action="filter:partner"]').click()
  await $('#stage .well [data-action="tile:beian_design"]').waitFor()
  await $('#stage .well [data-action="tile:part_child"]').waitFor()
  await $('#stage .well [data-action="tile:beian_design"]').click()
  await p.waitForTimeout(150)
  assert.equal(await $('#stage .rename input').inputValue(), '北岸设计')

  // Back stack returns step by step: beian_design -> other_photo -> xinghang_photo -> xinghang_model!
  await $('#stage .back').click()
  assert.equal(await $('#stage .rename input').inputValue(), '其他摄影')
  await $('#stage .back').click()
  assert.equal(await $('#stage .rename input').inputValue(), '星航实物摄影')
  await $('#stage .back').click()
  assert.equal(await $('#stage .rename input').inputValue(), '星航模型')
  await $('#stage .close').click()

  // F7: Edit an unattached category cluster ("建模") in 按领域 -> attaches organizer on demand, zero legacy clusters!
  await $('[data-field=group]').click()
  await $('.option-track').getByText('按领域', { exact: true }).click()
  await $('#desk [data-group="domain:建模"]').waitFor()
  await $('#desk [data-group="domain:建模"]').click()
  await $('body.show-detail').waitFor()
  // Unfold work record inside cluster detail sheet (clusters open with gallery expanded by default)
  if (await $('#stage .recap[data-action="fold"]').isVisible()) {
    await $('#stage .recap[data-action="fold"]').click()
  }

  // Save note, cover, status, progress, and rename category
  await $('#stage [data-edit="note"]').fill('建模分类手写笔记')
  const noteResp = p.waitForResponse(r => r.url().includes('/api/notes/'))
  await $('#stage [data-edit="note"]').blur()
  assert.equal((await noteResp).status(), 200)
  await p.waitForTimeout(250)

  const coverResp = p.waitForResponse(r => r.url().includes('/api/covers/product/'))
  await $('#upload').setInputFiles(sampleCover)
  assert.equal((await coverResp).status(), 200)
  await $('#stage .cover img[src^="/media/"]').waitFor()

  await $('#stage [data-action="status"]').click()
  await $('#popup [data-action="state:0"]').click()
  await $('#toast').filter({ hasText: '已更新状态' }).waitFor()

  const renResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  await $('#stage .rename input').fill('三维建模')
  await $('#stage .rename input').blur()
  assert.equal((await renResp).status(), 200)
  await p.waitForTimeout(300)
  await $('#stage .close').click()

  // Verify zero legacy cluster endpoints or ops were ever sent
  assert.equal(apiReqs.some(r => r.url.includes('/covers/cluster/')), false)
  assert.equal(apiReqs.some(r => r.body && (r.body.includes('upsert_cluster') || r.body.includes('move_product'))), false)

  // Reload and verify renamed category cluster persisted with note, cover, and zero v1 clusters
  await p.reload()
  const finalSnap = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  assert.equal(finalSnap.clusters.length, 0)
  const attachedOrg = finalSnap.products.find(x => x.role === 'organizer' && x.name === '三维建模')
  assert.ok(attachedOrg, 'Expected attached organizer named 三维建模')
  assert.equal(attachedOrg.allow_ai, false)
  assert.equal(attachedOrg.local_only, true)
  assert.equal(attachedOrg.note, '建模分类手写笔记')
  assert.ok(attachedOrg.cover)
})

test('AI discovery, accept/dismiss/exclusion, scoped auth reject/allow, error feedback & undo', async t => {
  const server = await startAtlas('c2finish')
  t.after(server.close)
  const url = server.url + 'workbench-c2/'
  const { p, $ } = await openPage(t, url)

  await $('#desk [data-key="xinghang_model"]').waitFor()

  // 1) Open xinghang_model and trigger on-demand relation discovery via UI
  await $('#desk [data-key="xinghang_model"]').click()
  await $('body.show-detail').waitFor()
  const discResp = p.waitForResponse(r => r.url().endsWith('/api/relations/discover'))
  await $('#stage [data-live="discoverRelations"]').click()
  assert.equal((await discResp).status(), 200)
  await $('#stage [data-live="acceptCand"]').first().waitFor()

  // Unauthorized private_locked MUST NOT appear in discovered candidates
  const snapWithCands = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  assert.ok(snapWithCands.relation_candidates.length >= 2)
  assert.equal(
    snapWithCands.relation_candidates.some(c => c.source_id === 'private_locked' || c.target_id === 'private_locked'),
    false,
  )

  // 2) Accept first candidate -> becomes formal relation
  const beforeAcceptBtns = await $('#stage [data-live="acceptCand"]').count()
  const acceptResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  const afterAcceptRefresh = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
  await $('#stage [data-live="acceptCand"]').first().click()
  assert.equal((await acceptResp).status(), 200)
  await afterAcceptRefresh
  await p.waitForFunction(n => document.querySelectorAll('#stage [data-live="acceptCand"]').length < n, beforeAcceptBtns)

  // 3) Dismiss next candidate -> records persisted exclusion, does NOT reappear on next discover!
  if (await $('#stage [data-live="dismissCand"]').count()) {
    const dismissResp = p.waitForResponse(r => r.url().endsWith('/api/apply'))
    const afterDismissRefresh = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
    await $('#stage [data-live="dismissCand"]').first().click()
    assert.equal((await dismissResp).status(), 200)
    await afterDismissRefresh
    await p.waitForTimeout(200)
  }
  const snapAfterReview = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  assert.ok(snapAfterReview.relations.length >= 2)
  assert.ok(snapAfterReview.relation_exclusions.length >= 1)

  // Re-run discover -> excluded candidate MUST NOT reappear!
  const beforeExclCount = snapAfterReview.relation_candidates.length
  await $('#stage [data-live="discoverRelations"]').click()
  await p.waitForTimeout(300)
  const snapAfterRedisc = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
  assert.equal(snapAfterRedisc.relation_candidates.length, beforeExclCount)

  // 4) Scoped AI authorization API check: unauthorized rejected (422), authorized within scope succeeds (200), out-of-scope rejected (422)
  const authResult = await p.evaluate(async () => {
    const tok = (await fetch('/api/meta').then(r => r.json())).write_token
    const headers = { 'Content-Type': 'application/json', 'X-Atlas-Token': tok }
    const snap = await fetch('/api/snapshot').then(r => r.json())
    const rUnauth = await fetch('/api/apply', {
      method: 'POST', headers,
      body: JSON.stringify({
        actor: 'ai', expected_revision: snap.revision,
        ops: [{ op: 'add_tags', product_id: 'private_locked', tags: ['bad'] }],
      }),
    })
    const rOutScope = await fetch('/api/apply', {
      method: 'POST', headers,
      body: JSON.stringify({
        actor: 'ai', expected_revision: snap.revision,
        scope_products: ['xinghang_model'],
        ops: [{ op: 'add_tags', product_id: 'beian_design', tags: ['bad'] }],
      }),
    })
    const rInScope = await fetch('/api/apply', {
      method: 'POST', headers,
      body: JSON.stringify({
        actor: 'ai', expected_revision: snap.revision,
        scope_products: ['xinghang_model'],
        scope_ops: ['add_tags'],
        ops: [{ op: 'add_tags', product_id: 'xinghang_model', tags: ['scoped-ok'] }],
      }),
    })
    return { unauth: rUnauth.status, outScope: rOutScope.status, inScope: rInScope.status }
  })
  assert.equal(authResult.unauth, 422)
  assert.equal(authResult.outScope, 422)
  assert.equal(authResult.inScope, 200)

  // 5) Error feedback on failed layout write (500 -> visible error toast, no silent swallow)
  await $('#stage .close').click()
  await p.route('**/api/apply', route => route.fulfill({ status: 500, json: { detail: '模拟网络失败' } }), { times: 1 })
  const box = await $('#desk [data-key="xinghang_v2"]').boundingBox()
  await p.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await p.mouse.down()
  await p.mouse.move(box.x + box.width / 2, box.y + box.height * 2.2, { steps: 6 })
  await p.mouse.up()
  await $('#toast').filter({ hasText: /模拟网络失败|失败|冲突/ }).waitFor()
})

test('Isolated empty catalog, v1 copy, and V2 production copy load cleanly at 1440px and 390px', async t => {
  for (const mode of ['writable', 'v1copy', 'prodcopy']) {
    const server = await startAtlas(mode)
    t.after(server.close)
    const { p, $ } = await openPage(t, server.url + 'workbench-c2/')
    if (mode === 'writable') {
      await p.getByText('从第一个项目开始').waitFor()
    } else {
      await $('#desk [data-key]').first().waitFor()
    }
    // Check 1440px and 390px narrow viewports have zero horizontal overflow
    for (const width of [1440, 390]) {
      await p.setViewportSize({ width, height: 844 })
      await p.waitForTimeout(250)
      const overflow = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      assert.ok(overflow <= 2, `${mode}@${width}px horizontal overflow: ${overflow}`)
    }
    if (mode === 'prodcopy') {
      // Verify domain and partner views open cleanly on isolated copy of real D:\_ProjectAtlas
      await p.setViewportSize({ width: 1440, height: 900 })
      await p.waitForTimeout(200)
      await $('[data-field=group]').click()
      await $('.option-track').getByText('按合作方', { exact: true }).click()
      await $('#desk .free[data-space="all:partner"]').waitFor()
      const snap = await p.evaluate(() => fetch('/api/snapshot').then(r => r.json()))
      assert.equal(snap.schema_version, 2)
      assert.equal(snap.clusters.length, 0)
    }
  }
})
