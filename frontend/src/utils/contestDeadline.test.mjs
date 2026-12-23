/**
 * utils/contestDeadline.test.mjs — node --test src/utils/contestDeadline.test.mjs
 * D-day is a KST calendar-date difference, independent of the device timezone.
 */
import { test, describe } from 'node:test'
import assert from 'node:assert/strict'

import {
  nextDeadline,
  ddayKst,
  isClosed,
  formatKstDateTime,
  formatKstDate,
  isoToKstInputValue,
  kstInputValueToIso,
  deadlineReminderCopy,
  contestStatus,
  contestScheduleDate,
  contestDday,
  isNewContest,
  groupContestsByTab,
  resolveContestTab,
  formatKstShortDate,
} from './contestDeadline.ts'

const d = s => new Date(s)

describe('ddayKst — KST calendar-date based', () => {
  const deadline = d('2026-10-14T17:00:00+09:00')

  test('KST 10/13 23:59 -> 1', () => {
    assert.equal(ddayKst(deadline, d('2026-10-13T14:59:00Z')), 1)
  })
  test('KST 10/14 00:00 -> 0 (midnight boundary)', () => {
    assert.equal(ddayKst(deadline, d('2026-10-13T15:00:00Z')), 0)
  })
  test('KST 10/14 16:59 -> 0 (same day, before the deadline)', () => {
    assert.equal(ddayKst(deadline, d('2026-10-14T07:59:00Z')), 0)
  })
  test('KST 10/15 00:00 -> -1', () => {
    assert.equal(ddayKst(deadline, d('2026-10-14T15:00:00Z')), -1)
  })
  test('UTC date and KST date differ on both sides -> 0', () => {
    // deadline 18:00 KST = 09:00Z (same UTC date); now = 16:00Z on 10/27 = KST 10/28 01:00
    assert.equal(ddayKst(d('2026-10-28T18:00:00+09:00'), d('2026-10-27T16:00:00Z')), 0)
    // deadline 01:00 KST 10/28 = 16:00Z on 10/27 (UTC date earlier); now 10/27 20:00Z = KST 10/28 05:00
    assert.equal(ddayKst(d('2026-10-28T01:00:00+09:00'), d('2026-10-27T20:00:00Z')), 0)
  })
  test('invalid input -> null', () => {
    assert.equal(ddayKst('nope', new Date()), null)
  })
})

describe('정림 row — apply -> submission switch', () => {
  const junglim = {
    apply_deadline: '2027-01-04T23:59:00+09:00',
    submission_deadline: '2027-01-11T23:59:00+09:00',
  }
  const at = now => {
    const nd = nextDeadline(junglim, d(now))
    return { kind: nd.kind, dday: ddayKst(nd.at, d(now)), closed: isClosed(junglim, d(now)) }
  }

  test('well before -> apply', () => {
    assert.equal(at('2026-12-01T12:00:00+09:00').kind, 'apply')
  })
  test('01/04 23:58 -> apply, D-day 0', () => {
    const r = at('2027-01-04T23:58:00+09:00')
    assert.equal(r.kind, 'apply')
    assert.equal(r.dday, 0)
    assert.equal(r.closed, false)
  })
  test('01/05 00:00 -> submission, D-6', () => {
    const r = at('2027-01-05T00:00:00+09:00')
    assert.equal(r.kind, 'submission')
    assert.equal(r.dday, 6)
    assert.equal(r.closed, false)
  })
  test('01/12 00:00 -> submission, -1, closed', () => {
    const r = at('2027-01-12T00:00:00+09:00')
    assert.equal(r.kind, 'submission')
    assert.equal(r.dday, -1)
    assert.equal(r.closed, true)
  })
})

describe('nextDeadline — no apply deadline', () => {
  test('apply_deadline null -> submission', () => {
    const c = { apply_deadline: null, submission_deadline: '2026-12-28T18:00:00+09:00' }
    const nd = nextDeadline(c, d('2026-10-10T00:00:00Z'))
    assert.equal(nd.kind, 'submission')
    assert.equal(nd.at.toISOString(), '2026-12-28T09:00:00.000Z')
  })
  test('missing submission -> null', () => {
    assert.equal(nextDeadline({}, new Date()), null)
  })
})

describe('isClosed', () => {
  const c = { submission_deadline: '2026-10-14T17:00:00+09:00' }
  test('open before, closed at and after the instant', () => {
    assert.equal(isClosed(c, d('2026-10-14T07:59:59Z')), false)
    assert.equal(isClosed(c, d('2026-10-14T08:00:00Z')), true)
    assert.equal(isClosed(c, d('2026-10-15T00:00:00Z')), true)
  })
})

