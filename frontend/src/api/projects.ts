/**
 * api/projects.js
 * Project (board) CRUD, building batch-fetch, and report generation.
 */

import { callApi } from './core.ts'
import { normalizeCard } from './images.ts'
import { postUntilReady } from '../utils/postUntilReady.ts'

/**
 * Typed error thrown when the backend returns 403 with reason=board_limit_reached.
 * Callers catch this to mount VerifyGateModal instead of showing a generic error.
 */
export class VerifyRequiredError extends Error {
  reason: string
  constructor(reason: string) {
    super('verify_required')
    this.name = 'VerifyRequiredError'
    this.reason = reason
  }
}

/**
 * Shared 403 verify_required check for project write endpoints (POST/PATCH).
 * If `err` matches the backend's verify-required contract, dispatches the
 * 'archithon:verify-required' event (global VerifyGateModal listens) and
 * throws VerifyRequiredError. Otherwise returns without side effects, so the
 * caller's own catch block continues to handle/rethrow the original error.
 */
function throwIfVerifyRequired(err: any) {
  if (err?.status === 403 && err?.data?.detail === 'verify_required') {
    const reason = err?.data?.reason || 'board_limit_reached'
    window.dispatchEvent(new CustomEvent('archithon:verify-required', {
      detail: { reason },
    }))
    throw new VerifyRequiredError(reason)
  }
}

/**
 * Create a new project (board).
 * On 403 verify_required → throws VerifyRequiredError (caller must handle).
 * Also dispatches 'archithon:verify-required' event for the global VerifyGateModal.
 */
export async function createProject(body) {
  try {
    return await callApi('POST', '/projects/', body)
  } catch (err) {
    throwIfVerifyRequired(err)
    throw err
  }
}

export async function listProjects(page = 1, pageSize = 50) {
  try {
    const data = await callApi('GET', `/projects/?page=${page}&page_size=${pageSize}`)
    // Support both paginated {results, has_more} and legacy plain array
    if (Array.isArray(data)) return { results: data, has_more: false, total: data.length }
    return data
  } catch (err) {
    console.error('[api/client] listProjects failed:', err)
    return { results: [], has_more: false, total: 0 }
  }
}

export async function getProject(projectId, { throwOnError = false } = {}) {
  try {
    return await callApi('GET', `/projects/${projectId}/`)
  } catch (err) {
    console.error('[api/client] getProject failed:', err)
    if (throwOnError) throw err
    return null
  }
}

/**
 * Update (PATCH) a project. On 403 verify_required → throws VerifyRequiredError
 * (same contract/event as createProject, via the shared throwIfVerifyRequired
 * helper) so callers like SaveBoardModal's confirm-save flow surface the
 * global VerifyGateModal instead of a generic error string.
 */
export async function updateProject(projectId, fields) {
  try {
    return await callApi('PATCH', `/projects/${projectId}/`, fields)
  } catch (err) {
    throwIfVerifyRequired(err)
    console.error('[api/client] updateProject failed:', err)
    throw err
  }
}

export async function deleteProject(projectId) {
  try {
    await callApi('DELETE', `/projects/${projectId}/`)
  } catch (err) {
    console.error('[api/client] deleteProject failed:', err)
    throw err
  }
}

export async function generateReport(projectId, { regenerate = false, clientLikedCount }: { regenerate?: boolean, clientLikedCount?: number } = {}) {
  // 202 in_progress (server-side dedupe of a duplicate request) is polled, not returned.
  // clientLikedCount: liked buildings the client believes the board has; the server
  // briefly waits for late swipe writes when it sees fewer. Omitted when unknown.
  const count = Number.isInteger(clientLikedCount) && clientLikedCount >= 0 ? { client_liked_count: clientLikedCount } : null
  return postUntilReady(ctx => callApi(
    'POST', `/projects/${projectId}/report/generate/`,
    regenerate
      ? (ctx ? { regenerate: true, if_generation: ctx.basedOn, ...count } : { regenerate: true, ...count })
      : (count || undefined),
  ))
}

export async function generateReportImage(projectId, { regenerate = false, timeoutMs }: { regenerate?: boolean, timeoutMs?: number } = {}) {
  return callApi('POST', `/projects/${projectId}/report/generate-image/`, regenerate ? { regenerate: true } : undefined, true, timeoutMs)
}

/**
 * Recommended buildings for a board's persona report. Works for the owner AND
 * for viewers of a public board (the session-result endpoint is owner-only).
 * Resolves to an array of normalized ImageCard objects ([] when none).
 * Throws on network/HTTP failure — callers hide the section on error.
 */
export async function getProjectRecommendations(projectId) {
  const data = await callApi('GET', `/projects/${projectId}/recommendations/`)
  return (data?.predicted_like_images || []).map(normalizeCard).filter(Boolean)
}

/**
 * Batch-fetch building cards by IDs.
 * Returns list of normalized ImageCard objects.
 * Splits into chunks of 200 to respect the backend limit.
 */
export async function getBuildings(buildingIds) {
  if (!buildingIds?.length) return []
  const CHUNK = 200
  const chunks = []
  for (let i = 0; i < buildingIds.length; i += CHUNK) {
    chunks.push(buildingIds.slice(i, i + CHUNK))
  }
  try {
    const results = await Promise.all(
      chunks.map(chunk => callApi('POST', '/images/batch/', { canonical_bld_ids: chunk }))
    )
    return results.flat().map(normalizeCard)
  } catch (err) {
    console.error('[api/client] getBuildings failed:', err)
    return []
  }
}

/**
 * Batch-fetch building cards for board detail.
 * Returns normalized ImageCard objects (same shape as swipe cards).
 * Preserves input order via Map lookup before normalizing.
 * Chunked at 200 ids/request. `throwOnError` re-throws instead of returning [].
 */
export async function getBoardBuildings(buildingIds, { throwOnError = false } = {}) {
  if (!buildingIds?.length) return []
  // Chunk at 200 per request (same backend limit as getBuildings).
  const CHUNK = 200
  const chunks = []
  for (let i = 0; i < buildingIds.length; i += CHUNK) {
    chunks.push(buildingIds.slice(i, i + CHUNK))
  }
  try {
    const results = await Promise.all(
      chunks.map(chunk => callApi('POST', '/images/batch/', { canonical_bld_ids: chunk }))
    )
    const byId = new Map(
      results.flat().map(card => [String(card.canonical_bld_id ?? card.building_id ?? card.id), card])
    )
    return buildingIds
      .map(id => byId.get(String(id)))
      .filter(Boolean)
      .map(normalizeCard)
  } catch (err) {
    console.error('[api/client] getBoardBuildings failed:', err)
    // Callers that can show an error + retry opt in; the rest keep the empty fallback.
    if (throwOnError) throw err
    return []
  }
}

/**
 * Fetch a board's persona report image.
 *
 * Split from the board list on purpose: Project.report_image is base64 TEXT
 * (~200KB each) and the profile's board page holds up to 50, so the list ships
 * a `report_image_url` pointer and each card resolves it lazily. Same split the
 * /people feed uses (see api/people.js getBoardReportImage).
 *
 * Returns { image_data, mime_type }, or null when the board has none / is not
 * visible to the caller (backend answers 404). Callers must treat null as "no
 * image" and fall back — do not retry.
 */
export async function getProjectReportImage(projectId) {
    try {
        return await callApi('GET', `/projects/${projectId}/report-image/`)
    } catch {
        return null
    }
}
