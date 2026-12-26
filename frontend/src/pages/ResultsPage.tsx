import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useResults } from '../hooks/useResults.ts'
import { resolveProjectBackendId } from '../utils/resolveProjectBackendId.ts'
import { useTranslation } from '../i18n/index.ts'
import { getProject } from '../api/projects.ts'
import { reportJobs } from '../hooks/useReportJobs.ts'
import { countDistinctLikedCards } from '../utils/reportStale.ts'
import ResultCards, { ResultsStage, ResultStateCard } from '../components/ResultCards.tsx'
import type { SettlePhase } from '../utils/settleWait.ts'

const REPORT_ALREADY_PRESENT = Symbol('report-already-present')

// /result/:sessionId — 3 swipeable result cards (FULL-REPORT-UI-1 WP3, #445).
// Liked buildings + recommendations live on the shared report page
// (/board/:id), reached through the closing card's CTA.
export default function ResultsPage({ projects, setProjects, onReportGenerated, awaitSwipesSettled, settleWait, getPendingLikeCards, onLogout, onRequestSave }) {
  const navigate = useNavigate()
  const { sessionId } = useParams()
  const { t } = useTranslation()
  const { error, loading, project } = useResults(sessionId, projects, setProjects)
  const backendId = resolveProjectBackendId(project)
  // A like still saving (the user chose "save now") counts: not a zero-likes board.
  const hasLikes = !!(project?.likedBuildings?.length || getPendingLikeCards?.().length)
  const settlePhase = useSyncExternalStore<SettlePhase>(settleWait.subscribe, settleWait.getPhase)

  // Auto-repair: when the report is missing (e.g. a prior generation failure),
  // fire ONE generateReport call. Guarded by a ref so it fires at most once per
  // mount — a failure surfaces an inline error + retry button instead of
  // silently retrying forever.
  const reportRepairRef = useRef(false)
  const [reportRepairError, setReportRepairError] = useState(false)
  // Latest report on the project: while this page waits for in-flight swipes, the
  // swipe-completion flow in App.jsx may have already produced the first report.
  const finalReportRef = useRef(null)
  finalReportRef.current = project?.finalReport || null
  const likedRef = useRef(null)
  likedRef.current = project?.likedBuildings

  function attemptReportRepair() {
    // No liked buildings yet → backend always 400s ('No liked buildings yet');
    // retrying can never succeed, so skip generation and fall through to the
    // neutral zero-likes card instead of a dead-end error+retry state.
    if (!backendId || project?.finalReport || reportRepairRef.current) return
    if (!hasLikes) return
    reportRepairRef.current = true
    setReportRepairError(false)
    // Wait for in-flight swipe POSTs (never rejects; ends when they commit or the
    // user picks "save now") so the report is built from a liked set that includes
    // the final like. A like still saving counts toward client_liked_count, so the
    // server can re-check for it when the user did not wait.
    const pendingLikes = getPendingLikeCards?.() || []
    Promise.resolve(awaitSwipesSettled?.())
      // A report may have landed while waiting: do not POST a second generation.
      .then(() => (finalReportRef.current ? REPORT_ALREADY_PRESENT : reportJobs.generate(backendId, { clientLikedCount: countDistinctLikedCards([...(likedRef.current || []), ...pendingLikes]) })))
      .then(data => {
        if (data === REPORT_ALREADY_PRESENT) return
        if (data?.final_report) {
          setProjects(prev => prev.map(p => (
            p.id === project.id
              ? {
                  ...p,
                  finalReport: data.final_report,
                  ...(data.axis_scores ? { axisScores: data.axis_scores } : {}),
                }
              : p
          )))
          onReportGenerated?.(project, data)
        } else {
          console.error(`[reportPath:ResultsPage.repair] project=${backendId} response had no final_report`)
          setReportRepairError(true)
        }
      })
      .catch(err => {
        console.error(`[reportPath:ResultsPage.repair] project=${backendId}`, err)
        setReportRepairError(true)
      })
  }

  useEffect(() => {
    attemptReportRepair()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backendId, project?.finalReport, hasLikes])

  // Boards reloaded via the owner list endpoint carry finalReport but no
  // axis_scores (the list defers it). Fetch the detail once and merge it in so
  // the spectrum isn't rendered as all no-evidence.
  const axisFetchedRef = useRef(null)
  const needsAxisScores = !!(project?.finalReport && !project?.axisScores && backendId)
  useEffect(() => {
    if (!needsAxisScores || axisFetchedRef.current === backendId) return
    axisFetchedRef.current = backendId
    let cancelled = false
    getProject(backendId, { throwOnError: true }).then(data => {
      if (cancelled || !data?.axis_scores) return
      setProjects(prev => prev.map(p => (
        resolveProjectBackendId(p) === backendId && !p.axisScores
          ? { ...p, axisScores: data.axis_scores }
          : p
      )))
    }).catch(err => {
      // Spectrum stays without evidence; nothing is stored as if it were fetched.
      console.error(`[reportPath:ResultsPage.axisScores] project=${backendId}`, err)
    })
    return () => {
      cancelled = true
      // StrictMode/dep-change cleanup cancels the apply, so release the guard
      // (only if still ours) to let the re-run fetch again.
      if (axisFetchedRef.current === backendId) axisFetchedRef.current = null
    }
  }, [needsAxisScores, backendId, setProjects])

  function handleReportRetry() {
    reportRepairRef.current = false
    attemptReportRepair()
  }

  // Taste/swipe tab — same destination the other "continue exploring" paths use.
  const startExploring = () => navigate('/search')

  let content
  if (settlePhase !== 'idle') {
    content = (
      <ResultStateCard
        kind="loading"
        settlePhase={settlePhase}
        onKeepWaiting={settleWait.keepWaiting}
        onSaveNow={settleWait.skip}
      />
    )
  } else if (project?.finalReport && backendId) {
    // CTA: a temp board opens the save sheet (→ shared report page after saving);
    // an already-saved board goes straight to the shared report page.
    content = (
      <ResultCards
        project={project}
        backendId={backendId}
        ctaLabel={project.isTemp ? t('results.saveAndProfile') : t('results.goToProfile')}
        onCta={() => {
          if (project.isTemp) onRequestSave?.(project)
          else navigate(`/board/${backendId}`)
        }}
      />
    )
  } else if (!project) {
    // Unknown / invalid session: nothing to show. While the lookup is still
    // running show the skeleton; otherwise a neutral card that points back to exploring.
    content = loading && !error
      ? <ResultStateCard kind="loading" />
      : (
        <ResultStateCard
          kind="fail"
          title={t('results.reportError')}
          body={error === 'invalid_session_id' ? t('results.invalidSession') : t('results.reportErrorBody')}
          actionLabel={t('results.startExploring')}
          onAction={startExploring}
        />
      )
    // A pending like that then failed to save leaves no likes: zero-likes card.
  } else if (hasLikes && (reportRepairError || (!backendId && !loading))) {
    // Without a backend id retry is a no-op, so that sub-case points back to exploring.
    const canRetry = !!backendId
    content = (
      <ResultStateCard
        kind="fail"
        title={t('results.reportMakeError')}
        onRetry={canRetry ? handleReportRetry : undefined}
        hint={canRetry ? t('results.retryHint') : undefined}
        actionLabel={canRetry ? undefined : t('results.startExploring')}
        onAction={canRetry ? undefined : startExploring}
      />
    )
  } else if (!hasLikes) {
    content = (
      <ResultStateCard
        kind="empty"
        title={t('results.personaFallbackType')}
        body={t('results.personaFallbackLine')}
        hint={t('results.emptyHint')}
        actionLabel={t('results.startExploring')}
        onAction={startExploring}
      />
    )
  } else {
    content = <ResultStateCard kind="loading" />
  }

  return (
    <ResultsStage onLogout={onLogout} onBack={() => navigate('/')}>
      {content}
    </ResultsStage>
  )
}
