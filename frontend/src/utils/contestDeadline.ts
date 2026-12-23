/**
 * contestDeadline.js — contest deadline math, pinned to KST (UTC+09:00).
 *
 * Decision D9 (docs/decisions/2026-10-09-contest-real-data.md): the countdown
 * tracks the NEAREST REMAINING deadline — the apply deadline while it is still
 * in the future, otherwise the submission deadline.
 *
 * All calendar math uses a fixed +09:00 offset and the UTC getters only, never
 * local-time getters or Intl with the device zone, so results are identical on
 * any machine / CI timezone (see contestDeadline.test.mjs).
 */

const KST_OFFSET_MS = 9 * 60 * 60 * 1000
const DAY_MS = 24 * 60 * 60 * 1000
const DATE_ONLY_RE = /^(\d{4})-(\d{2})-(\d{2})$/

const WEEKDAYS = {
  ko: ['일', '월', '화', '수', '목', '금', '토'],
  en: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'],
}
const MONTHS_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

type DateInput = Date | string | number | null | undefined
type Lang = 'ko' | 'en'

function toDate(value: DateInput): Date | null {
  if (value == null || value === '') return null
  const d = value instanceof Date ? value : new Date(value)
  return Number.isNaN(d.getTime()) ? null : d
}

/** Whole KST calendar-day index of an instant (days since 1970-01-01 KST). */
function kstDayNumber(date: Date) {
  return Math.floor((date.getTime() + KST_OFFSET_MS) / DAY_MS)
}

/** Calendar fields of an instant as seen on a KST wall clock. */
function kstParts(date: Date) {
  const shifted = new Date(date.getTime() + KST_OFFSET_MS)
  return {
    year: shifted.getUTCFullYear(),
    month: shifted.getUTCMonth() + 1,
    day: shifted.getUTCDate(),
    hour: shifted.getUTCHours(),
    minute: shifted.getUTCMinutes(),
    weekday: shifted.getUTCDay(),
  }
}

const pad2 = (n: number) => String(n).padStart(2, '0')

function lang(language?: string): Lang {
  return language === 'en' ? 'en' : 'ko'
}

/**
 * The deadline the countdown should track.
 * @returns {{ kind: 'apply' | 'submission', at: Date } | null}
 */
export function nextDeadline(contest: any, now: DateInput = new Date()) {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const apply = toDate(contest?.apply_deadline)
  if (apply && apply.getTime() > nowMs) return { kind: 'apply', at: apply }
  const submission = toDate(contest?.submission_deadline)
  if (!submission) return null
  return { kind: 'submission', at: submission }
}

/**
 * D-n as a KST calendar-date difference: (KST date of deadline) - (KST date of
 * now), in days. 0 on the deadline's own KST day, negative afterwards.
 */
export function ddayKst(deadline: DateInput, now: DateInput = new Date()) {
  const dl = toDate(deadline)
  const n = toDate(now)
  if (!dl || !n) return null
  return kstDayNumber(dl) - kstDayNumber(n)
}

/** True once the submission deadline instant has passed. */
export function isClosed(contest: any, now: DateInput = new Date()) {
  const submission = toDate(contest?.submission_deadline)
  const n = toDate(now)
  if (!submission || !n) return false
  return submission.getTime() <= n.getTime()
}

/** '2026.10.28 (수) 18:00' (ko) / 'Wed, Oct 28, 2026, 18:00 KST' (en), always KST. */
export function formatKstDateTime(iso: DateInput, language: string = 'ko') {
  const d = toDate(iso)
  if (!d) return ''
  const p = kstParts(d)
  const l = lang(language)
  const wd = WEEKDAYS[l][p.weekday]
  const time = `${pad2(p.hour)}:${pad2(p.minute)}`
  if (l === 'en') return `${wd}, ${MONTHS_EN[p.month - 1]} ${p.day}, ${p.year}, ${time} KST`
  return `${p.year}.${pad2(p.month)}.${pad2(p.day)} (${wd}) ${time}`
}

/**
 * '2026.10.28 (수)' (ko) / 'Wed, Oct 28, 2026' (en). Accepts an ISO instant
 * (rendered in KST) or a date-only 'YYYY-MM-DD' (already a KST calendar date).
 */
