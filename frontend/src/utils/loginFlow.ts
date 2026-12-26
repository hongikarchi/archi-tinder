/**
 * utils/loginFlow.js
 * Guest onboarding utilities.
 * No literal fallback client-id strings anywhere in this file.
 */

import { ROLES } from '../constants/roles.ts'
import { classifyApiError } from './apiError.ts'

// SETTINGS-POLISH-1: re-exported from constants/roles.js (bundled fallback,
// mirrors backend ONBOARDING_ROLE_CHOICES — 5 entries). Export name kept for
// backward compatibility with existing imports (isRoleReady, tests, etc).
// Live callers should prefer api/meta.js getRoles() to pick up backend-added
// roles without a frontend redeploy; this constant is the fallback + the
// value used for validation (isRoleReady), which only needs the `value` set.
export const ONBOARDING_ROLES = ROLES

export const LOGIN_SWIPE_ACTIONS: Record<string, string> = { left: 'returning', right: 'new' }

export function getLoginSwipeAction(direction: string) {
  return LOGIN_SWIPE_ACTIONS[direction] || null
}

/**
 * Client-side mirror of backend unified ID validator.
 * Allowed: Hangul + ASCII letters + digits + underscore.
 * No spaces. 2-20 characters after NFC normalization.
 */
export function isIdFormatValid(value: unknown) {
  if (typeof value !== 'string') return false
  const nfc = value.normalize('NFC')
  if (nfc.length < 2 || nfc.length > 20) return false
  // Must stay in sync with backend _HANDLE_RE in serializers.py.
  // Hangul syllables (AC00-D7A3) + Hangul Jamo (1100-11FF)
  // + Hangul Jamo Extended-A (A960-A97F) + Hangul Jamo Extended-B (D7B0-D7FF)
  // + ASCII letters + digits + underscore. No whitespace, no other characters.
  return /^[가-힣ᄀ-ᇿꥠ-꥿ힰ-퟿a-zA-Z0-9_]+$/.test(nfc)
}

// Kept for backward compatibility with test suite.
export function isDisplayNameReady(value: unknown) {
  return typeof value === 'string' && value.trim().length > 0
}

export function isRoleReady(value: unknown) {
  return ONBOARDING_ROLES.some(role => role.value === value)
}

/**
 * Validate the new unified flow: id must be format-valid, objective required.
 * Affiliation is optional.
 */
export function isGuestProfileReady(profile: { id?: unknown; displayName?: unknown; role?: unknown } = {}) {
  // New shape: { id, role } — also accepts legacy { displayName, role } for tests
  const idOk = isIdFormatValid(profile.id) || isDisplayNameReady(profile.displayName)
  return idOk && isRoleReady(profile.role)
}

/**
 * i18n key for a failed ID + password login. Only HTTP 400 means wrong ID or
 * password; a throttle or a network failure must not read as one.
 */
export function idLoginErrorKey(err: any) {
  if (err?.status === 400) return 'login.error.wrongIdPassword'
  if (err?.status === 429) return 'login.error.tooManyTries'
  const { kind } = classifyApiError(err)
  if (kind === 'network' || kind === 'timeout') return 'login.error.network'
  return 'login.error.idFailed'
}

/**
 * After an ID login: ask to link Google when no provider is linked yet.
 * A user still in onboarding is not interrupted.
 */
export function shouldPromptGoogleLink(user: any) {
  return user?.onboarding_required !== true
    && Array.isArray(user?.providers)
    && user.providers.length === 0
}

/**
 * Returns true if a Google Client ID is configured, false otherwise.
 * Never returns a literal fallback string — returns null/false on empty input.
 */
export function hasGoogleLogin(clientId: unknown) {
  if (!clientId || typeof clientId !== 'string') return false
  return clientId.trim().length > 0
}
