import test from 'node:test'
import assert from 'node:assert/strict'
import { createSwipeSettler } from './swipeSettle.ts'
import { createSettleWait, selectSettlePhase } from './settleWait.ts'

const sleep = ms => new Promise(r => setTimeout(r, ms))
const FAST = { slowMs: 10, choicesMs: 20, doneMs: 20 }

function setup() {
  const settler = createSwipeSettler()
  const store = createSettleWait(settler, FAST)
  const phases = []
  store.subscribe(() => phases.push(store.getPhase()))
  return { settler, store, phases }
}

test('phase by elapsed time, settled and skipped', () => {
  assert.equal(selectSettlePhase({ elapsedMs: 0 }), 'computing')
  assert.equal(selectSettlePhase({ elapsedMs: 4999 }), 'computing')
  assert.equal(selectSettlePhase({ elapsedMs: 5000 }), 'slow')
  assert.equal(selectSettlePhase({ elapsedMs: 8000 }), 'choices')
  assert.equal(selectSettlePhase({ elapsedMs: 60000, kept: true }), 'slow')
  assert.equal(selectSettlePhase({ elapsedMs: 7999, settled: true }), 'idle')
  assert.equal(selectSettlePhase({ elapsedMs: 8000, settled: true }), 'done')
  assert.equal(selectSettlePhase({ elapsedMs: 8000, settled: true, kept: true }), 'idle')
  assert.equal(selectSettlePhase({ elapsedMs: 9000, skipped: true }), 'idle')
})

test('nothing in flight: resolves at once, no phase change', async () => {
  const { store, phases } = setup()
  await store.start()
  assert.deepEqual(phases, [])
})

test('settle before the choices: no completion line', async () => {
  const { settler, store, phases } = setup()
  settler.increment()
  const p = store.start()
  settler.decrement()
  await p
  assert.deepEqual(phases, ['computing', 'idle'])
})

test('settle while choices are visible: done, then release', async () => {
  const { settler, store, phases } = setup()
  settler.increment()
  const p = store.start()
  await sleep(35)
  assert.equal(store.getPhase(), 'choices')
  settler.decrement()
  await p
  assert.deepEqual(phases, ['computing', 'slow', 'choices', 'done', 'idle'])
})

test('two waiters share one wait; skip releases both and later callers', async () => {
  const { settler, store } = setup()
  settler.increment()
  const a = store.start()
  const b = store.start()
  assert.equal(a, b)
  await sleep(35)
  store.skip()
  await Promise.all([a, b, store.start()])
  assert.equal(store.getPhase(), 'idle')
  settler.decrement()
})

test('after a skipped swipe commits, the next one is waited for again', async () => {
  const { settler, store } = setup()
  settler.increment()
  store.start()
  await sleep(35)
  store.skip()
  settler.decrement()
  await sleep(0)
  settler.increment()
  const p = store.start()
  assert.equal(store.getPhase(), 'computing')
  settler.decrement()
  await p
})

test('keep waiting hides the choices and shows no completion line', async () => {
  const { settler, store, phases } = setup()
  settler.increment()
  const p = store.start()
  await sleep(35)
  store.keepWaiting()
  assert.equal(store.getPhase(), 'slow')
  settler.decrement()
  await p
  assert.deepEqual(phases, ['computing', 'slow', 'choices', 'slow', 'idle'])
})

test('a failed swipe during the wait: done without the completion claim', async () => {
  const { settler, store, phases } = setup()
  settler.increment(); settler.increment()
  const p = store.start()
  settler.decrement({ failed: true })
  await sleep(35)
  settler.decrement()
  await p
  assert.deepEqual(phases, ['computing', 'slow', 'choices', 'done_unsaved', 'idle'])
  assert.equal(selectSettlePhase({ elapsedMs: 8000, settled: true, failed: true }), 'done_unsaved')
})

test('a failure from before this wait does not count', async () => {
  const { settler, store, phases } = setup()
  settler.increment()
  settler.decrement({ failed: true })
  settler.increment()
  const p = store.start()
  await sleep(35)
  settler.decrement()
  await p
  assert.deepEqual(phases, ['computing', 'slow', 'choices', 'done', 'idle'])
})