export function formatKstDate(value: DateInput, language: string = 'ko') {
  let p: { year: number; month: number; day: number; weekday: number }
  const m = typeof value === 'string' ? DATE_ONLY_RE.exec(value.trim()) : null
  if (m) {
    const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])]
    p = { year, month, day, weekday: new Date(Date.UTC(year, month - 1, day)).getUTCDay() }
  } else {
    const d = toDate(value)
    if (!d) return ''
    p = kstParts(d)
  }
  const l = lang(language)
  const wd = WEEKDAYS[l][p.weekday]
  if (l === 'en') return `${wd}, ${MONTHS_EN[p.month - 1]} ${p.day}, ${p.year}`
  return `${p.year}.${pad2(p.month)}.${pad2(p.day)} (${wd})`
}

const KST_INPUT_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/

/**
 * ISO instant -> 'YYYY-MM-DDTHH:mm' KST wall-clock string for an
 * <input type="datetime-local">, via fixed +09:00 math (never the device
 * zone). '' for empty / unparseable input.
 */
export function isoToKstInputValue(iso: DateInput) {
  const d = toDate(iso)
  if (!d) return ''
  const p = kstParts(d)
  return `${p.year}-${pad2(p.month)}-${pad2(p.day)}T${pad2(p.hour)}:${pad2(p.minute)}`
}

/**
 * datetime-local value ('YYYY-MM-DDTHH:mm[:ss]', read as a KST wall clock) ->
 * ISO string with an explicit '+09:00' offset ('2026-10-28T18:00:00+09:00').
 * null for empty or invalid input (including impossible calendar dates), so
 * the value sent to the API is never offset-ambiguous.
 */
