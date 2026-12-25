import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { preloadPhoto } from './preloadPhoto.ts'

let made
let connection
beforeEach(() => {
  made = []
  connection = undefined
  globalThis.Image = class {
    constructor() { made.push(this) }
    decode() { return this.src.includes('broken') ? Promise.reject(new Error('x')) : Promise.resolve() }
  }
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { get connection() { return connection } } })
})

test('asks once per photo, with the srcset of the <img>, at low priority', async () => {
  await Promise.all([preloadPhoto('https://a/1', 's 1x, l 2x'), preloadPhoto('https://a/1', 's 1x, l 2x')])
  assert.equal(made.length, 1)
  assert.equal(made[0].srcset, 's 1x, l 2x')
  assert.equal(made[0].fetchPriority, 'low')
})

test('the photo being waited for keeps normal priority', () => {
  preloadPhoto('https://a/2', null, { lookAhead: false })
  assert.equal(made[0].fetchPriority, undefined)
})

test('data saver skips look-ahead only, and does not mark the photo as asked for', async () => {
  connection = { saveData: true }
  await preloadPhoto('https://a/3')
  assert.equal(made.length, 0)
  await preloadPhoto('https://a/3', null, { lookAhead: false })
  assert.equal(made.length, 1)
})

test('never rejects: no url, broken photo', async () => {
  await preloadPhoto(null)
  await preloadPhoto('https://a/broken')
  assert.equal(made.length, 1)
})
