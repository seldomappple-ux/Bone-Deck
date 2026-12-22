import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { chromium } from 'playwright-core'
import { startAtlas } from './server.mjs'
let preview = process.env.C2_PREVIEW || ''
let previewServer = null
before(async () => {
  if (!preview) {
    previewServer = await startAtlas('bigdesk')
    preview = previewServer.url + 'workbench-c2/'
  }
})
after(async () => {
  if (previewServer) await previewServer.close()
})
async function setup(t, url) {
  const browser = await chromium.launch(
    process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: 'chrome' },
  )
  t.after(() => browser.close())
  const p = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  p.setDefaultTimeout(5000)
  const errors = [],
    requests = []
  p.on('pageerror', (e) => {
    console.error(e)
    errors.push(e.message)
  })
  p.on('request', (r) => {
    if (r.url().includes('/api/')) requests.push(r)
  })
  t.after(() => assert.deepEqual(errors, []))
  const $ = (s) => p.locator(s)
  const ready = () => $('.free > [data-key]').first().waitFor()
  await p.goto(url)
  await ready()
  async function drag(selector, dx, dy = 0) {
    const b = await $(selector).boundingBox()
    const original = await $(selector).evaluate(
      (n) => (n.closest('.group-label')?.parentElement ?? n).getBoundingClientRect().width,
    )
    const x = b.x + b.width / 2,
      y = b.y + b.height / 2
    await p.mouse.move(x, y)
    await p.mouse.down()
    await p.mouse.move(x + dx, y + dy, { steps: 5 })
    await p.waitForTimeout(330)
    assert.equal(await $('.lifted').count(), 1)
    assert.ok(Math.abs((await $('.lifted').boundingBox()).width / original - 1.045) < 0.02)
  }
  async function write(action, endpoint = 'apply') {
    const response = p.waitForResponse((r) => r.url().endsWith('/api/' + endpoint))
    const refresh = p.waitForResponse((r) => r.url().endsWith('/api/snapshot'))
    await action()
    const r = await response
    assert.equal(r.status(), 200, await r.text())
    await refresh
    await p.waitForTimeout(410)
  }
  const reload = async () => {
    await p.reload()
    await ready()
  }
  const layout = () =>
    $('.free>[data-key]').evaluateAll((els) =>
      els.map((n) => [n.dataset.key, n.style.gridColumn, n.style.gridRow]),
    )
  return { p, $, drag, requests, write, reload, layout }
}
test('Sorted tab promotes the latest member and its group without changing manual positions', async (t) => {
  const { p, $, requests, reload, layout } = await setup(t, preview)
  const initial = await layout()
  const group = $('.free .cluster[aria-label="摄影"]')
  const id = await group.getAttribute('data-key')
  const latest = await group.locator('[data-member]').last().getAttribute('data-member')
  await p.route('**/api/snapshot', async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.products.find(x => x.id === latest).latest_activity = { date: '2099-01-01', source: 'test' }
    await route.fulfill({ response, json })
  })
  await reload()
  const sort = async label => {
    await $('[data-field=sort]').click()
    await $('.option-track').getByText(label, { exact: true }).click()
  }
  await sort('最近更新')
  const first = $('.compact > [data-key]').first()
  assert.equal(await first.getAttribute('data-key'), id)
  assert.equal(await first.locator('[data-member]').first().getAttribute('data-member'), latest)
  await sort('名称顺序')
  assert.equal(await $('.compact .cluster[aria-label="摄影"] [data-member]').count(), 76)
  await sort('默认排列')
  assert.deepEqual(await layout(), initial)
  await sort('最近更新')
  await $('[data-desk=settings]').click()
  await $('[data-pref=groups]').click()
  assert.equal(await first.getAttribute('data-key'), latest)
  await reload()
  await sort('最近更新')
  assert.equal(await $('.compact .cluster').count(), 0)
  assert.ok(!requests.some(r => r.url().endsWith('/apply')))
})

