import { callApi } from './core.ts'
import { normalizeCard } from './images.ts'
import { VerifyRequiredError } from './projects.ts'

const DISCOVERY_TIMEOUT_MS = 30000      // discovery feed can be slow on cold backend (~8s+)

export async function fetchDiscoveryFeed(bufferIds: string[] = []) {
  const queryParam = bufferIds.length > 0 ? `?buffer=${bufferIds.join(',')}` : ''
  const data = await callApi('GET', `/discovery/${queryParam}`, undefined, true, DISCOVERY_TIMEOUT_MS)
  return {
    cards: (data.cards || []).map(normalizeCard),
    tier: data.tier ?? null,
    tasteState: data.taste_state || 'cold',
  }
}

export async function discoveryFeedback(canonicalBldId: string, action: 'like' | 'dislike', draftId?: string | number | null) {
  const body: { canonical_bld_id: string, action: 'like' | 'dislike', timezone_offset_minutes: number, draft_id?: string | number } = {
    canonical_bld_id: canonicalBldId,
    action,
    timezone_offset_minutes: new Date().getTimezoneOffset(),
  }
  if (draftId) body.draft_id = draftId
  try {
    const data = await callApi('POST', '/discovery/feedback/', body)
    return {
      draftId: data.draft_id ?? null,
      draftLikeCount: data.draft_like_count ?? 0,
      draftDislikeCount: data.draft_dislike_count ?? 0,
      likeCapReached: data.like_cap_reached ?? false,
    }
  } catch (err) {
    if (err?.status === 403 && err?.data?.detail === 'verify_required') {
      const reason = err?.data?.reason || 'board_limit_reached'
      window.dispatchEvent(new CustomEvent('archithon:verify-required', { detail: { reason } }))
      throw new VerifyRequiredError(reason)
    }
    throw err
  }
}

export async function promoteToTaste(draftId?: string | number | null, { timeoutMs }: { timeoutMs?: number } = {}) {
  // Returns the session payload with card fields normalized (image_id set),
  // mirroring startSession in sessions.js so the first Taste swipe sends a
  // valid canonical_bld_id instead of undefined.
  const body: { draft_id?: string | number } = {}
  if (draftId) body.draft_id = draftId
  const result = await (timeoutMs
    ? callApi('POST', '/discovery/promote-to-taste/', body, true, timeoutMs)
    : callApi('POST', '/discovery/promote-to-taste/', body))
  return {
    ...result,
    next_image:       normalizeCard(result.next_image),
    prefetch_image:   normalizeCard(result.prefetch_image),
    prefetch_image_2: normalizeCard(result.prefetch_image_2),
  }
}
