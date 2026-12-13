/**
 * utils/reportJobs.ts
 * Shared in-flight store for persona-report generation (sibling of reportImageJobs).
 *
 * Several independent triggers can generate the same board's report (swipe-end in
 * App, the results page repair, the board page auto-generate, the manual
 * regenerate button). Without coordination each one sends its own paid LLM call
 * and only the server lock stops duplicates. This store keeps at most one
 * generate POST per board at a time:
 *  - generate(id)   first generation; joins ANY in-flight generation for the board.
 *  - regenerate(id) joins a running regeneration; if a FIRST generation is running
 *    it waits for it to settle (failure ignored) and then starts exactly one
 *    regeneration (the user's explicit regenerate intent is never swallowed).
 * `afterSuccess` (regenerate leader only) runs once when the new report has
 * landed; it runs even if the caller unmounted. It must NOT be used to regenerate
 * the persona image: the image is regenerated only by the owner's refresh button.
 *
 * regenFailed(id) is true when the last regeneration failed (an older report is
 * still what the user sees) and stays so until a regeneration succeeds. A 'first'
 * run never clears it: with a report on the server it just returns the old one.
 */
type Kind = 'first' | 'regen'

export function createReportJobs(generate: (id: string, opts: { regenerate: boolean, clientLikedCount?: number }) => Promise<any>) { // TODO(ts): response shape
  const inflight = new Map<string, { kind: Kind, p: Promise<any> }>()
  const waiting = new Map<string, Promise<any>>()   // regenerate() calls queued behind a first generation

  const failed = new Set<string>()
  const listeners = new Set<() => void>()
  const notify = () => listeners.forEach(l => l())

  function start(id: string, kind: Kind, afterSuccess?: (data: any) => void, clientLikedCount?: number) {
    const p: Promise<any> = Promise.resolve()
      .then(() => generate(id, clientLikedCount === undefined
        ? { regenerate: kind === 'regen' }
        : { regenerate: kind === 'regen', clientLikedCount }))
      .then(data => {
        if (afterSuccess && data?.final_report) {
          try { afterSuccess(data) } catch (e) { console.error('[reportJobs] afterSuccess failed:', e) }
        }
        record(!data?.final_report)
        return data
      }, err => {
        record(true)
        throw err
      })
      .finally(() => {
        if (inflight.get(id)?.p !== p) return
        inflight.delete(id)
        notify()
      })
    // Outcome of a regeneration; ignored when the store was reset meanwhile.
    function record(isFailure: boolean) {
      if (kind !== 'regen' || inflight.get(id)?.p !== p) return
      if (isFailure) failed.add(id)
      else failed.delete(id)
    }
    inflight.set(id, { kind, p })
    notify()
    return p
  }

  const api = {
    /** First generation. Joins any in-flight generation; all joiners see the same outcome. */
    generate(id: string, { clientLikedCount }: { clientLikedCount?: number } = {}): Promise<any> {
      if (!id) return Promise.reject(new Error('missing project id'))
      const cur = inflight.get(id)
      if (cur) return cur.p
      return start(id, 'first', undefined, clientLikedCount)
    },
    /** Resolves with the response; rejects like `generate` (all joiners see the same outcome). */
    regenerate(id: string, { afterSuccess, clientLikedCount }: { afterSuccess?: (data: any) => void, clientLikedCount?: number } = {}): Promise<any> {
      if (!id) return Promise.reject(new Error('missing project id'))
      const cur = inflight.get(id)
      if (cur?.kind === 'regen') return cur.p
      if (cur) {
        const queued = waiting.get(id)
        if (queued) return queued
        const w = cur.p.catch(() => {}).then(() => {
          waiting.delete(id)
          return api.regenerate(id, { afterSuccess, clientLikedCount })
        })
        waiting.set(id, w)
        return w
      }
      return start(id, 'regen', afterSuccess, clientLikedCount)
    },
    /** True only while a REGENERATION is in flight (not a first generation). */
    isRegenerating(id: string) { return inflight.get(id)?.kind === 'regen' },
    regenFailed(id: string) { return failed.has(id) },
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    reset() { inflight.clear(); waiting.clear(); failed.clear(); notify() },
  }
  return api
}