test('C2 v2case atomic reorder, refresh, undo and extract', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, drag, write, requests, reload, layout } = await setup(t, server.url + 'workbench-c2/')
  const initial = await layout()
  const count = await $('#desk').getAttribute('data-renders')
  await drag('[data-key="a"]', 755, 60)
  assert.equal(await $('#desk').getAttribute('data-renders'), count)
  assert.ok(
    (await $('.flowing:not(.lifted)').evaluateAll(
      (els) => els.filter((n) => n.style.transform.includes('-')).length,
    )) >= 2,
  )
  await write(() => p.mouse.up())
  assert.equal(requests.filter((r) => r.url().endsWith('/apply')).length, 1)
  const moved = await layout()
  assert.notDeepEqual(moved, initial)
  await reload()
  assert.deepEqual(await layout(), moved)
  await write(() => p.keyboard.press('Control+z'), 'undo')
  assert.deepEqual(await layout(), initial)
  await drag('[data-group="group-a"]', 580)
  await write(() => p.mouse.up())
  const groups = await layout()
  assert.notDeepEqual(groups, initial)
  await reload()
  assert.deepEqual(await layout(), groups)
  await write(() => p.keyboard.press('Control+z'), 'undo')
  const member = '[data-member="p"]'
  const start = requests.length
  await drag(member, 12)
  await p.mouse.up()
  await p.waitForTimeout(350)
  assert.equal(requests.length, start)
  await drag(member, 620)
  await write(() => p.mouse.up())
  await reload()
  await $('[data-key="p"]').waitFor()
  assert.equal(await $(member).count(), 0)
  assert.equal(await $('[data-group="group-a"]').count(), 0)
  await write(() => p.keyboard.press('Control+z'), 'undo')
  await $(member).waitFor()
  await $('[data-group="group-a"]').click()
  assert.match(await $('#stage [data-action=status]').innerText(), /未设状态/)
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '保留手写笔记')
  await $('#stage .close').click()
})
test('C2 extraction refits a locked cluster to its remaining wide or tall member', async (t) => {
  const { p, $, drag, reload, requests } = await setup(t, preview + '?demo=1')
  for (const [out, width, height] of [
    ['4', 2, 1],
    ['1', 1, 2],
  ]) {
    await p.evaluate(() => {
      layout.spaces['inside:g1'] = ['1', '4']
      layout.sizes['inside:g1::1'] = [2, 1]
      layout.sizes['inside:g1::4'] = [1, 2]
      layout.sizes['tab:home::g1'] = [2, 3]
      saveLayout()
    })
    await reload()
    const frame = () =>
      $('[data-key="g1"]').evaluate((n) => [
        Number(n.style.gridColumnEnd.split(' ')[1]),
        Number(n.style.gridRowEnd.split(' ')[1]),
      ])
    await drag('[data-member="' + out + '"]', 650)
    assert.deepEqual(await frame(), [2, 3])
    await p.mouse.up()
    assert.deepEqual(await frame(), [width, height])
    await reload()
    assert.deepEqual(await frame(), [width, height])
    await p.keyboard.press('Control+z')
    assert.deepEqual(await frame(), [2, 3])
  }
  assert.equal(requests.length, 0)
})
test('C2 demo uses no API', async (t) => {
  const { p, requests, drag, layout, reload } = await setup(t, preview + '?demo=1')
  const orig = await layout()
  await drag('[data-key="0"]', 730, -145)
  await p.mouse.up()
  const moved = await layout()
  assert.notDeepEqual(moved, orig)
  await reload()
  assert.deepEqual(await layout(), moved)
  await p.keyboard.press('Control+z')
  assert.deepEqual(await layout(), orig)
  assert.equal(requests.length, 0)
})
test('C2 photography, scroll, details, zero-request Esc', async (t) => {
  const { p, $, requests, drag, reload, layout } = await setup(t, preview)
  const initial = await layout(),
    count = requests.length
  // The live preview contains intentional spaces and resizable cards. Find a contiguous run.
  const start = await $('.free > [data-key]').evaluateAll((els) =>
    els.findIndex((n, i) => {
      const slot = (el) => 8 * (Number(el.style.gridRowStart) - 1) + Number(el.style.gridColumnStart)
      return (
        i + 10 < els.length &&
        n.matches('.tile') &&
        els
          .slice(i, i + 11)
          .every(
            (m, j) =>
              m.style.gridColumnEnd === 'span 1' &&
              m.style.gridRowEnd === 'span 1' &&
              slot(m) === slot(n) + j,
          )
      )
    }),
  )
  assert.ok(start >= 0)
  const selector = '.free > [data-key]:nth-child(' + (start + 1) + ')'
  await $(selector).evaluate((n) => n.scrollIntoView({ block: 'center' }))
  await p.waitForTimeout(150)
  const initialScroll = await $('#desk').evaluate((n) => n.scrollTop)
  const positions = () =>
    $('.free > [data-key]').evaluateAll(
      (els, start) =>
        els.slice(start, start + 11).map((n) => {
          const { x, y } = n.getBoundingClientRect()
          return [x, y]
        }),
      start,
    )
  const before = await positions()
  const renders = await $('#desk').getAttribute('data-renders')
  await drag(selector, before[10][0] - before[0][0], before[10][1] - before[0][1] + 60)
  const shifted = await positions()
  for (let i = 1; i <= 10; i++) {
    assert.ok(
      Math.abs(shifted[i][0] - before[i - 1][0]) < 2 && Math.abs(shifted[i][1] - before[i - 1][1]) < 2,
      'cascade ' + i,
    )
  }
  assert.equal(await $('#desk').getAttribute('data-renders'), renders)
  await p.mouse.move(630, 892)
  await p.waitForTimeout(240)
  assert.ok((await $('#desk').evaluate((n) => n.scrollTop)) > initialScroll)
  await p.keyboard.press('Escape')
  await p.mouse.up()
  await p.waitForTimeout(350)
  assert.equal(count, requests.length)
  assert.deepEqual(await layout(), initial)
  const photo = '.cluster[aria-label="摄影"]',
    inner = $(photo + ' .inside')
  for (const width of [1440, 390]) {
    await p.setViewportSize({ width, height: 900 })
    await p.waitForTimeout(320)
    assert.equal(await $(photo + ' [data-member]').count(), 76)
    const geom = await inner.evaluate((el) => {
      const r = el.firstElementChild.getBoundingClientRect()
      return [
        r.width,
        r.height,
        el.clientWidth,
        el.scrollWidth,
        el.clientHeight,
        parseInt(el.style.getPropertyValue('--ir')),
        parseFloat(getComputedStyle(el).rowGap),
      ]
    })
    console.log(width, geom)
    const [w, h, cw, sw, ch, rows, gap] = geom
    assert.ok(Math.abs(w - h) < 1 && sw === cw && rows * h + (rows - 1) * gap <= ch)
    assert.equal(await inner.evaluate((n) => n.scrollTop), 0)
    await inner.evaluate((n) => (n.scrollTop = 190))
    await p.waitForTimeout(130)
    const label = $(photo + ' [data-group]')
    await label.scrollIntoViewIfNeeded()
    const y = await $('#desk').evaluate((n) => n.getBoundingClientRect().top)
    await label.click()
    await $('body.show-detail').waitFor()
    assert.equal(await $('#desk').evaluate((n) => n.getBoundingClientRect().top), y)
    assert.ok(await $('#dashboard').isVisible())
    assert.equal((await $('#stage').boundingBox()).y, (await $('#dashboard').boundingBox()).y)
    if (width === 1440) {
      const tiles = $('#stage .well .tile')
      await tiles.first().hover()
      const title = await $('#inspect h2').innerText()
      await tiles.nth(1).hover()
      assert.notEqual(await $('#inspect h2').innerText(), title)
      assert.ok(
        await $('#inspect').evaluate((el) =>
          el.getAnimations({ subtree: true }).some((a) => a.animationName === 'enterPeek'),
        ),
      )
    }
    await $('#stage .close').click()
    assert.equal(await inner.evaluate((n) => n.scrollTop), 190)
    await reload()
    assert.equal(await inner.evaluate((n) => n.scrollTop), 190)
  }
  assert.ok(!requests.some((r) => r.url().endsWith('/apply')))
})