export function kstInputValueToIso(value: unknown) {
  if (typeof value !== 'string') return null
  const m = KST_INPUT_RE.exec(value.trim())
  if (!m) return null
  const [year, month, day, hour, minute] = [m[1], m[2], m[3], m[4], m[5]].map(Number)
  const second = m[6] === undefined ? 0 : Number(m[6])
  if (hour > 23 || minute > 59 || second > 59) return null
  const check = new Date(Date.UTC(year, month - 1, day))
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return null
  return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${pad2(second)}+09:00`
}

/**
 * Inbox copy for a contest_deadline notification (#488): the i18n key under
 * notifications.sentence.* plus params. Rows carrying `days_left` (KST days to
 * the deadline when it was sent) say today / tomorrow / N days; older rows fall
 * back to the stage copy (7 days / tomorrow); anything else is the generic line.
 */
export function deadlineReminderCopy(payload: any): { key: string, days?: number } {
  const { kind, stage, days_left: daysLeft } = payload || {}
  if (kind !== 'apply' && kind !== 'deadline') return { key: 'contestDeadline' }
  const base = kind === 'apply' ? 'contestDeadlineApply' : 'contestDeadline'
  if (Number.isInteger(daysLeft) && daysLeft >= 0 && daysLeft <= 7) {
    if (daysLeft === 0) return { key: `${base}Today` }
    if (daysLeft === 1) return { key: `${base}1` }
    return { key: `${base}Days`, days: daysLeft }
  }
  if (stage === 7 || stage === 1) return { key: `${base}${stage}` }
  return { key: 'contestDeadline' }
}

// ── List tabs (신규 / 접수중 / 접수예정 / 마감) ────────────────────────────

export type ContestStatus = 'closed' | 'upcoming' | 'soon' | 'open'
export type ContestTab = 'new' | 'open' | 'upcoming' | 'closed'
export const CONTEST_TABS: ContestTab[] = ['new', 'open', 'upcoming', 'closed']

const SOON_DAYS = 7
const NEW_WINDOW_MS = 7 * DAY_MS

/**
 * List status, first match wins:
 *  1) closed   — submission deadline passed, or a separate apply deadline
 *                passed (no new applications possible)
 *  2) upcoming — apply_start_at is in the future
 *  3) soon     — nearest remaining deadline is D-7 or closer (KST days)
 *  4) open     — everything else
 */
export function contestStatus(contest: any, now: DateInput = new Date()): ContestStatus {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const apply = toDate(contest?.apply_deadline)
  if (isClosed(contest, nowMs) || (apply && apply.getTime() <= nowMs)) return 'closed'
  const start = toDate(contest?.apply_start_at)
  if (start && start.getTime() > nowMs) return 'upcoming'
  const next = nextDeadline(contest, nowMs)
  const dday = next ? ddayKst(next.at, nowMs) : null
  if (dday != null && dday <= SOON_DAYS) return 'soon'
  return 'open'
}

/**
 * The date a list row shows and what it means:
 *  upcoming -> apply_start_at ('start'); open / soon -> nearest deadline
 *  ('apply' | 'submission'); closed -> the deadline that closed it
 *  ('apply' when the apply deadline did, else 'ended' at submission).
 */
export function contestScheduleDate(contest: any, now: DateInput = new Date()) {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const status = contestStatus(contest, nowMs)
  if (status === 'upcoming') return { kind: 'start', at: toDate(contest.apply_start_at) as Date }
  if (status === 'closed') {
    const submission = toDate(contest?.submission_deadline)
    const apply = toDate(contest?.apply_deadline)
    if (submission && submission.getTime() <= nowMs) return { kind: 'ended', at: submission }
    return { kind: 'apply', at: apply as Date }
  }
  const next = nextDeadline(contest, nowMs)
  return next ? { kind: next.kind, at: next.at } : null
}

/** D-n for the list's status column: to apply_start_at when upcoming, else the nearest deadline. null when closed. */
export function contestDday(contest: any, now: DateInput = new Date()) {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const status = contestStatus(contest, nowMs)
  if (status === 'closed') return null
  const when = contestScheduleDate(contest, nowMs)
  if (!when) return null
  return Math.max(0, ddayKst(when.at, nowMs) ?? 0)
}

/** First published within the last 7 days and not closed. */
export function isNewContest(contest: any, now: DateInput = new Date()) {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const published = toDate(contest?.published_at)
  if (!published || nowMs - published.getTime() > NEW_WINDOW_MS) return false
  return contestStatus(contest, nowMs) !== 'closed'
}

const timeOf = (d: Date | null | undefined, fallback: number) => (d ? d.getTime() : fallback)

/** Rows of each tab, already sorted. A "new" row also appears in its status tab. */
export function groupContestsByTab(contests: any[], now: DateInput = new Date()): Record<ContestTab, any[]> {
  const nowMs = toDate(now)?.getTime() ?? Date.now()
  const rows = (contests || []).map(c => ({ c, status: contestStatus(c, nowMs), when: contestScheduleDate(c, nowMs) }))
  const byTime = (dir: 1 | -1, pick: (r: typeof rows[number]) => Date | null | undefined) =>
    (a: typeof rows[number], b: typeof rows[number]) => {
      const diff = dir * (timeOf(pick(a), dir * Infinity) - timeOf(pick(b), dir * Infinity))
      return diff || (Number(a.c.id) - Number(b.c.id)) * dir
    }
  return {
    new: rows.filter(r => isNewContest(r.c, nowMs))
      .sort(byTime(-1, r => toDate(r.c.published_at))).map(r => r.c),
    open: rows.filter(r => r.status === 'open' || r.status === 'soon')
      .sort(byTime(1, r => r.when?.at)).map(r => r.c),
    upcoming: rows.filter(r => r.status === 'upcoming')
      .sort(byTime(1, r => toDate(r.c.apply_start_at))).map(r => r.c),
    closed: rows.filter(r => r.status === 'closed')
      .sort(byTime(-1, r => r.when?.at)).map(r => r.c),
  }
}

/** Tab to show: a valid ?tab= value, else 신규 — or 접수중 when 신규 is empty. */
export function resolveContestTab(param: string | null | undefined, newCount: number): ContestTab {
  if (param && (CONTEST_TABS as string[]).includes(param)) return param as ContestTab
  return newCount > 0 ? 'new' : 'open'
}

/** '12.28 (월)' (ko) / 'Dec 28 (Mon)' (en), always KST. */
export function formatKstShortDate(value: DateInput, language: string = 'ko') {
  const d = toDate(value)
  if (!d) return ''
  const p = kstParts(d)
  const l = lang(language)
  const wd = WEEKDAYS[l][p.weekday]
  if (l === 'en') return `${MONTHS_EN[p.month - 1]} ${p.day} (${wd})`
  return `${p.month}.${p.day} (${wd})`
}
