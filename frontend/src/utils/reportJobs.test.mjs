/**
 * utils/reportJobs.test.mjs
 * In-flight report regeneration store: dedupe + leader-only afterSuccess.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createReportJobs } from './reportJobs.ts'

const DATA = { final_report: { persona_type: 'x' }, axis_scores: {} }

test('concurrent regenerate joins the running promise (one POST), afterSuccess once', async () => {
  let calls = 0
  let release
  const gate = new Promise(r => { release = r })
  const jobs = createReportJobs(async (id, o) => { calls++; assert.equal(o.regenerate, true); await gate; return DATA })
  let after = 0
  const a = jobs.regenerate('p1', { afterSuccess: () => { after++ } })
  const b = jobs.regenerate('p1', { afterSuccess: () => { after += 10 } })
  assert.equal(a, b)
  assert.equal(jobs.isRegenerating('p1'), true)
  release()
  assert.equal(await a, DATA)
  assert.equal(calls, 1)
  assert.equal(after, 1)
  assert.equal(jobs.isRegenerating('p1'), false)
})

test('after settling, a new regenerate starts a fresh job', async () => {
  let calls = 0
  const jobs = createReportJobs(async () => { calls++; return DATA })
  await jobs.regenerate('p1')
  await jobs.regenerate('p1')
  assert.equal(calls, 2)
})

test('failure rejects all joiners, clears in-flight, skips afterSuccess; empty report skips it too', async () => {
  let after = 0
  const jobs = createReportJobs(async () => { throw new Error('boom') })
  const a = jobs.regenerate('p1', { afterSuccess: () => { after++ } })
  const b = jobs.regenerate('p1')
  await assert.rejects(a, /boom/)
  await assert.rejects(b, /boom/)
  assert.equal(jobs.isRegenerating('p1'), false)
  const j2 = createReportJobs(async () => ({ final_report: null }))
  await j2.regenerate('p', { afterSuccess: () => { after++ } })
  assert.equal(after, 0)
})

test('afterSuccess throwing does not break the job; missing id rejects', async () => {
  const jobs = createReportJobs(async () => DATA)
  const orig = console.error
  console.error = () => {}
  try {
    assert.equal(await jobs.regenerate('p1', { afterSuccess: () => { throw new Error('x') } }), DATA)
  } finally { console.error = orig }
  await assert.rejects(jobs.regenerate(null))
})

function deferred() {
  let resolve, reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

test('3 concurrent generate() calls make one POST and share the result', async () => {
  const calls = []
  const d = deferred()
  const jobs = createReportJobs(async (id, o) => { calls.push(o); return d.promise })
  const ps = [jobs.generate('p1'), jobs.generate('p1'), jobs.generate('p1')]
  assert.equal(jobs.isRegenerating('p1'), false)
  d.resolve(DATA)
  const res = await Promise.all(ps)
  assert.deepEqual(calls, [{ regenerate: false }])
  for (const r of res) assert.equal(r, DATA)
})

test('generate() while a regen is in flight joins it', async () => {
  const calls = []
  const d = deferred()
  const jobs = createReportJobs(async (id, o) => { calls.push(o); return d.promise })
  const r = jobs.regenerate('p1')
  const g = jobs.generate('p1')
  assert.equal(r, g)
  assert.equal(jobs.isRegenerating('p1'), true)
  d.resolve(DATA)
  assert.equal(await g, DATA)
  assert.deepEqual(calls, [{ regenerate: true }])
})

test('regenerate() during a first generation waits, then runs exactly one regeneration', async () => {
  const calls = []
  const first = deferred()
  let after = 0
  const jobs = createReportJobs(async (id, o) => {
    calls.push(o)
    return o.regenerate ? DATA : first.promise
  })
  const g = jobs.generate('p1')
  const r1 = jobs.regenerate('p1', { afterSuccess: () => { after++ } })
  const r2 = jobs.regenerate('p1', { afterSuccess: () => { after += 10 } })
  assert.equal(r1, r2)
  await new Promise(r => setImmediate(r))
  assert.deepEqual(calls, [{ regenerate: false }])
  first.resolve({ final_report: null })
  await g
  assert.equal(await r1, DATA)
  assert.equal(await r2, DATA)
  assert.deepEqual(calls, [{ regenerate: false }, { regenerate: true }])
  assert.equal(after, 1)
  assert.equal(jobs.isRegenerating('p1'), false)
})

test('failed first generation rejects joiners; a new generate() starts fresh; regenerate() still proceeds', async () => {
  let n = 0
  const jobs = createReportJobs(async (id, o) => {
    n++
    if (!o.regenerate && n === 1) throw new Error('boom')
    return DATA
  })
  const a = jobs.generate('p1')
  const b = jobs.generate('p1')
  await assert.rejects(a, /boom/)
  await assert.rejects(b, /boom/)
  assert.equal(await jobs.generate('p1'), DATA)
  assert.equal(n, 2)

  let m = 0
  const j2 = createReportJobs(async (id, o) => {
    m++
    if (!o.regenerate) throw new Error('boom')
    return DATA
  })
  const g = j2.generate('p1')
  const r = j2.regenerate('p1')
  await assert.rejects(g, /boom/)
  assert.equal(await r, DATA)
  assert.equal(m, 2)
})

test('reset() clears in-flight; missing id rejects for generate', async () => {
  let calls = 0
  const d = deferred()
  const jobs = createReportJobs(async () => { calls++; return d.promise })
  jobs.generate('p1')
  jobs.reset()
  jobs.generate('p1')
  await new Promise(r => setImmediate(r))
  assert.equal(calls, 2)
  d.resolve(DATA)
  await assert.rejects(jobs.generate(''), /missing project id/)
})

test('regenFailed: set by a failed or empty regeneration, kept by a cached first run, cleared by success or reset', async () => {
  let next
  let notified = 0
  const jobs = createReportJobs(async () => next())
  const off = jobs.subscribe(() => { notified++ })
  const fail = () => { throw new Error('boom') }

  next = fail
  await assert.rejects(jobs.generate('p1'))
  assert.equal(jobs.regenFailed('p1'), false)
  await assert.rejects(jobs.regenerate('p1'))
  assert.equal(jobs.regenFailed('p1'), true)
  assert.ok(notified > 0)
  next = () => DATA
  await jobs.generate('p1')
  assert.equal(jobs.regenFailed('p1'), true)
  await jobs.regenerate('p1')
  assert.equal(jobs.regenFailed('p1'), false)
  next = () => ({})
  await jobs.regenerate('p1')
  assert.equal(jobs.regenFailed('p1'), true)
  jobs.reset()
  assert.equal(jobs.regenFailed('p1'), false)
  off()
})

test('regenerate() forwards clientLikedCount, also when queued behind a first generation', async () => {
  const calls = []
  const jobs = createReportJobs(async (id, o) => { calls.push(o); return DATA })
  await jobs.regenerate('p1', { clientLikedCount: 4 })
  const first = jobs.generate('p2')
  await Promise.all([first, jobs.regenerate('p2', { clientLikedCount: 7 })])
  assert.deepEqual(calls, [
    { regenerate: true, clientLikedCount: 4 },
    { regenerate: false },
    { regenerate: true, clientLikedCount: 7 },
  ])
})