test('C2 background hover follows the exposed desktop and dashboard', async (t) => {
  const { p, $ } = await setup(t, preview)
  const right = $('.free > [data-key]').nth(7)
  const box = await right.boundingBox()
  const title = await right.locator('b').first().innerText()
  await $('.free > [data-key]').first().click()
  await $('body.show-detail').waitFor()
  await p.waitForTimeout(320)
  await p.mouse.move(box.x + box.width - 12, box.y + box.height / 2)
  await p.waitForTimeout(350)
  assert.equal(await $('#inspect h2').innerText(), title)
  assert.equal(
    await $('#dashboard').evaluate((el) => el.shadowRoot.querySelector('.preview h2')?.innerText),
    title,
  )
})

test('Sorted tab resizes the group and its member without saving sorted order', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, requests, write, reload, layout } = await setup(t, server.url + 'workbench-c2/')
  const keys = async () => (await layout()).map(row => row[0])
  const initial = await keys()
  async function adjust(sort, selector, index, space, id) {
    await $('[data-field=sort]').click()
    await $('.option-track').getByText(sort, { exact: true }).click()
    await $('.compact ' + selector).click()
    const box = await $('#stage .matrix i').nth(index).boundingBox()
    await write(() => p.mouse.click(box.x + box.width / 2, box.y + box.height / 2))
    const ops = requests.filter(r => r.url().endsWith('/apply')).at(-1).postDataJSON().ops
    assert.ok(ops.some(({layout: l}) => l?.section === '' && l.space_id === space &&
      l.product_id === id && l.width === index % 4 + 1 && l.height === Math.floor(index / 4) + 1))
    await $('#stage .close').click()
    await $('.compact').first().waitFor()
    await reload()
    assert.deepEqual(await keys(), initial)
  }
  await adjust('最近更新', '[data-group="group-a"]', 6, 'tab:home', 'group-a')
  assert.match(await $('[data-key="group-a"]').evaluate(el => el.style.gridColumn), /span 3/)
  await adjust('名称顺序', '[data-member="p"]', 5, 'inside:group-a', 'p')
  assert.match(await $('[data-member="p"]').evaluate(el => el.style.gridColumn), /span 2/)
})