describe('formatting — always KST', () => {
  test('ko / en date-time', () => {
    assert.equal(formatKstDateTime('2026-10-28T09:00:00Z', 'ko'), '2026.10.28 (수) 18:00')
    assert.equal(formatKstDateTime('2026-10-28T09:00:00Z', 'en'), 'Wed, Oct 28, 2026, 18:00 KST')
  })
  test('crosses the date line into the next KST day', () => {
    assert.equal(formatKstDateTime('2026-10-27T16:00:00Z', 'ko'), '2026.10.28 (수) 01:00')
  })
  test('date-only strings are KST calendar dates', () => {
    assert.equal(formatKstDate('2026-11-02', 'ko'), '2026.11.02 (월)')
    assert.equal(formatKstDate('2026-11-02', 'en'), 'Mon, Nov 2, 2026')
  })
  test('invalid -> empty string', () => {
    assert.equal(formatKstDateTime('garbage', 'ko'), '')
    assert.equal(formatKstDate(null, 'ko'), '')
  })
})

describe('device timezone independence', () => {
  const original = process.env.TZ
  const run = () => {
    const c = {
      apply_deadline: '2027-01-04T23:59:00+09:00',
      submission_deadline: '2027-01-11T23:59:00+09:00',
    }
    const out = []
    for (const now of [
      '2026-10-13T14:59:00Z', '2026-10-13T15:00:00Z', '2026-10-14T07:59:00Z', '2026-10-14T15:00:00Z',
      '2027-01-04T23:58:00+09:00', '2027-01-05T00:00:00+09:00', '2027-01-12T00:00:00+09:00',
    ]) {
      const nd = nextDeadline(c, d(now))
      out.push([nd.kind, ddayKst(nd.at, d(now)), isClosed(c, d(now))])
    }
    out.push(ddayKst(d('2026-10-14T17:00:00+09:00'), d('2026-10-13T14:59:00Z')))
    out.push(ddayKst(d('2026-10-28T18:00:00+09:00'), d('2026-10-27T16:00:00Z')))
    out.push(formatKstDateTime('2026-10-27T16:00:00Z', 'ko'))
    out.push(formatKstDate('2026-11-02', 'en'))
    return JSON.stringify(out)
  }

  test('identical results under America/Los_Angeles, Asia/Seoul, UTC, Pacific/Kiritimati', () => {
    try {
      const results = ['America/Los_Angeles', 'Asia/Seoul', 'UTC', 'Pacific/Kiritimati'].map(tz => {
        process.env.TZ = tz
        return run()
      })
      for (const r of results) assert.equal(r, results[0])
    } finally {
      if (original === undefined) delete process.env.TZ
      else process.env.TZ = original
    }
  })
})

describe('KST datetime-local conversion', () => {
  test('isoToKstInputValue renders the KST wall clock', () => {
    assert.equal(isoToKstInputValue('2026-10-28T09:00:00Z'), '2026-10-28T18:00')
    assert.equal(isoToKstInputValue('2026-10-28T18:00:00+09:00'), '2026-10-28T18:00')
    // UTC date differs from KST date
    assert.equal(isoToKstInputValue('2026-10-27T16:30:00Z'), '2026-10-28T01:30')
  })
  test('isoToKstInputValue: empty / invalid -> empty string', () => {
    assert.equal(isoToKstInputValue(null), '')
    assert.equal(isoToKstInputValue(''), '')
    assert.equal(isoToKstInputValue('nope'), '')
  })
  test('kstInputValueToIso attaches an explicit +09:00 offset', () => {
    assert.equal(kstInputValueToIso('2026-10-28T18:00'), '2026-10-28T18:00:00+09:00')
    assert.equal(kstInputValueToIso('2026-10-28T18:00:30'), '2026-10-28T18:00:30+09:00')
    assert.equal(new Date(kstInputValueToIso('2026-10-28T18:00')).toISOString(), '2026-10-28T09:00:00.000Z')
  })
  test('kstInputValueToIso: empty / invalid -> null', () => {
    assert.equal(kstInputValueToIso(''), null)
    assert.equal(kstInputValueToIso(null), null)
    assert.equal(kstInputValueToIso('2026-10-28'), null)
    assert.equal(kstInputValueToIso('2026-02-30T10:00'), null)
    assert.equal(kstInputValueToIso('2026-10-28T24:00'), null)
  })
  test('round trip is stable', () => {
    const v = '2026-12-31T23:59'
    assert.equal(isoToKstInputValue(kstInputValueToIso(v)), v)
  })
  test('identical under non-KST process timezones', () => {
    const original = process.env.TZ
    try {
      const out = ['America/Los_Angeles', 'Asia/Seoul', 'UTC', 'Pacific/Kiritimati'].map(tz => {
        process.env.TZ = tz
        return JSON.stringify([
          isoToKstInputValue('2026-10-27T16:30:00Z'),
          kstInputValueToIso('2026-10-28T01:30'),
          new Date(kstInputValueToIso('2026-10-28T01:30')).getTime(),
        ])
      })
      for (const r of out) assert.equal(r, out[0])
      assert.equal(JSON.parse(out[0])[0], '2026-10-28T01:30')
    } finally {
      if (original === undefined) delete process.env.TZ
      else process.env.TZ = original
    }
  })
})

