/** utils/loginSync.test.mjs — node --test src/utils/loginSync.test.mjs */
import test from 'node:test'
import assert from 'node:assert/strict'
import { seedLoginProjects, mergeSyncedProjects, reentryTargets, toLocalProjects } from './loginSync.ts'

const report = { persona_type: 'x' }
const saved = { id: 's1', backendId: 's1', isTemp: false }
const finished = { id: 'proj_1', backendId: 't1', isTemp: true, finalReport: report }
const ids = list => list.map(p => p.id)

test('an unsaved report stored on this device is offered after the login sync', () => {
  const merged = mergeSyncedProjects(seedLoginProjects([finished]), [saved], null)
  assert.deepEqual(ids(merged), ['s1', 'proj_1'])
  assert.equal(reentryTargets(merged).finished, finished)
})

test('no server boards (or a failed list) keeps the local list', () => {
  assert.deepEqual(mergeSyncedProjects([finished], [], null), [finished])
})

test('a temp board saved elsewhere is not offered again', () => {
  const merged = mergeSyncedProjects([finished], [{ id: 't1', backendId: 't1', isTemp: false }], null)
  assert.deepEqual(ids(merged), ['t1'])
  assert.equal(reentryTargets(merged).finished, null)
})

test('a saved local board missing from the server list is dropped', () => {
  assert.deepEqual(ids(mergeSyncedProjects([{ ...saved, id: 'old', backendId: 'old' }], [saved], null)), ['s1'])
})

test('an analysis started during the sync survives, before and after its POST', () => {
  const starting = { id: 'proj_2', backendId: null, isTemp: true }
  assert.deepEqual(ids(mergeSyncedProjects([starting], [saved], 'proj_2')), ['s1', 'proj_2'])
  const started = { ...starting, backendId: 't2', sessionId: 'x' }
  assert.deepEqual(ids(mergeSyncedProjects([started], [saved], 'proj_2')), ['s1', 'proj_2'])
})

test('a saved board resumed during the sync keeps its local row, without a duplicate', () => {
  const resumed = { ...saved, likedBuildings: [{}] }
  assert.deepEqual(mergeSyncedProjects([resumed], [saved], 's1'), [resumed])
  const promoted = { id: 'proj_promote_1', backendId: 's1' }
  assert.deepEqual(mergeSyncedProjects([promoted], [saved], 'proj_promote_1'), [promoted])
})

test('previously fetched axis scores are kept', () => {
  const axisScores = { a: 1 }
  assert.deepEqual(mergeSyncedProjects([{ ...saved, axisScores }], [{ ...saved, axisScores: null }], null),
    [{ ...saved, axisScores }])
})

test('guest merge keeps the boards of both accounts once', () => {
  assert.deepEqual(ids(seedLoginProjects([saved], [saved, finished])), ['s1', 'proj_1'])
})

test('the board being worked on is not cleaned up after the sync', () => {
  const working = { id: 'a', isTemp: true }
  const left = { id: 'b', isTemp: true }
  assert.deepEqual(reentryTargets([working, left, saved], 'a').abandoned, [left])
  assert.deepEqual(reentryTargets([working, left, saved]).abandoned, [working, left])
})

test('a server project becomes a local board with its liked cards', () => {
  const card = { image_id: 'a' }
  const [local] = toLocalProjects([{
    project_id: 7, name: 'N', liked_ids: [{ id: 'a', intensity: 1 }, 'gone'], disliked_ids: ['b'], is_temp: true,
  }], [card])
  assert.equal(local.id, '7')
  assert.equal(local.backendId, '7')
  assert.equal(local.isTemp, true)
  assert.equal(local.visibility, 'public')
  assert.deepEqual(local.likedBuildings, [card])
  assert.deepEqual(local.swipedIds, ['a', 'gone', 'b'])
  assert.equal(local.sessionId, null)
})