test('C2 linked sizing and clamped rendering', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, requests, write, reload } = await setup(t, server.url + 'workbench-c2/')
  const parent = '[data-group="group-a"]',
    child = '[data-member="p"]'
  async function resize(selector, index) {
    await $(selector).click()
    const b = await $('#stage .matrix i').nth(index).boundingBox()
    await write(() => p.mouse.click(b.x + b.width / 2, b.y + b.height / 2))
    await $('#stage .close').click()
    return requests
      .filter((r) => r.url().endsWith('/apply'))
      .at(-1)
      .postDataJSON()
      .ops.map((o) => o.layout)
  }
  const locked = await resize(parent, 0)
  assert.ok(
    locked.some((l) => l.product_id === 'group-a' && l.section === '' && l.width === 1 && l.height === 1),
  )
  const linked = await resize(child, 5)
  assert.ok(
    linked.some(
      (l) => l.space_id === 'inside:group-a' && l.section === '' && l.width === 2 && l.height === 2,
    ),
  )
  assert.ok(linked.every((l) => l.product_id !== 'group-a' || (l.width === null && l.height === null)))
  await reload()
  assert.match(await $('[data-key="group-a"]').evaluate((el) => el.style.gridColumn), /span 2/)
  await resize(parent, 0)
  await reload()
  assert.equal(
    await $(child).evaluate(
      (el) =>
        el.parentNode.clientWidth === el.parentNode.scrollWidth && el.style.gridColumn.includes('span 1'),
    ),
    true,
  )
  await $(child).click()
  assert.match(await $('.sizing output').innerText(), /2\s*×\s*2/)
})
test('C2 native swipe and long press on touch', async (t) => {
  const { p, $, requests } = await setup(t, preview + '?demo=1')
  await p.setViewportSize({ width: 390, height: 520 })
  await p.waitForTimeout(350)
  const session = await p.context().newCDPSession(p)
  await session.send('Emulation.setTouchEmulationEnabled', { enabled: true })
  const touch = (type, x, y) =>
    session.send('Input.dispatchTouchEvent', { type, touchPoints: x ? [{ x, y }] : [] })
  const b = await $('[data-key="0"]').boundingBox()
  const x = b.x + 40,
    y = b.y + 110
  await touch('touchStart', x, y)
  await touch('touchMove', x, y - 80)
  await touch('touchMove', x, y - 115)
  await touch('touchEnd')
  await p.waitForTimeout(390)
  assert.equal(await $('.lifted').count(), 0)
  assert.ok(await $('#desk').evaluate((el) => el.scrollTop > 0))
  await $('#desk').evaluate((el) => (el.scrollTop = 0))
  await p.waitForTimeout(200)
  await touch('touchStart', x, y)
  await p.waitForTimeout(350)
  assert.equal(await $('.lifted').count(), 1)
  await touch('touchMove', x + 150, y)
  await p.waitForTimeout(110)
  assert.equal(await $('.lifted').count(), 1)
  await touch('touchEnd')
  assert.equal(requests.length, 0)
})
async function hoverDrop(p, from, to, wait = 520) {
  const a = await from.boundingBox(),
    b = await to.boundingBox()
  await p.mouse.move(a.x + a.width / 2, a.y + a.height / 2)
  await p.mouse.down()
  await p.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 5 })
  await p.waitForTimeout(wait)
  return b
}
for (const mode of ['B', 'C'])
  test('Stage 3 ' + mode + ' merge, reorder members, undo and project corner', async (t) => {
    const server = await startAtlas('v2case')
    t.after(server.close)
    const { p, $, requests, write, reload } = await setup(t, server.url + 'workbench-c2/')
    await $('[data-desk=settings]').click()
    assert.equal(await $('[data-pref=B]').getAttribute('aria-pressed'), 'true')
    if (mode === 'C') {
      const saved = p.waitForResponse(
        (r) => r.url().endsWith('/settings/desktop') && r.request().method() === 'PUT',
      )
      await $('[data-pref=C]').click()
      assert.equal((await saved).status(), 200)
      await reload()
      await $('[data-desk=settings]').click()
      assert.equal(await $('[data-pref=C]').getAttribute('aria-pressed'), 'true')
    }
    await p.keyboard.press('Escape')
    const a = $('[data-key="a"]'),
      v = $('[data-key="v2"]')
    const count = await $('#desk').getAttribute('data-renders')
    const box = await hoverDrop(p, v, a, 140)
    assert.equal(await a.evaluate((n) => !!n.style.transform), mode === 'C')
    await p.waitForTimeout(400)
    assert.equal(await a.getAttribute('data-drop'), 'merge')
    await p.mouse.move(box.x + 10, box.y + 10)
    await p.waitForTimeout(70)
    assert.equal(await a.getAttribute('data-drop'), 'child')
    await p.mouse.move(box.x + box.width + 20, box.y + 40)
    await p.waitForTimeout(70)
    assert.equal(await a.getAttribute('data-drop'), null)
    await p.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.6)
    await p.waitForTimeout(520)
    assert.equal(await $('#desk').getAttribute('data-renders'), count)
    await write(() => p.mouse.up())
    const ops = requests
      .filter((r) => r.url().endsWith('/apply'))
      .at(-1)
      .postDataJSON().ops
    assert.deepEqual(ops.find((o) => o.op === 'upsert_product').product.member_ids, ['a', 'v2'])
    assert.ok(
      ops.every((o) =>
        ['set_layout', 'upsert_product', 'add_to_desktop', 'remove_from_desktop'].includes(o.op),
      ),
    )
    await reload()
    const first = $('[data-member="a"]'),
      second = $('[data-member="v2"]')
    await first.waitFor()
    assert.match(await first.evaluate((n) => n.style.gridColumn), /span 2/)
    await hoverDrop(p, second, first, 180)
    await write(() => p.mouse.up())
    await reload()
    assert.equal(await first.evaluate((n) => n.parentElement.firstElementChild.dataset.member), 'v2')
    await write(() => p.keyboard.press('Control+z'), 'undo')
    await write(() => p.keyboard.press('Control+z'), 'undo')
    await a.waitFor()
    const r = await hoverDrop(p, v, a)
    await p.mouse.move(r.x + 18, r.y + 18)
    await write(() => p.mouse.up())
    await reload()
    await $('[data-key="a"] [data-member="v2"]').waitFor()
    await write(() => p.keyboard.press('Control+z'), 'undo')
    await hoverDrop(p, v, $('[data-key="group-a"]'))
    await write(() => p.mouse.up())
    await reload()
    await $('[data-key="group-a"] [data-member="v2"]').waitFor()
  })