describe('deadlineReminderCopy — inbox copy from the reminder payload (#488)', () => {
  test('days_left drives the copy: today / tomorrow / N days', () => {
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 1, days_left: 0 }), { key: 'contestDeadlineToday' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'apply', stage: 1, days_left: 0 }), { key: 'contestDeadlineApplyToday' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 1, days_left: 1 }), { key: 'contestDeadline1' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'apply', stage: 7, days_left: 3 }), { key: 'contestDeadlineApplyDays', days: 3 })
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 7, days_left: 7 }), { key: 'contestDeadlineDays', days: 7 })
  })

  test('rows without days_left keep the stage copy', () => {
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 7 }), { key: 'contestDeadline7' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'apply', stage: 1 }), { key: 'contestDeadlineApply1' })
  })

  test('bad days_left falls back to stage; unknown kind / stage is generic', () => {
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 7, days_left: 9 }), { key: 'contestDeadline7' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 7, days_left: '3' }), { key: 'contestDeadline7' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'deadline', stage: 3 }), { key: 'contestDeadline' })
    assert.deepEqual(deadlineReminderCopy({ kind: 'other', stage: 1, days_left: 0 }), { key: 'contestDeadline' })
    assert.deepEqual(deadlineReminderCopy(null), { key: 'contestDeadline' })
  })
})


// ── List tabs ───────────────────────────────────────────────────────────
// now = 2026-12-17 12:00 KST
const NOW = d('2026-12-17T12:00:00+09:00')
const c = (o) => ({ id: 1, submission_deadline: '2027-03-01T18:00:00+09:00', ...o })

describe('contestStatus', () => {
  test('D-7 is soon, D-8 is open (KST calendar days)', () => {
    assert.equal(contestStatus(c({ submission_deadline: '2026-12-24T00:30:00+09:00' }), NOW), 'soon')
    assert.equal(contestStatus(c({ submission_deadline: '2026-12-24T23:59:00+09:00' }), NOW), 'soon')
    assert.equal(contestStatus(c({ submission_deadline: '2026-12-25T00:00:00+09:00' }), NOW), 'open')
  })

  test('D-DAY is soon until the instant passes, then closed', () => {
    const contest = c({ submission_deadline: '2026-12-17T18:00:00+09:00' })
    assert.equal(contestStatus(contest, NOW), 'soon')
    assert.equal(contestStatus(contest, d('2026-12-17T17:59:59+09:00')), 'soon')
    assert.equal(contestStatus(contest, d('2026-12-17T18:00:00+09:00')), 'closed')
    assert.equal(contestStatus(contest, d('2026-12-17T18:00:01+09:00')), 'closed')
  })

  test('a passed apply deadline closes it even with submission still open', () => {
    const contest = c({ apply_deadline: '2026-12-10T18:00:00+09:00' })
    assert.equal(contestStatus(contest, NOW), 'closed')
    assert.deepEqual(contestScheduleDate(contest, NOW), { kind: 'apply', at: d('2026-12-10T18:00:00+09:00') })
  })

  test('apply_start_at just before / just after', () => {
    const contest = c({ apply_start_at: '2026-12-17T12:00:00+09:00' })
    assert.equal(contestStatus(contest, d('2026-12-17T11:59:59+09:00')), 'upcoming')
    assert.equal(contestStatus(contest, NOW), 'open')
  })

  test('closed wins over upcoming; upcoming wins over soon', () => {
    assert.equal(contestStatus(c({ apply_start_at: '2027-01-01T00:00:00+09:00', submission_deadline: '2026-12-01T00:00:00+09:00' }), NOW), 'closed')
    assert.equal(contestStatus(c({ apply_start_at: '2026-12-18T00:00:00+09:00', submission_deadline: '2026-12-20T00:00:00+09:00' }), NOW), 'upcoming')
  })

  test('soon follows the nearest deadline (apply first)', () => {
    assert.equal(contestStatus(c({ apply_deadline: '2026-12-20T18:00:00+09:00' }), NOW), 'soon')
  })
})

