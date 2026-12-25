/**
 * utils/loginSync.ts
 * Pure parts of App's login sync and of the /search re-entry check after it.
 * The project list endpoint never returns temp boards (`is_temp=False` filter),
 * so an unsaved report is known only to this device's local list.
 */

/**
 * Local list to start a login with. `stored` is what this device kept for the
 * user; `current` is passed only when a guest was merged into the account (the
 * guest's boards now belong to it).
 */
export function seedLoginProjects(stored: any[], current: any[] = []): any[] {
  const ids = new Set(stored.map(p => p.id))
  return [...stored, ...current.filter(p => !ids.has(p.id))]
}

/**
 * Server list + the local boards it cannot know about: temp boards, and the
 * board being worked on (opened or started while the sync was running).
 */
export function mergeSyncedProjects(prev: any[], server: any[], activeId: string | null): any[] {
  const serverIds = new Set(server.map(p => p.id))
  const onServer = (p: any) => serverIds.has(p.backendId) || serverIds.has(p.id)
  const local = prev.filter(p => p.id === activeId || (p.isTemp && !onServer(p)))
  const localIds = new Set(local.flatMap(p => [p.id, p.backendId]))
  const synced = server.filter(p => !localIds.has(p.id)).map(p => {
    // The list endpoint defers axis_scores (null here) — never clobber a
    // previously fetched non-null value with that null.
    if (p.axisScores) return p
    const old = prev.find(o => o.id === p.id)
    return old?.axisScores ? { ...p, axisScores: old.axisScores } : p
  })
  return [...synced, ...local]
}

/** Temp boards on entering /search: one finished report to offer, the rest to clean up. */
export function reentryTargets(projects: any[], keepId: string | null = null) {
  return {
    finished: projects.find(p => p.isTemp && p.finalReport && p.backendId) || null,
    abandoned: projects.filter(p => p.isTemp && !p.finalReport && p.id !== keepId),
  }
}