test('Stage 3 tab hover switches before release and retains source placement', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, write, reload } = await setup(t, server.url + 'workbench-c2/')
  await $('[data-live=newTab]').click()
  await $('.desk-status [aria-pressed=true]').filter({ hasText: 'Tab二' }).waitFor()
  await $('.desk-status button').filter({ hasText: '主桌面' }).click()
  const src = $('[data-member="p"]')
  await src.waitFor()
  const start = await $('#desk').getAttribute('data-renders')
  await hoverDrop(p, src, $('.desk-status button').filter({ hasText: 'Tab二' }))
  await $('.tab-preview .free').waitFor()
  assert.equal(await $('#desk').getAttribute('data-renders'), start)
  await p.mouse.move(560, 340, { steps: 4 })
  await write(() => p.mouse.up())
  await reload()
  await $('[data-key="p"]').waitFor()
  await $('.desk-status button').filter({ hasText: '主桌面' }).click()
  await src.waitFor()
})
test('Stage 3 demo variants isolate changes, animate the new frame and cancel without writes', async (t) => {
  const { p, $, requests, reload } = await setup(t, preview + '?demo=1&gesture=B')
  const source = $('[data-key="0"]'),
    target = $('[data-key="2"]')
  await hoverDrop(p, source, target)
  await p.keyboard.press('Escape')
  await p.mouse.up()
  await p.waitForTimeout(370)
  assert.equal(await source.count(), 1)
  await hoverDrop(p, source, target)
  await p.mouse.up()
  const frame = $('.cluster').filter({ has: $('[data-member="0"]') })
  assert.ok(
    await frame.evaluate(
      (n) =>
        n.getAnimations().length > 0 && n.querySelector('[data-member="0"]').getAnimations().length > 0,
    ),
  )
  await reload()
  assert.equal(await frame.count(), 1)
  assert.equal(await $('.gesture-mode').count(), 0)
  await $('[data-desk=settings]').click()
  await $('[data-pref=C]').click()
  await reload()
  await $('[data-desk=settings]').click()
  assert.equal(await $('[data-pref=C]').getAttribute('aria-pressed'), 'true')
  assert.equal(await frame.count(), 1)
  await p.goto(preview + '?demo=1&gesture=C')
  await source.waitFor()
  assert.equal(await frame.count(), 0)
  assert.equal(requests.length, 0)
})
test('Stage 3 category member order stays in its own card', async (t) => {
  const server = await startAtlas('m3m4')
  t.after(server.close)
  const { p, $, write, requests, reload } = await setup(t, server.url + 'workbench-c2/')
  const partner = async () => {
    await $('[data-field=group]').click()
    await $('.option-track').getByText('按合作方', { exact: true }).click()
    await $('[data-key="partner:林工"]').waitFor()
  }
  await partner()
  const members = $('[data-key="partner:林工"] [data-member]')
  const first = await members.first().getAttribute('data-member')
  await hoverDrop(p, members.first(), members.last(), 180)
  await write(() => p.mouse.up())
  const ops = requests
    .filter((r) => r.url().endsWith('/apply'))
    .at(-1)
    .postDataJSON().ops
  assert.ok(ops.every((o) => o.op === 'set_layout'))
  await reload()
  await partner()
  assert.equal(await members.last().getAttribute('data-member'), first)
})

