/**
 * utils/discardableBoard.ts
 * May an abandoned swipe board be deleted? Shared by swipe exit and the /search
 * re-entry cleanup. Local likes can be empty for a board that has likes (resume,
 * failed card fetch), so only the server's GET /projects/<id>/ body can confirm.
 * Anything missing, unexpected or failing keeps the board.
 */
import { createInflight } from './inflight.ts'

export function isDiscardableBoard(board: any): boolean {
  return board?.is_temp === true
    && Array.isArray(board.liked_ids)
    && board.liked_ids.length === 0
    && board.final_report === null
}

interface Deps {
  getBoard: (backendId: string) => Promise<any>
  deleteBoard: (backendId: string) => Promise<unknown>
}

/**
 * Returns `discard(project, pendingLikes)`, resolving true only when the board
 * was deleted. Concurrent calls for one board share a single check + DELETE.
 * `pendingLikes` = likes still saving, not yet in `project.likedBuildings`.
 */
export function createBoardDiscarder({ getBoard, deleteBoard }: Deps) {
  const inflight = createInflight<boolean>()
  return function discard(project: any, pendingLikes = 0): Promise<boolean> {
    const backendId = project?.backendId
    const localLikes = (project?.likedBuildings?.length ?? 0) + pendingLikes
    if (!backendId || localLikes > 0) return Promise.resolve(false)
    return inflight.join(String(backendId), async () => {
      try {
        if (!isDiscardableBoard(await getBoard(backendId))) return false
        await deleteBoard(backendId)
        return true
      } catch (err) {
        console.error(`[discardBoard] project=${backendId}`, err)
        return false
      }
    }, undefined).promise
  }
}
