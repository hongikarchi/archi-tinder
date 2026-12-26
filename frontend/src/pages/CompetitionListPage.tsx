/**
 * CompetitionListPage.tsx — 공모전 목록
 * Route: /competitions — Social 탭의 두 번째 세그먼트
 *
 * 설계: docs/decisions/2026-10-09-contest-real-data.md (FRONT-CONTEST-1)
 *
 * GET contests/?include_closed=1 을 읽어 [신규 / 접수중 / 접수예정 / 마감] 탭의
 * 표 목록으로 보여준다. 상태 구분·정렬은 utils/contestDeadline.ts 의 순수 함수.
 * 선택한 탭은 ?tab= 로 URL에 남고(replace), 상세에서 돌아와도 유지된다.
 * 목록을 좌우로 밀면 옆 탭으로 이동한다(탭 밑줄이 손가락을 따라온다).
 *
 * 상단 구조는 형제 화면 PeopleDiscoveryPage 와 같다
 * (PageTopControls + PageLogoHeader + SocialSegment).
 */

import { memo, useEffect, useMemo, useRef, useState } from 'react'
import type { PointerEvent as ReactPointerEvent, MouseEvent as ReactMouseEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useTranslation } from '../i18n/index.ts'
import { listContests } from '../api/contests.ts'
import { useNow } from '../hooks/useNow.ts'
import {
  CONTEST_TABS,
  contestDday,
  contestScheduleDate,
  contestStatus,
  formatKstShortDate,
  groupContestsByTab,
  resolveContestTab,
} from '../utils/contestDeadline.ts'
import type { ContestTab } from '../utils/contestDeadline.ts'
import { canStartGesture, isGestureLost } from '../utils/swipeGesture.ts'
import PageTopControls from '../components/PageTopControls.tsx'
import PageLogoHeader from '../components/PageLogoHeader.tsx'
import SocialSegment from '../components/SocialSegment.tsx'
import Tabs from '../components/Tabs.tsx'
import EmptyState from '../components/EmptyState.tsx'
import Skeleton from '../components/Skeleton.tsx'
import styles from './CompetitionListPage.module.css'

// Swipe gesture tuning.
const SLOP_PX = 8            // movement before a gesture is classified
const EDGE_IGNORE_PX = 24    // iOS Safari back-swipe zone
const COMMIT_RATIO = 0.2     // share of the width that switches the tab
const EDGE_DAMP = 0.25       // resistance past the first / last tab
const EDGE_MAX_PX = 40
const SUPPRESS_CLICK_MS = 400  // the click a drag release may still produce

type Gesture = { id: number; x: number; y: number; mode: 'pending' | 'drag' }

// Memoized: the page re-renders on every drag move, the rows do not need to.
const ContestRow = memo(function ContestRow({ contest, now, tab }: { contest: any; now: Date; tab: ContestTab }) {
  const { t, language } = useTranslation()
  const status = contestStatus(contest, now)
  const when = contestScheduleDate(contest, now)
  const dday = contestDday(contest, now)
  const scheduleText = when
    ? t(`contest.list.schedule.${when.kind}`, { date: formatKstShortDate(when.at, language) })
    : ''
  const ddayText = dday == null ? null : dday === 0 ? t('contest.ddayToday') : t('contest.dday', { d: dday })
  return (
    <li>
      <Link
        to={`/competitions/${encodeURIComponent(contest.id)}`}
        state={{ listTab: tab }}
        draggable={false}
        className={`${styles.row} ${status === 'closed' ? styles.rowClosed : ''}`}
      >
        <span className={styles.cellTitle}>
          <span className={styles.title}>{contest.title}</span>
          {contest.theme && <span className={styles.theme}>{contest.theme}</span>}
          <span className={styles.mobileMeta}>{contest.organizer}</span>
          {scheduleText && <span className={styles.mobileMeta}>{scheduleText}</span>}
        </span>
        <span className={styles.cellOrganizer}>{contest.organizer}</span>
        <span className={styles.cellSchedule}>{scheduleText}</span>
        <span className={styles.cellStatus}>
          {ddayText && (
            <span className={`${styles.dday} ${status === 'soon' ? styles.ddaySoon : ''}`}>{ddayText}</span>
          )}
          <span className={`${styles.badge} ${styles[`badge_${status}`]}`}>
            {t(`contest.list.status.${status}`)}
          </span>
        </span>
      </Link>
    </li>
  )
})