test('Desktop settings retain gaps and groups cannot enter another group', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, requests, write, reload } = await setup(t, server.url + 'workbench-c2/')
  const frame = $('[data-key="group-b"]')
  const coord = () => frame.evaluate((n) => n.style.gridColumn)
  const before = await coord()
  await hoverDrop(p, $('[data-group="group-a"]'), frame)
  assert.equal(await $('[data-drop]').count(), 0)
  await p.keyboard.press('Escape')
  await p.mouse.up()
  await p.waitForTimeout(380)
  assert.ok(!requests.some((r) => r.url().endsWith('/apply')))
  await $('[data-desk=settings]').click()
  const fill = $('[data-pref=fill]')
  assert.equal(await fill.getAttribute('aria-pressed'), 'true')
  const saved = p.waitForResponse(
    (r) => r.url().endsWith('/settings/desktop') && r.request().method() === 'PUT',
  )
  await fill.click()
  assert.equal((await saved).status(), 200)
  await reload()
  await $('[data-desk=settings]').click()
  assert.equal(await fill.getAttribute('aria-pressed'), 'false')
  await p.keyboard.press('Escape')
  await hoverDrop(p, $('[data-key="v2"]'), $('[data-key="group-a"]'))
  await write(() => p.mouse.up())
  await reload()
  assert.equal(await coord(), before)
  await write(() => p.keyboard.press('Control+z'), 'undo')
  await $('[data-desk=settings]').click()
  await fill.click()
  await p.waitForFunction(() => document.querySelector('[data-pref=fill]').ariaPressed === 'true')
  await p.keyboard.press('Escape')
  await hoverDrop(p, $('[data-key="v2"]'), $('[data-key="group-a"]'))
  await write(() => p.mouse.up())
  assert.notEqual(await coord(), before)
})
test('Wheel scrolls the cluster then continues on the desktop at both edges', async (t) => {
  const { p, $ } = await setup(t, preview + '?demo=1')
  await p.setViewportSize({ width: 1100, height: 690 })
  await p.waitForFunction(() => {
    const n = document.querySelector('[data-key=g1] .inside')
    return columns === 6 && n.clientHeight > 0 && n.scrollHeight === n.clientHeight
  })
  await p.waitForTimeout(150)
  const inner = $('[data-key=g1] .inside')
  const scroll = () => $('#desk').evaluate((n) => n.scrollTop)
  const wheel = async (dy) => {
    const b = await inner.boundingBox()
    await p.mouse.move(b.x + b.width / 2, b.y + b.height / 2)
    await p.mouse.wheel(0, dy)
    await p.waitForTimeout(330)
  }
  await wheel(80)
  assert.ok((await scroll()) > 0)
  await p.evaluate(() => {
    desk.scrollTop = 0
    layout.sizes['tab:home::g1'] = [1, 1]
    renderDesk()
  })
  await p.waitForTimeout(300)
  await wheel(70)
  assert.ok(await inner.evaluate((n) => n.scrollTop > 0))
  assert.equal(await scroll(), 0)
  await inner.evaluate((n) => (n.scrollTop = n.scrollHeight))
  await wheel(65)
  assert.ok((await scroll()) > 0)
  await inner.evaluate((n) => (n.scrollTop = 0))
  const y = await scroll()
  await wheel(-55)
  assert.ok((await scroll()) < y)
})
test('Pair orientation follows the drag and a third member grows the frame', async (t) => {
  const { p, $, reload } = await setup(t, preview + '?demo=1')
  const span = () =>
    $('.cluster')
      .filter({ has: $('[data-member="2"]') })
      .evaluate((n) => [n.style.gridColumnEnd, n.style.gridRowEnd])
  for (const vertical of [true, false]) {
    await p.evaluate((vertical) => {
      layout.spaces['tab:home'] = ['2', '14', '17']
      layout.boards['tab:home'] = {
        8: {
          2: { x: 0, y: 0, w: 1, h: 1 },
          14: { x: vertical ? 0 : 1, y: vertical ? 1 : 0, w: 1, h: 1 },
          17: { x: 3, y: 1, w: 1, h: 1 },
        },
      }
      saveLayout()
    }, vertical)
    await reload()
    await hoverDrop(p, $('[data-key="14"]'), $('[data-key="2"]'))
    await p.mouse.up()
    await reload()
    assert.deepEqual(await span(), vertical ? ['span 1', 'span 2'] : ['span 2', 'span 1'])
    await hoverDrop(p, $('[data-key="17"]'), $('.cluster'))
    await p.mouse.up()
    await reload()
    assert.deepEqual(await span(), vertical ? ['span 1', 'span 3'] : ['span 3', 'span 1'])
    assert.equal(await $('.cluster [data-member]').count(), 3)
  }
})

