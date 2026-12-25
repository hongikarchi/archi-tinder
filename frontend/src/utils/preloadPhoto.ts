/**
 * Ask for a photo before it is shown. The source CDN makes the resized version
 * on the first request (~2 s), so an <img> that asks only when visible waits.
 *
 * `srcset` must be the one the <img> renders: with it the browser picks the same
 * candidate here as there; without it the preload can warm a URL nobody uses.
 *
 * Look-ahead requests (the default) are low priority and skipped in the
 * browser's data-saver mode. Pass `lookAhead: false` for the photo the user is
 * waiting for now.
 *
 * Resolves true once the photo is ready to paint (or failed), false when nothing
 * was asked for (no url, or skipped). Never rejects.
 */
const requested = new Map<string, Promise<boolean>>()

export function preloadPhoto(url?: string | null, srcset?: string | null, { lookAhead = true } = {}): Promise<boolean> {
  if (!url) return Promise.resolve(false)
  const known = requested.get(url)
  if (known) return known
  if (lookAhead && (navigator as { connection?: { saveData?: boolean } }).connection?.saveData) return Promise.resolve(false)
  const img = new Image()
  if (lookAhead) img.fetchPriority = 'low'
  if (srcset) img.srcset = srcset
  img.src = url
  const ready = img.decode().then(() => true, () => true)
  requested.set(url, ready)
  return ready
}
