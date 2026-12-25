/**
 * utils/swipeGesture.ts
 * Which pointer owns a one-finger swipe. Pure checks for the page's handlers.
 */

/**
 * May this pointerdown start a gesture? A second finger may not take over the
 * active one. A primary pointer may: the browser only names a new first finger
 * once the earlier one is gone, so the active gesture lost its end event.
 */
export function canStartGesture(
  active: { id: number } | null,
  e: { pointerId: number; isPrimary: boolean },
): boolean {
  return !active || e.isPrimary || active.id === e.pointerId
}

/**
 * Did the swipe surface itself lose the active pointer? Touch captures the
 * pressed child first, and its loss bubbles here when the drag starts.
 */
export function isGestureLost(
  active: { id: number } | null,
  e: { pointerId: number; target: unknown; currentTarget: unknown },
): boolean {
  return active?.id === e.pointerId && e.target === e.currentTarget
}
