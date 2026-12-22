import { test } from 'node:test'
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'
import { startAtlas } from './server.mjs'

test('M3 cleared partners stay cleared & M4 shared directory disk_bytes deduplicates in workbench header', async t => {
  const server = await startAtlas('m3m4')
  t.after(server.close)
  const browser = await chromium.launch(process.env.CHROME_PATH
    ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' })
  t.after(() => browser.close())
  const p = await browser.newPage({ viewport: { width: 1280, height: 800 } })
  p.setDefaultTimeout(7000)
  const errors = []
  p.on('pageerror', e => { errors.push(e.message); console.error(e) })
  const $ = s => p.locator(s)

  await p.goto(server.url + 'workbench-c2/')
  await $('#desk [data-key="shared_a"]').waitFor()

  // M4: Two products share a 1 MiB directory -> header storage must show 1 MB (NOT 2 MB)!
  await $('#dashboard .dashboard').waitFor()
  const headerText = await $('#dashboard .dashboard').innerText()
  assert.match(headerText, /1(\.0)?\s*MB/i, `Expected deduplicated 1 MB in header, got: ${headerText}`)
  assert.doesNotMatch(headerText, /2(\.0)?\s*MB/i, `Header double-counted shared directory: ${headerText}`)

  // M3: Switch to 按合作方 -> "Former" MUST NOT appear because cleared.partners is explicitly []!
  await $('[data-field=group]').click()
  await $('.option-track').getByText('按合作方', { exact: true }).click()
  await $('#desk .free[data-space="all:partner"]').waitFor()
  assert.equal(await $('#desk .desk-status').getByRole('button', { name: 'Former', exact: true }).count(), 0)
  assert.equal(await $('#desk [data-group="partner:Former"]').count(), 0)

  // Switch to 林工 free desktop and resize shared_a locally -> card:partner:林工 stays independent!
  await $('#desk .desk-status').getByRole('button', { name: '林工', exact: true }).click()
  await $('#desk .free[data-space="partner:林工"]').waitFor()
  await $('#desk [data-space="partner:林工"][data-key="shared_a"]').click()
  await $('body.show-detail').waitFor()
  const cells = $('#stage .matrix i')
  const c0 = await cells.nth(0).boundingBox()
  const c5 = await cells.nth(5).boundingBox()
  const saved = p.waitForResponse(r => r.url().endsWith('/api/apply'))
  const refreshed = p.waitForResponse(r => r.url().endsWith('/api/snapshot'))
  await p.mouse.move(c0.x + c0.width / 2, c0.y + c0.height / 2)
  await p.mouse.down()
  await p.mouse.move(c5.x + c5.width / 2, c5.y + c5.height / 2, { steps: 4 })
  await p.mouse.up()
  assert.equal((await saved).status(), 200)
  await refreshed
  await $('#stage .close').click()
  await $('#desk [data-space="partner:林工"][data-key="shared_a"][style*="span 2"]').waitFor()

  // Switch back to 全部合作方 -> inside card:partner:林工, shared_a is still 1x1!
  await $('#desk .desk-status').getByRole('button', { name: '全部合作方', exact: true }).click()
  await $('#desk [data-space="card:partner:林工"][data-member="shared_a"]').click()
  await $('body.show-detail').waitFor()
  assert.equal(await $('#stage .sizing output').innerText(), '1 × 1')
  assert.deepEqual(errors, [])
})