test('Slow apply accepts a second drag and serializes both writes', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, drag, reload, layout, requests } = await setup(t, server.url + 'workbench-c2/')
  const gate = Promise.withResolvers()
  await p.route(
    '**/api/apply',
    async (route) => {
      await gate.promise
      await route.continue()
    },
    { times: 1 },
  )
  await drag('[data-key="v2"]', 0, 340)
  await p.mouse.up()
  await p.waitForTimeout(360)
  try {
    await drag('[data-key="a"]', 0, 340)
    await p.mouse.up()
    assert.equal(requests.filter((r) => r.url().endsWith('/apply')).length, 1)
  } finally {
    gate.resolve()
  }
  const expected = await layout()
  assert.equal(expected.filter((r) => r[2].startsWith('3 /')).length, 2)
  await p.waitForResponse((r) => r.url().endsWith('/snapshot'))
  await p.waitForTimeout(450)
  assert.equal(requests.filter((r) => r.url().endsWith('/apply')).length, 2)
  assert.equal(await $('.lifted').count(), 0)
  await reload()
  assert.deepEqual(await layout(), expected)
})

test('A late snapshot cannot interrupt the first matrix gesture', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, drag, reload, write } = await setup(t, server.url + 'workbench-c2/')
  const gate = Promise.withResolvers()
  await p.route(
    '**/api/snapshot',
    async (route) => {
      await gate.promise
      await route.continue()
    },
    { times: 1 },
  )
  await drag('[data-key="v2"]', 0, 340)
  await p.mouse.up()
  await p.waitForTimeout(400)
  await $('[data-group="group-a"]').click()
  const grid = $('.matrix')
  const b = await grid.boundingBox()
  await p.mouse.move(b.x + b.width / 8, b.y + b.height / 8)
  await p.mouse.down()
  const response = p.waitForResponse((r) => r.url().endsWith('/snapshot'))
  gate.resolve()
  await response
  await p.waitForTimeout(500)
  assert.equal(await $('.matrix.dragging').count(), 1)
  await p.mouse.move(b.x + b.width * 0.625, b.y + b.height * 0.625, { steps: 5 })
  await write(() => p.mouse.up())
  await reload()
  assert.deepEqual(
    await $('[data-key="group-a"]').evaluate((n) => [n.style.gridColumnEnd, n.style.gridRowEnd]),
    ['span 3', 'span 3'],
  )
})
test('Keeping an empty organizer preserves its label and notes after refresh and undo', async (t) => {
  const server = await startAtlas('v2case')
  t.after(server.close)
  const { p, $, requests, drag, write, reload } = await setup(t, server.url + 'workbench-c2/')
  const toggle = $('[data-pref=empty]')
  await $('[data-desk=settings]').click()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'true')
  const saved = p.waitForResponse(
    (r) => r.url().endsWith('/settings/desktop') && r.request().method() === 'PUT',
  )
  await toggle.click()
  assert.equal((await (await saved).json()).hide_empty_groups, false)
  await reload()
  await $('[data-desk=settings]').click()
  assert.equal(await toggle.getAttribute('aria-pressed'), 'false')
  await p.keyboard.press('Escape')
  await drag('[data-member="p"]', 620)
  await write(() => p.mouse.up())
  const ops = requests
    .filter((r) => r.url().endsWith('/apply'))
    .at(-1)
    .postDataJSON().ops
  assert.ok(!ops.some((o) => o.op === 'remove_from_desktop' || o.op === 'delete_product'))
  await reload()
  await $('[data-key="p"]').waitFor()
  assert.equal(await $('[data-group="group-a"] small').innerText(), '0')
  await $('[data-group="group-a"]').click()
  assert.equal(await $('#stage [data-edit=note]').inputValue(), '保留手写笔记')
  await $('#stage .close').click()
  await write(() => p.keyboard.press('Control+z'), 'undo')
  await $('[data-member="p"]').waitFor()
})

