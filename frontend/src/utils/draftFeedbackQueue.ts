// Serializes Discovery feedback while no draft id is known, so rapid swipes
// before the first response don't each create their own draft board.
// Once an id is known, calls go out immediately (no serialization).
export function createDraftFeedbackQueue(initialId: string | null = null) {
  let draftId: string | null = initialId || null
  let creating: Promise<any> | null = null
  // Every send() that has not settled yet (including ones waiting for `creating`).
  const inflight = new Set<Promise<any>>()

  async function sendInner(call: (draftId: string | null) => Promise<{ draftId?: string } | any>) {
    while (!draftId && creating) {
      try { await creating } catch { /* creator failed: proceed ourselves */ }
    }
    const id = draftId
    const p = Promise.resolve().then(() => call(id))
    if (id) {
      return p.then(res => {
        if (res?.draftId) draftId = res.draftId
        return res
      })
    }
    const tracked = p
      .then(res => {
        if (res?.draftId) draftId = res.draftId
        return res
      })
      .finally(() => { if (creating === tracked) creating = null })
    creating = tracked
    return tracked
  }

  return {
    getDraftId: () => draftId,
    setDraftId(id?: string | null) {
      draftId = id || null
      if (!draftId) creating = null
    },
    // call(draftId) -> Promise<{ draftId?: string }>
    send(call: (draftId: string | null) => Promise<{ draftId?: string } | any>) {
      const p = sendInner(call)
      inflight.add(p)
      const done = () => { inflight.delete(p) }
      p.then(done, done)
      return p
    },
    // Resolves once no send() is in flight. Never rejects, no timeout of its own
    // (each call is bounded by its request timeout). Re-checks, so a send()
    // started while waiting is awaited as well.
    async whenIdle(): Promise<void> {
      while (inflight.size > 0) {
        await Promise.allSettled([...inflight])
        // let the settle handlers (inflight.delete) run before re-checking
        await Promise.resolve()
      }
    },
  }
}
