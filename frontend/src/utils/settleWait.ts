/**
 * utils/settleWait.ts
 * The Finish-click wait for in-flight swipes, as one shared state: what the
 * results skeleton shows over time, and the two choices offered at 8s.
 *
 * Every waiter of one wait gets the same promise, so "save now" (`skip`)
 * releases all of them. There is no automatic cap: the wait ends when the
 * swipes commit (each request has its own deadline) or when the user skips.
 * The store lives above the pages, so leaving the screen neither cancels the
 * wait nor whatever is chained on it.
 */
import type { createSwipeSettler } from './swipeSettle.ts'

export const SETTLE_SLOW_MS = 5000
export const SETTLE_CHOICES_MS = 8000
export const SETTLE_DONE_MS = 1000

export type SettlePhase = 'idle' | 'computing' | 'slow' | 'choices' | 'done' | 'done_unsaved'

interface PhaseInput {
  /** Since the Finish click; when `settled`, the moment the swipes committed. */
  elapsedMs: number
  settled?: boolean
  skipped?: boolean
  /** A swipe released during this wait was not saved. */
  failed?: boolean
  /** The user chose "keep waiting": choices stay hidden. */
  kept?: boolean
}

export function selectSettlePhase({ elapsedMs, settled = false, skipped = false, kept = false, failed = false }: PhaseInput): SettlePhase {
  if (skipped) return 'idle'
  const choices = elapsedMs >= SETTLE_CHOICES_MS && !kept
  // The completion line only answers choices that were on screen.
  if (settled) return choices ? (failed ? 'done_unsaved' : 'done') : 'idle'
  if (choices) return 'choices'
  return elapsedMs >= SETTLE_SLOW_MS ? 'slow' : 'computing'
}

type Settler = Pick<ReturnType<typeof createSwipeSettler>, 'pending' | 'wait' | 'failures'>

export function createSettleWait(settler: Settler, {
  slowMs = SETTLE_SLOW_MS, choicesMs = SETTLE_CHOICES_MS, doneMs = SETTLE_DONE_MS,
} = {}) {
  let phase: SettlePhase = 'idle'
  let current: Promise<void> | null = null
  let resolveCurrent = () => {}
  let kept = false
  let skipped = false
  let generation = 0
  let timers: ReturnType<typeof setTimeout>[] = []
  const listeners = new Set<() => void>()

  function setPhase(next: SettlePhase) {
    if (next === phase) return
    phase = next
    listeners.forEach(l => l())
  }
  function clearTimers() {
    timers.forEach(clearTimeout)
    timers = []
  }
  function finish() {
    clearTimers()
    current = null
    setPhase('idle')
    resolveCurrent()
  }

  return {
    getPhase: () => phase,
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    start(): Promise<void> {
      if (current) return current
      if (settler.pending === 0) { skipped = false; return Promise.resolve() }
      // Already skipped and the same swipes are still in flight.
      if (skipped) return Promise.resolve()
      const id = ++generation
      kept = false
      const promise = new Promise<void>(resolve => { resolveCurrent = resolve })
      current = promise
      const failuresAtStart = settler.failures
      setPhase('computing')
      timers = [
        setTimeout(() => setPhase(selectSettlePhase({ elapsedMs: SETTLE_SLOW_MS, kept })), slowMs),
        setTimeout(() => setPhase(selectSettlePhase({ elapsedMs: SETTLE_CHOICES_MS, kept })), choicesMs),
      ]
      settler.wait({ timeoutMs: null }).then(() => {
        if (id !== generation) return
        if (skipped) { skipped = false; return }
        clearTimers()
        if (phase !== 'choices') { finish(); return }
        setPhase(settler.failures > failuresAtStart ? 'done_unsaved' : 'done')
        timers = [setTimeout(finish, doneMs)]
      })
      return promise
    },
    keepWaiting() {
      if (phase !== 'choices') return
      kept = true
      setPhase('slow')
    },
    skip() {
      if (phase !== 'choices') return
      console.warn('[reportPath:settleWait.skip] user did not wait for in-flight swipes')
      skipped = true
      finish()
    },
  }
}