test('Detail gallery reorders, nests, merges and undoes in the real member space', async t => {
  const server = await startAtlas('bigdesk')
  t.after(server.close)
  const {p, $, write, reload} = await setup(t, server.url + 'workbench-c2/')
  const open = () => $('[data-group="org_photo"]').click()
  const items = $('.well.members .tile')
  const ids = () => items.evaluateAll(nodes => nodes.map(n => n.dataset.action.slice(5)))
  async function drop(from, to, mode) {
    const a = await items.nth(from).boundingBox()
    const b = await items.nth(to).boundingBox()
    await p.mouse.move(a.x+a.width/2,a.y+a.height/2)
    await p.mouse.down()
    await p.mouse.move(b.x+b.width*(mode==='move' ? .9 : .5),b.y+b.height/2,{steps:5})
    if (mode === 'child') {
      await $('[data-drop=merge]').waitFor()
      await p.mouse.move(b.x+15,b.y+15)
    }
    await $('[data-drop='+mode+']').waitFor()
    await write(()=>p.mouse.up())
  }
  await open()
  await drop(0,2,'move')
  await reload()
  await open()
  assert.deepEqual((await ids()).slice(0,3),['photo_01','photo_02','photo_00'])
  await drop(0,1,'child')
  assert.equal((await ids())[0],'photo_02')
  await items.first().click()
  assert.deepEqual(await ids(),['photo_01'])
  await reload()
  await open()
  await drop(1,2,'merge')
  assert.match((await ids())[1],/^group-/)
  await drop(2,1,'join')
  await items.nth(1).click()
  assert.deepEqual(await ids(),['photo_03','photo_00','photo_04'])
  await items.first().click()
  assert.equal(await $('.well .tile').count(),2)
  assert.equal(await $('.matrix').count(),1)
  await reload()
  await open()
  await write(()=>p.keyboard.press('Control+z'),'undo')
  await items.nth(1).click()
  assert.deepEqual(await ids(),['photo_03','photo_00'])
})

test('Desktop members can form a nested group by dwelling and undo it', async t => {
  const server = await startAtlas('bigdesk')
  t.after(server.close)
  const {p, $, write, reload} = await setup(t, server.url + 'workbench-c2/')
  const a = $('[data-member="photo_00"]'), b = $('[data-member="photo_01"]')
  await a.scrollIntoViewIfNeeded()
  await hoverDrop(p,a,b)
  assert.equal(await b.getAttribute('data-drop'), 'merge')
  await write(()=>p.mouse.up())
  await reload()
  assert.equal(await a.count(),0)
  assert.equal(await $('[data-member^="group-"]').count(),1)
  await write(()=>p.keyboard.press('Control+z'),'undo')
  await a.waitFor()
})

test('Storage switch confirms, copies and restores the same desktop', async t => {
  const server = await startAtlas('storage')
  t.after(server.close)
  const {p, $, layout} = await setup(t, server.url + 'workbench-c2/')
  const original = await layout()
  const meta = async () => (await p.request.get(server.url + 'api/meta')).json()
  const before = await meta()
  const dest = before.data_dir + '-新库'
  await $('[data-desk=settings]').click()
  await $('[data-op="aiTab:storage"]').click()
  await $('#storage-path').fill(dest)
  p.once('dialog', dialog => dialog.dismiss())
  await $('[data-live=moveStorage]').click()
  assert.equal((await meta()).data_dir, before.data_dir)
  p.once('dialog', dialog => dialog.accept())
  const saved = p.waitForResponse(r=>r.url().endsWith('/settings/storage') && r.request().method()==='POST')
  const refreshed = p.waitForEvent('load')
  await $('[data-live=moveStorage]').click()
  const result = await saved
  assert.equal(result.status(), 200)
  await refreshed
  await $('.free .cluster').first().waitFor()
  assert.equal((await meta()).data_dir,dest)
  assert.deepEqual(await layout(),original)
})
