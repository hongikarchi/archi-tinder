/** utils/swipeGesture.test.mjs — node --test src/utils/swipeGesture.test.mjs */
import test from 'node:test'
import assert from 'node:assert/strict'
import { canStartGesture, isGestureLost } from './swipeGesture.ts'

test('a second finger does not take over the active gesture', () => {
  assert.equal(canStartGesture({ id: 1 }, { pointerId: 2, isPrimary: false }), false)
})

test('a pointer starts a gesture when none is active', () => {
  assert.equal(canStartGesture(null, { pointerId: 1, isPrimary: true }), true)
})

test('a new first finger replaces a gesture whose end was never delivered', () => {
  assert.equal(canStartGesture({ id: 1 }, { pointerId: 2, isPrimary: true }), true)
  assert.equal(canStartGesture({ id: 1 }, { pointerId: 1, isPrimary: false }), true)
})

test('only the active pointer lost by the surface itself ends the drag', () => {
  const surface = {}
  const row = {}
  assert.equal(isGestureLost({ id: 1 }, { pointerId: 1, target: surface, currentTarget: surface }), true)
  assert.equal(isGestureLost({ id: 1 }, { pointerId: 1, target: row, currentTarget: surface }), false)
  assert.equal(isGestureLost({ id: 1 }, { pointerId: 2, target: surface, currentTarget: surface }), false)
  assert.equal(isGestureLost(null, { pointerId: 1, target: surface, currentTarget: surface }), false)
})