describe('contestScheduleDate / contestDday', () => {
  test('upcoming counts to apply_start_at', () => {
    const contest = c({ apply_start_at: '2026-12-31T09:00:00+09:00' })
    assert.equal(contestScheduleDate(contest, NOW).kind, 'start')
    assert.equal(contestDday(contest, NOW), 14)
  })
  test('open counts to the nearest deadline', () => {
    const contest = c({ apply_deadline: '2027-01-04T23:59:00+09:00', submission_deadline: '2027-01-11T23:59:00+09:00' })
    assert.equal(contestScheduleDate(contest, NOW).kind, 'apply')
    assert.equal(contestDday(contest, NOW), 18)
  })
  test('closed by submission is "ended" and has no D-n', () => {
    const contest = c({ submission_deadline: '2026-12-02T15:00:00+09:00' })
    assert.equal(contestScheduleDate(contest, NOW).kind, 'ended')
    assert.equal(contestDday(contest, NOW), null)
  })
  test('D-DAY is 0', () => {
    assert.equal(contestDday(c({ submission_deadline: '2026-12-17T23:00:00+09:00' }), NOW), 0)
  })
})

describe('isNewContest', () => {
  test('7-day window boundary', () => {
    assert.equal(isNewContest(c({ published_at: '2026-12-10T12:00:00+09:00' }), NOW), true)
    assert.equal(isNewContest(c({ published_at: '2026-12-10T11:59:59+09:00' }), NOW), false)
    assert.equal(isNewContest(c({ published_at: null }), NOW), false)
  })
  test('closed contests are never new', () => {
    assert.equal(isNewContest(c({ published_at: '2026-12-16T00:00:00+09:00', submission_deadline: '2026-12-16T12:00:00+09:00' }), NOW), false)
  })
})

describe('groupContestsByTab', () => {
  const rows = [
    { id: 1, submission_deadline: '2027-01-30T00:00:00+09:00', published_at: '2026-12-15T00:00:00+09:00' },
    { id: 2, submission_deadline: '2026-12-20T00:00:00+09:00', published_at: '2026-12-16T00:00:00+09:00' },
    { id: 3, submission_deadline: '2027-02-01T00:00:00+09:00', apply_start_at: '2027-01-05T00:00:00+09:00', published_at: '2026-11-01T00:00:00+09:00' },
    { id: 4, submission_deadline: '2027-02-01T00:00:00+09:00', apply_start_at: '2026-12-30T00:00:00+09:00', published_at: '2026-11-01T00:00:00+09:00' },
    { id: 5, submission_deadline: '2026-12-01T00:00:00+09:00', published_at: '2026-11-01T00:00:00+09:00' },
    { id: 6, submission_deadline: '2027-02-01T00:00:00+09:00', apply_deadline: '2026-12-15T00:00:00+09:00', published_at: '2026-11-01T00:00:00+09:00' },
  ]
  const g = groupContestsByTab(rows, NOW)
  const ids = (list) => list.map(r => r.id)
  test('new: latest published first, also listed in its status tab', () => {
    assert.deepEqual(ids(g.new), [2, 1])
  })
  test('open: soon + open by nearest deadline', () => {
    assert.deepEqual(ids(g.open), [2, 1])
  })
  test('upcoming: earliest start first', () => {
    assert.deepEqual(ids(g.upcoming), [4, 3])
  })
  test('closed: most recently closed first (apply-closed uses its apply deadline)', () => {
    assert.deepEqual(ids(g.closed), [6, 5])
  })
})

describe('resolveContestTab', () => {
  test('valid param wins, else new, else open when new is empty', () => {
    assert.equal(resolveContestTab('closed', 0), 'closed')
    assert.equal(resolveContestTab('bogus', 2), 'new')
    assert.equal(resolveContestTab(null, 0), 'open')
  })
})

describe('formatKstShortDate', () => {
  test('ko / en, KST date', () => {
    assert.equal(formatKstShortDate('2026-12-28T00:30:00+09:00', 'ko'), '12.28 (월)')
    assert.equal(formatKstShortDate('2026-12-27T15:30:00Z', 'ko'), '12.28 (월)')
    assert.equal(formatKstShortDate('2027-01-04T23:59:00+09:00', 'en'), 'Jan 4 (Mon)')
  })
})
