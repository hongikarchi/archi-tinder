import { preloadPhoto } from './preloadPhoto.ts'

export const DECK_CACHE_KEY = 'discovery_deck_v4' // v4: added gallery_srcset field (FRONT-UX-14-FIX) — invalidate pre-change cached decks
const DECK_CACHE_TTL_MS = 30 * 60 * 1000  // 30 min
export const DRAFT_ID_KEY = 'discovery_draft_id'
export const DRAFT_LIKES_KEY = 'discovery_draft_likes'
const SEEN_IDS_KEY = 'discovery_seen_ids'
// Feature B: persists across page refresh within same session
export const CONTINUE_AFTER_TRIGGER_KEY = 'discovery_continue_after_trigger'

export const TRIGGER_CARD_ID = '__taste_trigger__'

// Resolves when the card's image is decoded/loaded, or after maxMs. Never rejects.
export function waitForCardImage(card, maxMs) {
  const ready = preloadPhoto(card?.image_url, card?.image_srcset, { lookAhead: false })
  let timer: ReturnType<typeof setTimeout>
  const timeout = new Promise<void>(resolve => { timer = setTimeout(resolve, maxMs) })
  return Promise.race([ready, timeout]).finally(() => clearTimeout(timer))
}

export function loadDeckCache() {
  try {
    const raw = sessionStorage.getItem(DECK_CACHE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed.ts || Date.now() - parsed.ts > DECK_CACHE_TTL_MS) return null
    if (!Array.isArray(parsed.deck) || parsed.deck.length === 0) return null
    return parsed
  } catch {
    return null
  }
}

export function loadSeenIds() {
  try {
    const raw = sessionStorage.getItem(SEEN_IDS_KEY)
    if (!raw) return new Set()
    return new Set(JSON.parse(raw))
  } catch {
    return new Set()
  }
}

export function saveSeenIds(set) {
  try {
    sessionStorage.setItem(SEEN_IDS_KEY, JSON.stringify([...set]))
  } catch { /* quota exceeded — ignore */ }
}

export function getCardId(card) {
  return card?.canonical_bld_id || card?.image_id || card?.building_id || null
}

export function isTriggerCard(card) {
  return card?.canonical_bld_id === TRIGGER_CARD_ID || card?.__trigger === true
}

// Helper: wipe all Discovery draft sessionStorage keys and return cleared defaults.
// Called on tab re-entry (SPA remount) to force a fresh draft start.
export function _clearDraftSessionStorage() {
  sessionStorage.removeItem(DRAFT_ID_KEY)
  sessionStorage.removeItem(DRAFT_LIKES_KEY)
  sessionStorage.removeItem(DECK_CACHE_KEY)
  sessionStorage.removeItem(SEEN_IDS_KEY)
  sessionStorage.removeItem(CONTINUE_AFTER_TRIGGER_KEY)
}
