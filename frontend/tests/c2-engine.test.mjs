import { test } from 'node:test'
import assert from 'node:assert/strict'
import { cell, flow, gesture, reorder, reading, fit, restore } from '../src/desktop/engine/layout.ts'
const one = () => [1, 1]
const keys = 'abcdefghij'.split('')
function disjoint(b, n) {
  const seen = new Set()
  for (const { x, y, w, h } of Object.values(b)) {
    assert.ok(x >= 0 && x + w <= n)
    for (let r = y; r < y + h; r++)
      for (let c = x; c < x + w; c++) {
        assert.ok(!seen.has(r * n + c))
        seen.add(r * n + c)
      }
  }
}
for (const [screen, w, h, gap] of [
  [1440, 124, 96, 11],
  [390, 62, 40, 4],
]) {
  test(screen + ' square cells fit physical viewport', () => {
    for (let cols = 1; cols <= 4; cols++)
      for (let rows = 1; rows <= 4; rows++) {
        const W = w * cols,
          H = h * rows,
          side = cell(W, H, cols, rows, gap)
        assert.ok(side * cols + gap * (cols - 1) <= W && side * rows + gap * (rows - 1) <= H)
      }
  })
}
test('one cell scrolls ten, oversized child clamps without mutation', () => {
  assert.equal(flow(keys, 1, one).j.y, 9)
  const original = [2, 2]
  assert.deepEqual(flow(['a'], 1, () => original).a, { x: 0, y: 0, w: 1, h: 2 })
  assert.deepEqual(original, [2, 2])
  assert.equal(fit([[1, 4]])[1], 4)
  assert.deepEqual(fit([[2, 2]]), [2, 2])
})
test('entire interval cascades across rows both ways', () => {
  const b = flow(keys, 4, one)
  const next = reorder(b, 4, 'a', 2, 1, one)
  assert.deepEqual(reading(next, 4), 'bcdefgahij'.split(''))
  for (let i = 1; i <= 6; i++) assert.deepEqual(next[keys[i]], b[keys[i - 1]])
  assert.deepEqual(reorder(next, 4, 'a', 0, 0, one), b)
})
test('mixed sizes, explicit whitespace and stable reload', () => {
  const size = (k) => ({ a: [2, 1], c: [2, 2], d: [3, 4] })[k] || one()
  for (const n of [4, 8]) {
    const b = flow(keys, n, size)
    for (const k of keys)
      for (let y = 0; y < 10; y++)
        for (let x = 0; x < n; x++) {
          const saved = reorder(b, n, k, x, y, size)
          disjoint(saved, n)
          assert.deepEqual(restore({ columns: n, keys, size, saved }), saved)
        }
    assert.equal(reorder(b, n, 'b', 2, 12, size).b.y, 12)
  }
})
test('native scroll wins until long press', () => {
  assert.equal(gesture(true, 11, 200), 'cancel')
  assert.equal(gesture(true, 10, 299), 'wait')
  assert.equal(gesture(true, 10, 300), 'lift')
  assert.equal(gesture(false, 6, 0), 'lift')
})
test('Directional frames respect mixed tile dimensions, available capacity and the four-cell limit', async () => {
  const { pairSize, growFrame } = await import('../src/desktop/engine/layout.ts')
  assert.deepEqual(pairSize([2, 1], [1, 2], false), [3, 2])
  assert.deepEqual(pairSize([2, 1], [1, 2], true), [2, 3])
  assert.deepEqual(
    growFrame(
      [2, 2],
      [
        [1, 1],
        [1, 1],
        [1, 1],
      ],
    ),
    [2, 2],
  )
  assert.deepEqual(
    growFrame(
      [2, 1],
      [
        [1, 1],
        [1, 1],
        [2, 2],
      ],
    ),
    [2, 3],
  )
  assert.deepEqual(growFrame([3, 3], Array.from({ length: 76 }, one)), [4, 4])
})
test('Queued snapshots wait for release, discard stale draws, and stop dependent writes on failure', async () => {
  const { CommitQueue } = await import('../src/desktop/store/state.ts')
  const queue = new CommitQueue(),
    seen = []
  const done = Promise.withResolvers()
  const end = queue.hold()
  queue.snapshot(() => seen.push('old'))
  queue.push(
    async () => seen.push('first'),
    async () => seen.push('old-refresh'),
    assert.fail,
  )
  queue.push(
    async () => seen.push('second'),
    async () => {
      queue.snapshot(() => seen.push('fresh'))
      done.resolve()
    },
    assert.fail,
  )
  await done.promise
  assert.deepEqual(seen, ['first', 'second'])
  end()
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(seen, ['first', 'second', 'fresh'])
  queue.push(
    async () => {
      throw Error('conflict')
    },
    async () => queue.snapshot(() => seen.push('rollback')),
    () => seen.push('failed'),
  )
  queue.push(
    async () => seen.push('stale'),
    async () => {},
    assert.fail,
  )
  await new Promise((resolve) => setImmediate(resolve))
  assert.deepEqual(seen.slice(3), ['failed', 'rollback'])
})
