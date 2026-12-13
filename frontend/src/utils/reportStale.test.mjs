import test from 'node:test'
import assert from 'node:assert/strict'
import { shouldRegenerateAfterSession, shouldFetchBoardBeforeReport, pickServerBoardName, countDistinctLiked, staleReason, regenClientLikedCount } from './reportStale.ts'
// swipeSettle tests ride this file (package.json test script is an explicit file list)
import './swipeSettle.test.mjs'

test('shouldRegenerateAfterSession: only an existing report with new likes / server-stale', () => {
  assert.equal(shouldRegenerateAfterSession({ hadReport: false, newLikes: 3, reportStale: true }), false)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 0, reportStale: false }), false)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 0 }), false)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 0, reportStale: true }), true)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 1, reportStale: false }), true)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 2, reportStale: null }), true)
  // signed report: the server flag beats the local counter; legacy (unsigned) keeps the counter
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 5, reportStale: false, reportSigned: true }), false)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 5, reportStale: false, reportSigned: false }), true)
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, newLikes: 0, reportStale: true, reportSigned: true }), true)
})

test('isReportKnownFresh: failed generation or failed fetch is never fresh', async () => {
  const { isReportKnownFresh } = await import('./reportStale.ts')
  assert.equal(isReportKnownFresh({ generating: true, generated: true }), true)
  assert.equal(isReportKnownFresh({ generating: true, generated: false }), false)
  assert.equal(isReportKnownFresh({ generating: true, generated: true, fetchFailed: true }), true)
  assert.equal(isReportKnownFresh({ generating: false, generated: false }), true)
  assert.equal(isReportKnownFresh({ generating: false, generated: false, fetchFailed: true }), false)
})

test('shouldFetchBoardBeforeReport: only a fresh temp board skips the fetch', () => {
  assert.equal(shouldFetchBoardBeforeReport({ isTemp: true }), false)
  assert.equal(shouldFetchBoardBeforeReport({ isTemp: true, finalReport: {} }), true)
  assert.equal(shouldFetchBoardBeforeReport({ isTemp: true, reportImage: 'x' }), true)
  assert.equal(shouldFetchBoardBeforeReport({ isTemp: false }), true)
  assert.equal(shouldFetchBoardBeforeReport({}), true)
  assert.equal(shouldFetchBoardBeforeReport(null), false)
})
test('pickServerBoardName: server name or null', () => {
  assert.equal(pickServerBoardName({ name: ' New ' }), 'New')
  assert.equal(pickServerBoardName({ name: '' }), null)
  assert.equal(pickServerBoardName(null), null)
  assert.equal(pickServerBoardName({}), null)
})

test('countDistinctLiked: objects + legacy strings, de-duplicated by id', () => {
  assert.equal(countDistinctLiked({ liked_ids: [{ id: 'a', intensity: 1 }, 'a', { id: 'b' }, 'c'] }), 3)
  assert.equal(countDistinctLiked({ liked_ids: [] }), 0)
  assert.equal(countDistinctLiked(null), 0)
})

test('staleReason: added / removed / changed / legacy', () => {
  assert.equal(staleReason({ likedCount: 5, report: { source_count: 4 } }), 'added')
  assert.equal(staleReason({ likedCount: 3, report: { source_count: 4 } }), 'removed')
  assert.equal(staleReason({ likedCount: 4, report: { source_count: 4 } }), 'changed')
  assert.equal(staleReason({ likedCount: 4, report: {} }), 'changed')
  assert.equal(staleReason({ likedCount: 4, report: null }), 'changed')
  assert.equal(staleReason({ likedCount: 4, report: { source_count: '4' } }), 'changed')
  assert.equal(staleReason({ likedCount: 4, report: { source_count: 2.5 } }), 'changed')
})

test('a like still saving forces regeneration even when the server flag is fresh', () => {
  assert.equal(shouldRegenerateAfterSession({ hadReport: true, reportStale: false, reportSigned: true, pendingLikes: 1 }), true)
  assert.equal(shouldRegenerateAfterSession({ hadReport: false, pendingLikes: 1 }), false)
})

test('regenClientLikedCount: larger of local cards and fetched board + pending', () => {
  const board = { liked_ids: ['a', 'b', 'c'] }
  assert.equal(regenClientLikedCount({ cards: [{ image_id: 'd' }], extraLikes: 1, board, pendingLikes: 1 }), 4)
  assert.equal(regenClientLikedCount({ cards: [{ image_id: 'd' }, { image_id: 'e' }] }), 2)
  assert.equal(regenClientLikedCount({ cards: undefined, board }), 3)
  assert.equal(regenClientLikedCount({ cards: undefined }), undefined)
})