function SkeletonRows() {
  return (
    <ul className={styles.list} aria-hidden="true">
      {[0, 1, 2, 3, 4].map(i => (
        <li key={i} className={styles.row}>
          <span className={styles.cellTitle}>
            <Skeleton width="70%" height={18} />
            <span className={styles.mobileMeta}><Skeleton width="45%" height={12} /></span>
          </span>
          <span className={styles.cellOrganizer}><Skeleton width="70%" height={14} /></span>
          <span className={styles.cellSchedule}><Skeleton width="80%" height={14} /></span>
          <span className={styles.cellStatus}>
            <Skeleton width={44} height={20} />
            <Skeleton width={56} height={18} radius="var(--radius-pill)" />
          </span>
        </li>
      ))}
    </ul>
  )
}

export default function CompetitionListPage({ onLogout }) {
  const { t } = useTranslation()
  const now = useNow()
  const [searchParams, setSearchParams] = useSearchParams()
  const [status, setStatus] = useState('loading')   // 'loading' | 'error' | 'ready'
  const [contests, setContests] = useState([])
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    let cancelled = false
    listContests()
      .then(data => {
        if (cancelled) return
        setContests(Array.isArray(data?.results) ? data.results : [])
        setStatus('ready')
      })
      .catch(() => { if (!cancelled) setStatus('error') })
    return () => { cancelled = true }
  }, [reloadKey])

  function retry() {
    setStatus('loading')
    setReloadKey(k => k + 1)
  }

  const groups = useMemo(() => groupContestsByTab(contests, now), [contests, now])
  // Until the list loads, assume 신규 exists (the skeleton shows either way).
  const activeTab = resolveContestTab(searchParams.get('tab'), status === 'ready' ? groups.new.length : 1)
  const activeIndex = CONTEST_TABS.indexOf(activeTab)

  function selectTab(tab: string) {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.set('tab', tab)
      return next
    }, { replace: true })
  }

  // ── Swipe between tabs ────────────────────────────────────────────────────
  const viewportRef = useRef<HTMLDivElement>(null)
  const panelRefs = useRef<(HTMLDivElement | null)[]>([])
  const gestureRef = useRef<Gesture | null>(null)
  const suppressClickRef = useRef(false)
  const [dragX, setDragX] = useState<number | null>(null)

  // Hidden panels leave the tab order and the accessibility tree.
  useEffect(() => {
    panelRefs.current.forEach((el, i) => {
      if (el) (el as HTMLElement & { inert: boolean }).inert = i !== activeIndex
    })
  }, [activeIndex, status])

  function damp(dx: number) {
    const atStart = activeIndex === 0 && dx > 0
    const atEnd = activeIndex === CONTEST_TABS.length - 1 && dx < 0
    if (!atStart && !atEnd) return dx
    return Math.sign(dx) * Math.min(Math.abs(dx) * EDGE_DAMP, EDGE_MAX_PX)
  }

  function onPointerDown(e: ReactPointerEvent<HTMLDivElement>) {
    if (!canStartGesture(gestureRef.current, e)) return
    gestureRef.current = null
    setDragX(null)
    suppressClickRef.current = false
    if (e.pointerType === 'mouse' && e.button !== 0) return
    if (e.clientX < EDGE_IGNORE_PX) return
    gestureRef.current = { id: e.pointerId, x: e.clientX, y: e.clientY, mode: 'pending' }
  }

  function onPointerMove(e: ReactPointerEvent<HTMLDivElement>) {
    const g = gestureRef.current
    if (!g || g.id !== e.pointerId) return
    const dx = e.clientX - g.x
    const dy = e.clientY - g.y
    if (g.mode === 'pending') {
      if (Math.max(Math.abs(dx), Math.abs(dy)) < SLOP_PX) return
      if (Math.abs(dx) <= Math.abs(dy)) { gestureRef.current = null; return } // vertical scroll
      g.mode = 'drag'
      e.currentTarget.setPointerCapture?.(e.pointerId)
    }
    setDragX(damp(dx))
  }

  function endGesture(e: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) {
    const g = gestureRef.current
    if (!g || g.id !== e.pointerId) return
    gestureRef.current = null
    if (g.mode !== 'drag') return
    // A drag never doubles as a tap on the row under the finger. Cleared on
    // its own too, so a later keyboard Enter is never swallowed.
    suppressClickRef.current = true
    window.setTimeout(() => { suppressClickRef.current = false }, SUPPRESS_CLICK_MS)
    const dx = e.clientX - g.x
    const width = viewportRef.current?.clientWidth || 1
    if (!cancelled && Math.abs(dx) >= width * COMMIT_RATIO) {
      const target = activeIndex + (dx < 0 ? 1 : -1)
      if (target >= 0 && target < CONTEST_TABS.length) selectTab(CONTEST_TABS[target])
    }
    setDragX(null)
  }

  function onClickCapture(e: ReactMouseEvent<HTMLDivElement>) {
    if (!suppressClickRef.current) return
    suppressClickRef.current = false
    e.preventDefault()
    e.stopPropagation()
  }

  const width = viewportRef.current?.clientWidth || 1
  const dragOffset = dragX == null ? null : -dragX / width
  const tabs = CONTEST_TABS.map(id => ({ id, label: t(`contest.list.tab.${id}`) }))

  return (
    <div className={styles.page}>
      <PageTopControls onLogout={onLogout} />

      {/* Header — tab root, no back button (matches PeopleDiscoveryPage) */}
      <header className={styles.header}>
        <PageLogoHeader />
      </header>

      <SocialSegment active="competitions" />

      <div className={styles.tabsRow}>
        <Tabs
          className={styles.tabs}
          tabs={tabs}
          value={activeTab}
          onChange={selectTab}
          dragOffset={dragOffset}
          ariaLabel={t('contest.list.tabsAria')}
        />
      </div>

      <div className={styles.band} aria-hidden="true">
        <div className={styles.bandInner}>
          <span>{t('contest.list.col.title')}</span>
          <span className={styles.cellOrganizer}>{t('contest.list.col.organizer')}</span>
          <span className={styles.cellSchedule}>{t('contest.list.col.schedule')}</span>
          <span className={styles.bandStatus}>{t('contest.list.col.status')}</span>
        </div>
      </div>

      {status === 'ready' ? (
        <div
          ref={viewportRef}
          className={styles.viewport}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={e => endGesture(e, false)}
          onPointerCancel={e => endGesture(e, true)}
          onLostPointerCapture={e => { if (isGestureLost(gestureRef.current, e)) endGesture(e, true) }}
          onClickCapture={onClickCapture}
          onDragStart={e => e.preventDefault()}
        >
          <div
            className={`${styles.track} ${dragX != null ? styles.dragging : ''}`}
            style={{ transform: `translateX(calc(${-activeIndex * 100}% + ${dragX ?? 0}px))` }}
          >
            {CONTEST_TABS.map((tab: ContestTab, i) => (
              <div
                key={tab}
                ref={el => { panelRefs.current[i] = el }}
                className={styles.panel}
                role="tabpanel"
                aria-label={t(`contest.list.tab.${tab}`)}
              >
                {groups[tab].length === 0 ? (
                  <EmptyState title={t(`contest.list.empty.${tab}`)} />
                ) : (
                  <ul className={styles.list}>
                    {groups[tab].map(c => (
                      <ContestRow key={c.id} contest={c} now={now} tab={tab} />
                    ))}
                  </ul>
                )}
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div className={styles.viewport}>
          <div className={styles.panel}>
            {status === 'loading' && <SkeletonRows />}
            {status === 'error' && (
              <div className={styles.inlineError} role="alert">
                <p>{t('contest.list.loadError')}</p>
                <button type="button" className={styles.retryBtn} onClick={retry}>
                  {t('contest.list.retry')}
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
