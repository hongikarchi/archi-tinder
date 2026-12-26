import test from 'node:test'
import assert from 'node:assert/strict'
import { isDiscardableBoard, createBoardDiscarder } from './discardableBoard.ts'

const empty = { is_temp: true, liked_ids: [], final_report: null }
const local = { backendId: 'p1', likedBuildings: [] }

function setup({ board = empty, getError, deleteError } = {}) {
  const calls = []
  const discard = createBoardDiscarder({
    getBoard: async id => { calls.push(`get ${id}`); if (getError) throw getError; return board },
    deleteBoard: async id => { calls.push(`delete ${id}`); if (deleteError) throw deleteError },
  })
  return { calls, discard }
}

test('deletes after the server confirms the board is empty', async () => {
  const { calls, discard } = setup()
  assert.equal(await discard(local), true)
  assert.deepEqual(calls, ['get p1', 'delete p1'])
})

test('no request without a backend id, with local likes or a like still saving', async () => {
  const { calls, discard } = setup()
  assert.equal(await discard(null), false)
  assert.equal(await discard({ likedBuildings: [] }), false)
  assert.equal(await discard({ ...local, likedBuildings: [{}] }), false)
  assert.equal(await discard(local, 1), false)
  assert.deepEqual(calls, [])
})

test('server likes keep the board even when local likes are empty', async () => {
  const { calls, discard } = setup({ board: { ...empty, liked_ids: ['bld_000001'] } })
  assert.equal(await discard(local), false)
  assert.deepEqual(calls, ['get p1'])
})

test('a fetch or delete error keeps the board', async t => {
  t.mock.method(console, 'error', () => {})
  const fetchFail = setup({ getError: new Error('offline') })
  assert.equal(await fetchFail.discard(local), false)
  assert.deepEqual(fetchFail.calls, ['get p1'])
  assert.equal(await setup({ deleteError: new Error('500') }).discard(local), false)
})

test('concurrent callers for one board share one DELETE', async () => {
  const { calls, discard } = setup()
  assert.deepEqual(await Promise.all([discard(local), discard(local)]), [true, true])
  assert.deepEqual(calls, ['get p1', 'delete p1'])
})

test('unsaved board with no likes and no report is discardable', () => {
  assert.equal(isDiscardableBoard(empty), true)
})

test('saved board is kept, even when empty', () => {
  assert.equal(isDiscardableBoard({ ...empty, is_temp: false }), false)
})

test('board with likes is kept', () => {
  assert.equal(isDiscardableBoard({ ...empty, liked_ids: [{ id: 'bld_000001', intensity: 1 }] }), false)
})

test('board with a report is kept', () => {
  assert.equal(isDiscardableBoard({ ...empty, final_report: { persona_type: 'x' } }), false)
})

test('unknown shape is kept', () => {
  for (const board of [
    null,
    undefined,
    {},
    '<html>',
    { liked_ids: [], final_report: null },
    { is_temp: true, final_report: null },
    { is_temp: true, liked_ids: null, final_report: null },
    { is_temp: true, liked_ids: [] },
    { ...empty, is_temp: 'true' },
  ]) {
    assert.equal(isDiscardableBoard(board), false, JSON.stringify(board))
  }
})
