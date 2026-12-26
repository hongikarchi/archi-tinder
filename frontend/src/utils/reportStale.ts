/**
 * utils/reportStale.ts
 * Persona report staleness helpers. The server flags the board `report_stale`;
 * the owner sees a notice and a manual regenerate button (no auto-regenerate on open).
 */

/**
 * Swipe session just completed (incl. a board resumed via "continue exploring").
 * Regenerate the persona report (+ image) only when a report ALREADY existed for
 * the board and the liked set grew during this session. A first generation
 * (`hadReport` false) keeps the normal non-regenerate path.
 *  - pendingLikes: likes whose POST has not committed (the user did not wait).
 *    The server flag cannot include them yet, so they force regeneration.
 *  - reportStale: `board.report_stale` re-fetched after the swipes (true = server
 *    says the liked set no longer matches the report). null/undefined = unknown.
 *  - newLikes: likes recorded since the session was resumed. Local fallback only:
 *    used when the server flag is unknown (fetch failed) or the report is legacy
 *    (no source_signature, which the server never flags stale).
 *  - reportSigned: the fetched report carries a source_signature, so a non-null
 *    reportStale is authoritative (false beats a stale local like counter).
 */
export function shouldRegenerateAfterSession({ hadReport, newLikes = 0, reportStale = null, reportSigned = false, pendingLikes = 0 }: { hadReport?: boolean; newLikes?: number; reportStale?: boolean | null; reportSigned?: boolean; pendingLikes?: number }) {
  if (!hadReport) return false
  if (pendingLikes > 0) return true
  if (reportStale === true) return true
  if (reportStale === false && reportSigned) return false
  return newLikes > 0
}

/**
 * Whether the swipe-end flow must re-fetch the board before deciding between
 * first generation and regeneration. A fresh temp board that has neither a local
 * report nor image cannot own a server report, so it skips the fetch (and its
 * first generation is not delayed). Any other board might have been resumed.
 */
export function shouldFetchBoardBeforeReport(project?: any): boolean {
  if (!project) return false
  return !(project.isTemp === true && !project.finalReport && !project.reportImage)
}

/**
 * Whether the swipe-end flow may reset the local like counter. Only when the
 * report is known fresh: a generation succeeded, or nothing was needed AND the
 * board state was actually fetched (a failed fetch is unknown, not "no changes").
 */
export function isReportKnownFresh({ generating, generated, fetchFailed = false }: { generating: boolean; generated: boolean; fetchFailed?: boolean }): boolean {
  return generating ? generated : !fetchFailed
}

/** Board name from a fresh GET /projects/:id/ payload, or null (fetch failed / blank). */
export function pickServerBoardName(fetched?: any): string | null {
  const name = fetched && typeof fetched.name === 'string' ? fetched.name.trim() : ''
  return name || null
}

/** Distinct liked building ids on a board payload (entries are {id,intensity} or legacy strings). */
export function countDistinctLiked(board?: any): number {
  const ids = Array.isArray(board?.liked_ids) ? board.liked_ids : []
  const set = new Set<string>()
  for (const item of ids) {
    const id = item && typeof item === 'object' ? item.id : item
    if (id !== undefined && id !== null && id !== '') set.add(String(id))
  }
  return set.size
}

/**
 * Distinct liked cards on a local project (`likedBuildings`, keyed by `image_id`),
 * or undefined when unknown (not an array / a card without an id). Sent to the
 * server as `client_liked_count`; omit the field when undefined.
 */
export function countDistinctLikedCards(cards?: any, extra = 0): number | undefined {
  if (!Array.isArray(cards)) return undefined
  const set = new Set<string>()
  for (const c of cards) {
    const id = c?.image_id ?? c?.id
    if (id === undefined || id === null || id === '') return undefined
    set.add(String(id))
  }
  return set.size + Math.max(0, extra)
}

/**
 * `client_liked_count` for a swipe-end regeneration. A resumed board's local
 * cards hold only this session's likes, so the fetched board (+ likes still
 * saving) can be the larger, truer number. undefined = unknown (omit).
 */
export function regenClientLikedCount({ cards, extraLikes = 0, board, pendingLikes = 0 }: { cards?: any; extraLikes?: number; board?: any; pendingLikes?: number }): number | undefined {
  const local = countDistinctLikedCards(cards, extraLikes)
  const server = board ? countDistinctLiked(board) + pendingLikes : 0
  if (local === undefined) return server || undefined
  return Math.max(local, server)
}

/**
 * Why a report is stale: buildings 'added', 'removed', or 'changed'
 * (swap, or legacy report without `source_count`).
 */
export function staleReason({ likedCount, report }: { likedCount: number; report?: { source_count?: any } | null }): 'added' | 'removed' | 'changed' {
  const src = report?.source_count
  if (!Number.isInteger(src) || !Number.isFinite(likedCount)) return 'changed'
  if (likedCount > src) return 'added'
  if (likedCount < src) return 'removed'
  return 'changed'
}
