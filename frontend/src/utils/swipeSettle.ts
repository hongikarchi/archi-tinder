/**
 * utils/swipeSettle.js
 * Pure waiter registry for "all in-flight swipe POSTs have committed".
 * Report generation must not start before the last like is stored server-side,
 * otherwise the report is built from a liked set that misses it (stale at birth).
 *
 * `wait({ excluding })` never rejects. It resolves `true` when the pending counter
 * is (or drops to) `<= excluding`, or `false` after `timeoutMs` (resolves anyway).
 * `wait({ timeoutMs: null })` has no cap of its own: it relies on every pending
 * unit being released, which the swipe request's own deadline guarantees. `excluding` = number of pending units the caller itself owns
 * (e.g. 1 for the swipe whose response is being handled), so it waits only for
 * OTHER in-flight swipes. Callers may ignore the boolean. Timers/waiters are
 * cleaned up on every resolution path.
 */
export const SWIPE_SETTLE_TIMEOUT_MS = 8000

interface Waiter {
  resolve: (settled: boolean) => void
  timer: ReturnType<typeof setTimeout> | null
  threshold: number
}

export function createSwipeSettler({ timeoutMs = SWIPE_SETTLE_TIMEOUT_MS }: { timeoutMs?: number } = {}) {
  let pending = 0
  let failures = 0
  const waiters = new Set<Waiter>()

  function release(w: Waiter, settled: boolean) {
    if (!waiters.has(w)) return
    waiters.delete(w)
    clearTimeout(w.timer)
    w.resolve(settled)
  }

  return {
    increment() { pending += 1; return pending },
    /** `failed`: this unit is released without its swipe having been saved. */
    decrement({ failed = false }: { failed?: boolean } = {}) {
      if (failed) failures += 1
      pending = Math.max(0, pending - 1)
      ;[...waiters].forEach(w => { if (pending <= w.threshold) release(w, true) })
      return pending
    },
    get pending() { return pending },
    get failures() { return failures },
    get waiterCount() { return waiters.size },
    wait({ excluding = 0, timeoutMs: capMs = timeoutMs }: { excluding?: number; timeoutMs?: number | null } = {}): Promise<boolean> {
      if (pending <= excluding) return Promise.resolve(true)
      return new Promise<boolean>(resolve => {
        const w: Waiter = { resolve, timer: null, threshold: excluding }
        if (capMs !== null) w.timer = setTimeout(() => release(w, false), capMs)
        waiters.add(w)
      })
    },
  }
}
