import test from 'node:test'
import assert from 'node:assert/strict'
import { createDraftFeedbackQueue } from './draftFeedbackQueue.ts'

test('second back-to-back call receives the draft id from the first', async () => {
  const q = createDraftFeedbackQueue(null)
  const seen = []
  let resolveFirst
  const first = q.send(id => { seen.push(id); return new Promise(r => { resolveFirst = r }) })
  const second = q.send(async id => { seen.push(id); return { draftId: id } })
  await new Promise(r => setTimeout(r, 5))
  assert.deepEqual(seen, [null])
  resolveFirst({ draftId: 'd1' })
  await first
  await second
  assert.deepEqual(seen, [null, 'd1'])
  assert.equal(q.getDraftId(), 'd1')
})

test('failing first call does not hang the second', async () => {
  const q = createDraftFeedbackQueue(null)
  const first = q.send(() => Promise.reject(new Error('boom')))
  const second = q.send(async id => ({ draftId: 'd2', got: id }))
  await assert.rejects(first)
  const res = await second
  assert.equal(res.got, null)
  assert.equal(q.getDraftId(), 'd2')
})

test('known draft id sends immediately without waiting', async () => {
  const q = createDraftFeedbackQueue('d0')
  const seen = []
  q.send(() => { seen.push('a'); return new Promise(() => {}) })
  await q.send(async id => { seen.push(id); return {} })
  assert.deepEqual(seen, ['a', 'd0'])
})

test('whenIdle resolves immediately when nothing is in flight', async () => {
  const q = createDraftFeedbackQueue(null)
  await q.whenIdle()
})

test('whenIdle waits for an in-flight call', async () => {
  const q = createDraftFeedbackQueue('d0')
  let resolveCall
  q.send(() => new Promise(r => { resolveCall = r }))
  let idle = false
  const w = q.whenIdle().then(() => { idle = true })
  await new Promise(r => setTimeout(r, 5))
  assert.equal(idle, false)
  resolveCall({})
  await w
  assert.equal(idle, true)
})

test('whenIdle counts calls queued behind the creating call', async () => {
  const q = createDraftFeedbackQueue(null)
  let resolveFirst
  let resolveSecond
  q.send(() => new Promise(r => { resolveFirst = r }))
  q.send(() => new Promise(r => { resolveSecond = r }))
  await new Promise(r => setTimeout(r, 1))
  let idle = false
  const w = q.whenIdle().then(() => { idle = true })
  resolveFirst({ draftId: 'd1' })
  await new Promise(r => setTimeout(r, 5))
  assert.equal(idle, false)
  assert.equal(q.getDraftId(), 'd1')
  resolveSecond({})
  await w
  assert.equal(idle, true)
})

test('whenIdle resolves when a call rejects', async () => {
  const q = createDraftFeedbackQueue('d0')
  const p = q.send(() => Promise.reject(new Error('boom')))
  await q.whenIdle()
  await assert.rejects(p)
})

test('multiple whenIdle waiters all resolve', async () => {
  const q = createDraftFeedbackQueue('d0')
  let resolveCall
  q.send(() => new Promise(r => { resolveCall = r }))
  await new Promise(r => setTimeout(r, 1))
  const waiters = [q.whenIdle(), q.whenIdle(), q.whenIdle()]
  resolveCall({})
  await Promise.all(waiters)
})

test('a send started during the wait is awaited too', async () => {
  const q = createDraftFeedbackQueue('d0')
  let resolveA
  let resolveB
  q.send(() => new Promise(r => { resolveA = r }))
  await new Promise(r => setTimeout(r, 1))
  let idle = false
  const w = q.whenIdle().then(() => { idle = true })
  q.send(() => new Promise(r => { resolveB = r }))
  resolveA({})
  await new Promise(r => setTimeout(r, 5))
  assert.equal(idle, false)
  resolveB({})
  await w
  assert.equal(idle, true)
})
