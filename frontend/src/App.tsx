import { useState, useEffect, useRef, lazy, Suspense } from 'react'
import { Routes, Route, Navigate, useNavigate, useLocation, useParams } from 'react-router-dom'
import { useTheme } from './hooks/useTheme.ts'
import { useLanguage } from './hooks/useLanguage.ts'
import { useTranslation } from './i18n/index.ts'
import MainLayout from './layouts/MainLayout.tsx'
import ProtectedRoute from './components/ProtectedRoute.tsx'
import AdminGate from './pages/admin/AdminGate.tsx'
import RouteFallback from './components/RouteFallback.tsx'
import DiscoveryPage from './pages/DiscoveryPage.tsx'
import {
  LoginPage, TasteStartPage, UserProfilePage, ResultsPage,
  BuildingDetailPage, BoardRoute, UploadWorkPage,
  ArchitectProfilePage, AssessmentPage, PeopleDiscoveryPage, MessagesPage, CompetitionListPage,
  CompetitionDetailPage, SettingsPage, AccountScreen, NotificationsScreen,
  NotificationInboxScreen, AppearanceScreen, EditProfileScreen, SaveBoardModal,
  VerifyGateModal, prefetchLikelyNextPages,
} from './lazyPages.ts'
import { preloadPhoto } from './utils/preloadPhoto.ts'
import * as api from './api/client.ts'
import { VerifyRequiredError } from './api/projects.ts'
import { normalizeFilters, classifySwipeError, isActionCard, extractLikedIds, purgeChatCache } from './utils/appHelpers.ts'
import ErrorBoundary from './components/ErrorBoundary.tsx'
import NotFoundRedirect from './components/NotFoundRedirect.tsx'
import ReportReentryBanner from './components/ReportReentryBanner.tsx'
import { resolveProjectBackendId } from './utils/resolveProjectBackendId.ts'
import { loadMessagingFeature, resetMessagingFeature, markMessagingFeatureStale } from './hooks/useMessagingFeature.ts'
import { clearBlocked } from './components/messaging/blockedUsers.ts'
import { invalidateFollowStatus } from './api/followStatusInflight.ts'
import { resetUnreadMessages, refreshUnreadMessages } from './hooks/useUnreadMessages.ts'
import { resetUnreadNotifications, refreshUnreadNotifications } from './hooks/useUnreadNotifications.ts'
import { reportImageJobs } from './hooks/useReportImageJob.ts'
import { reportJobs } from './hooks/useReportJobs.ts'
import { shouldRegenerateAfterSession, shouldFetchBoardBeforeReport, isReportKnownFresh, pickServerBoardName, countDistinctLikedCards, regenClientLikedCount } from './utils/reportStale.ts'
import { createSwipeSettler } from './utils/swipeSettle.ts'
import { createSettleWait } from './utils/settleWait.ts'
import { createBoardDiscarder } from './utils/discardableBoard.ts'
import { seedLoginProjects, mergeSyncedProjects, reentryTargets } from './utils/loginSync.ts'
import { ONBOARDING_FLAG_KEY } from './utils/onboardingFlag.ts'

// ADMIN-DBCHECK-1 / ADMIN-DASH-1: operator pages under /admin/* — lazy so they
// stay out of the eager import graph. Gated by AdminGate (UX only; the backend
// IsAdminOperator permission is the real gate).
const AdminPage = lazy(() => import('./pages/admin/AdminPage.tsx'))
const DbCheckPage = lazy(() => import('./pages/dbCheck/DbCheckPage.tsx'))
const OnboardingPage = lazy(() => import('./pages/OnboardingPage.tsx'))
const KakaoCallbackPage = lazy(() => import('./pages/KakaoCallbackPage.tsx'))

// /board/:boardId/report was merged into /board/:boardId (replace, keep state).
function BoardReportRedirect() {
  const { boardId } = useParams()
  const location = useLocation()
  return <Navigate to={`/board/${encodeURIComponent(boardId || '')}`} replace state={location.state} />
}

/* ── App ─────────────────────────────────────────────────────────────────── */
export default function App() {
  const navigate = useNavigate()
  const location = useLocation()
  const { hydrate } = useTheme()
  const { hydrate: hydrateLanguage } = useLanguage()
  const { t } = useTranslation()

  const [userId, setUserId] = useState(() => sessionStorage.getItem('archithon_user') || null)
  // SaveBoardModal — shown when report completes for a temp project
  const [showSaveModal, setShowSaveModal] = useState(false)
  const [saveModalProject, setSaveModalProject] = useState(null) // { backendId, finalReport, localId }
  // Re-entry banner — temp project with completed report awaiting save action
  const [tempCompletedProject, setTempCompletedProject] = useState(null) // { backendId, finalReport, localId }

  const [currentCard, setCurrentCard] = useState(null)
  const [cardResetToken, setCardResetToken] = useState(0)
  const [prefetchCard, setPrefetchCard] = useState(null)
  const [prefetchCard2, setPrefetchCard2] = useState(null)
  const [sessionProgress, setSessionProgress] = useState(null)
  const [isSwipeLoading, setIsSwipeLoading] = useState(false)
  const imagePreloadCache = useRef(new Set())
  const [isSessionCompleted, setIsSessionCompleted] = useState(false)
  const [isResultLoading, setIsResultLoading] = useState(false)
  const [swipeError, setSwipeError] = useState(null)
  // Uncommitted recordSwipe() POSTs + waiter registry: report generation awaits
  // the last swipe so it never builds from a liked set missing the final like.
  const swipeSettlerRef = useRef(null)
  if (!swipeSettlerRef.current) swipeSettlerRef.current = createSwipeSettler()
  // The Finish-click wait (timeline + choices), shared by goToResults and
  // ResultsPage so both see one state and "save now" releases both.
  const [settleWait] = useState(() => createSettleWait(swipeSettlerRef.current))
  const awaitSwipesSettled = () => settleWait.start()
  const [discardBoard] = useState(() => createBoardDiscarder({
    getBoard: id => api.getProject(id, { throwOnError: true }),
    deleteBoard: id => api.deleteProject(id),
  }))
  // The liked card whose POST has not committed yet (swipes are serialized).
  const pendingLikeRef = useRef(null)
  const getPendingLikeCards = () => (pendingLikeRef.current ? [pendingLikeRef.current] : [])
  // For the swipe-completion flow, which has already released its own unit.
  const awaitOtherSwipesSettled = () => swipeSettlerRef.current.wait()
  // keepExploringChosen: true once the user LEFT-swipes the action card.
  // Gates the top "Finish & View Report" button so it only appears AFTER the
  // action card is passed, not the moment action_card_shown arrives from the backend.
  const [keepExploringChosen, setKeepExploringChosen] = useState(false)
  const [activeProjectId, setActiveProjectId] = useState(() => {
    const id = sessionStorage.getItem('archithon_user')
    return localStorage.getItem(`archithon_activeId_${id}`) || null
  })
  const [projects, setProjects] = useState(() => {
    const id = sessionStorage.getItem('archithon_user')
    return JSON.parse(localStorage.getItem(`archithon_projects_${id}`) || '[]')
  })

  // True from login until its project sync ends; the re-entry check waits for it.
  const [loginSyncing, setLoginSyncing] = useState(false)
  const loginRunRef = useRef(0) // a sync that outlived its login (logout, re-login) is dropped
  const loginSyncedRef = useRef(false) // the next re-entry check is the one after a login sync

  // VerifyGateModal — shown when guest hits the 3-board limit
  const [verifyGateOpen, setVerifyGateOpen] = useState(false)
  const [verifyGateReason, setVerifyGateReason] = useState(null)
  // Global toast state (type: 'info' | 'success' | 'warning' | 'error')
  const [globalToast, setGlobalToast] = useState(null) // {message, type}

  // PERF-FE-1: once the first screen is up and the browser is idle, warm the
  // chunks of the pages most likely opened next (swipe after search, TabBar tabs).
  useEffect(() => {
    if (userId) prefetchLikelyNextPages()
  }, [userId])

  // If session has a user but no access token, clear immediately
  useEffect(() => {
    if (userId && !api.getToken()) {
      handleLogout()
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // FULL-MESSAGING-1 (D12): the backend owns the messaging flag — read
  // `features.messaging` from GET /auth/me/ once per login (the login payload
  // does not carry it) and publish it app-wide. Logout / no token -> flag OFF
  // and the previous user's unread count is dropped. While OFF (the default)
  // no messaging UI renders and no messaging endpoint is called.
  useEffect(() => {
    resetUnreadMessages()
    resetUnreadNotifications()
    clearBlocked()
    invalidateFollowStatus() // a read in flight carries the previous user's token
    if (!userId || !api.getToken()) {
      resetMessagingFeature()
      return
    }
    // Re-fetch the badge after the reset (guest->account merge changes userId
    // A->B with no null in between). No-op while the flag is OFF.
    // refreshUnreadMessages itself no-ops unless the flag is ON.
    markMessagingFeatureStale()
    loadMessagingFeature().then(() => refreshUnreadMessages({ force: true })).catch(() => {})
    // TabBar (eager, child) fetches before this parent effect resets the
    // store and its stale-epoch result is dropped — refetch after the reset.
    refreshUnreadNotifications({ force: true })
  }, [userId])

  // Listen for session-expired event dispatched by api/client.js
  useEffect(() => {
    const onExpired = () => handleLogout()
    window.addEventListener('archithon:session-expired', onExpired)
    return () => window.removeEventListener('archithon:session-expired', onExpired)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Listen for verify-required event dispatched by api/projects.js createProject()
  useEffect(() => {
    const onVerifyRequired = (e) => {
      setVerifyGateReason(e?.detail?.reason || null)
      setVerifyGateOpen(true)
    }
    window.addEventListener('archithon:verify-required', onVerifyRequired)
    return () => window.removeEventListener('archithon:verify-required', onVerifyRequired)
  }, [])

  // Listen for promote-to-taste event dispatched by DiscoveryPage after a
  // successful POST /discovery/promote-to-taste/. Creates a local project entry
  // so activeProject is non-null, calls applySessionResponse, and navigates to /swipe.
  // If detail.skipNav is true (leave-warning modal auto-promote path), the project
  // is persisted but navigate('/swipe') is skipped — the caller does its own navigation.
  useEffect(() => {
    const onPromoteToTaste = (e) => {
      const result = e?.detail
      if (!result?.session_id) return
      const projectId = `proj_promote_${result.session_id}`
      const newProject = {
        id: projectId,
        backendId: result.project_id ? String(result.project_id) : null,
        projectName: 'Taste Analysis',
        filters: {},
        likedBuildings: [],
        swipedIds: [],
        predictedLikes: [],
        sessionId: result.session_id,
        createdAt: new Date().toISOString(),
        deckImages: null,
        visibility: 'public',
      }
      setProjects(prev => {
        // Avoid duplicating if re-triggered
        if (prev.find(p => p.id === projectId)) return prev
        return [...prev, newProject]
      })
      setActiveProjectId(projectId)
      applySessionResponse(projectId, result)
      // skipNav:true = leave-warning modal path — caller calls proceed() for navigation.
      // Normal path (trigger card / Feature B button) = navigate to /swipe as before.
      if (!result.skipNav) {
        navigate('/swipe')
      }
    }
    window.addEventListener('archithon:promote-to-taste', onPromoteToTaste)
    return () => window.removeEventListener('archithon:promote-to-taste', onPromoteToTaste)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-dismiss global toast after 3s (DESIGN.md §8.11 toast-duration default)
  useEffect(() => {
    if (!globalToast) return
    const timer = setTimeout(() => setGlobalToast(null), 3000)
    return () => clearTimeout(timer)
  }, [globalToast])

  useEffect(() => {
    if (!userId) return
    localStorage.setItem(`archithon_projects_${userId}`, JSON.stringify(projects))
  }, [projects, userId])

  useEffect(() => {
    if (!userId) return
    if (activeProjectId) localStorage.setItem(`archithon_activeId_${userId}`, activeProjectId)
    else localStorage.removeItem(`archithon_activeId_${userId}`)
  }, [activeProjectId, userId])

  // Auto-dismiss swipe error toast after 3 seconds
  useEffect(() => {
    if (!swipeError) return
    const timer = setTimeout(() => setSwipeError(null), 3000)
    return () => clearTimeout(timer)
  }, [swipeError])

  // Re-entry check (Decision B): on each visit to /search, scan temp projects:
  //   - is_temp + no finalReport  → auto-delete, only if truly empty (no likes)
  //   - is_temp + has finalReport → surface banner so user can save or discard
  // projects is read from the closure at navigation time (intentional snapshot).
  // After a login it waits for the project sync, then runs once.
  useEffect(() => {
    if (location.pathname !== '/search') return
    if (!userId || loginSyncing) return

    // An analysis may have been started while the sync ran: never clean that one up.
    const { finished: tempWithReport, abandoned } =
      reentryTargets(projects, loginSyncedRef.current ? activeProjectId : null)
    loginSyncedRef.current = false
    abandoned.forEach(discardIfAbandoned)

    setTempCompletedProject(
      tempWithReport
        ? { backendId: tempWithReport.backendId, finalReport: tempWithReport.finalReport, localId: tempWithReport.id }
        : null
    )
  }, [location.pathname, loginSyncing]) // eslint-disable-line react-hooks/exhaustive-deps

  // NOTE: Auto-navigate to /result on convergence is intentionally removed.
  // Navigation to the persona report is now opt-in via the backend-emitted
  // action card (card_type 'action'). The user right-swipes the action card
  // to go to the report, or left-swipes to keep exploring.
  // The handleSwipeCard function intercepts action-card swipes before any API
  // call and routes them accordingly.

  // Persist current card id to localStorage per active project so refresh can
  // restore the exact card the user was looking at (not just the backend's last
  // next_image). Cleared when currentCard becomes null or session completes —
  // not on mount, where the restore effect below has yet to read it.
  const hadCardRef = useRef(false)
  useEffect(() => {
    if (!userId || !activeProjectId) return
    const key = `archithon_currentCard_${userId}_${activeProjectId}`
    if (currentCard?.image_id && currentCard.image_id !== '__action_card__') {
      localStorage.setItem(key, currentCard.image_id)
    } else if (currentCard || hadCardRef.current) { // action card, or card gone
      localStorage.removeItem(key)
    }
    hadCardRef.current = !!currentCard
  }, [currentCard, userId, activeProjectId])

  const activeProject = projects.find(p => p.id === activeProjectId) || null

  // On refresh, re-init swipe session if the user was on the swipe route
  const swipeRestored = useRef(false)
  const loggingOut = useRef(false)
  const swipeLock = useRef(false)
  const swipeLog = useRef([])
  const swipeCount = useRef(0)
  const swipeRetryCount = useRef(0)
  const currentCardRef = useRef(null)
  const activeProjectIdRef = useRef(null)

  // Keep currentCardRef in sync so setTimeout closures can read live card identity
  useEffect(() => { currentCardRef.current = currentCard }, [currentCard])
  // Keep activeProjectIdRef in sync so setTimeout closures detect project-switch / session-end
  useEffect(() => { activeProjectIdRef.current = activeProjectId }, [activeProjectId])
  useEffect(() => {
    if (swipeRestored.current) return
    if (location.pathname === '/swipe' && activeProjectId && userId) {
      const project = projects.find(p => p.id === activeProjectId)
      if (project) {
        swipeRestored.current = true
        // Pass the stored sessionId so initSession tries to resume first,
        // then falls back to creating a new session if resume fails.
        // Also pass the persisted currentCard hint so the resume returns the
        // exact card the user was looking at, not the backend's last selection.
        const hintKey = `archithon_currentCard_${userId}_${activeProjectId}`
        const currentHint = localStorage.getItem(hintKey) || null
        initSession(activeProjectId, project.filters, project.sessionId || null, currentHint)
      }
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // imagePreloadCache = photos ready to paint (or failed): the swipe handler swaps
  // instantly only to those. A look-ahead skipped in data-saver mode is not one.
  function preloadImage(card, { lookAhead = true } = {}) {
    const url = card?.image_url
    if (!url || imagePreloadCache.current.has(url)) return Promise.resolve()
    return preloadPhoto(url, card.image_srcset, { lookAhead }).then(asked => { if (asked) imagePreloadCache.current.add(url) })
  }

  // The next card is mounted under the top one, so its photo loads in data-saver
  // mode too; track it, or every swipe there would take the slow path.
  useEffect(() => { preloadImage(prefetchCard, { lookAhead: false }) }, [prefetchCard]) // eslint-disable-line react-hooks/exhaustive-deps

  // Populate frontend card state from a session state or start response.
  // RESUME path only: restore keepExploringChosen from backend progress so a
  // page reload after passing the action card keeps the top button visible.
  // Do NOT call setKeepExploringChosen here on the per-swipe path (handleSwipeCard
  // calls setSessionProgress directly) — that would flip the button on the
  // converging swipe BEFORE the user actually passes the action card.
  function applySessionResponse(projectId, result) {
    setKeepExploringChosen(!!result.progress?.action_card_shown)
    setCurrentCard(result.next_image)
    setSessionProgress({
      ...result.progress,
      filter_relaxed: result.filter_relaxed || false,
      confidence: result.confidence ?? null,
      can_continue: result.can_continue ?? false, // S3: pass through from backend
    })
    if (result.is_analysis_completed || !result.next_image) {
      setIsSessionCompleted(!!result.is_analysis_completed || !result.next_image)
    } else {
      setIsSessionCompleted(false)
    }
    if (result.next_image?.image_url) preloadImage(result.next_image, { lookAhead: false })
    if (result.prefetch_image) {
      setPrefetchCard(result.prefetch_image)
      preloadImage(result.prefetch_image)
    } else {
      setPrefetchCard(null)
    }
    if (result.prefetch_image_2) {
      setPrefetchCard2(result.prefetch_image_2)
      preloadImage(result.prefetch_image_2)
    } else {
      setPrefetchCard2(null)
    }
    if (result.session_id) {
      setProjects(prev => prev.map(p => {
        if (p.id !== projectId) return p
        return {
          ...p,
          sessionId: result.session_id,
          backendId: result.project_id || p.backendId || null,
          projectName: result.name || p.projectName,
        }
      }))
    }
  }

  async function initSession(projectId, filters, existingSessionId = null, currentHint = null, projectName = 'Untitled', rawQuery = '', forceNew = false, options: { tasteTags?: string[]; startIds?: string[]; excludeIds?: string[] } = {}) {
    setIsSwipeLoading(true)
    setIsSessionCompleted(false)
    setKeepExploringChosen(false)
    try {
      // Try to resume an existing session first (preserves progress across refresh)
      if (existingSessionId) {
        try {
          const resumed = await api.getSessionState(existingSessionId, currentHint)
          applySessionResponse(projectId, resumed)
          return
        } catch {
          // Session not found (404), expired, or other failure -- fall through to new session
        }
      }

      const result = await api.startSession({
        project_id: projectId,
        name: projectName,
        filters: normalizeFilters(filters),
        raw_query: rawQuery || '',
        force_new: forceNew,
        // Taste-start v2 (optional): tags + the 3 chosen start cards, in order.
        ...(options.tasteTags ? {
          taste_tags: options.tasteTags,
          start_ids: options.startIds || [],
          exclude_ids: options.excludeIds || [],
        } : {}),
      })
      applySessionResponse(projectId, result)
      return result
    } catch (err) {
      setCurrentCard(null)
      setPrefetchCard(null)
      setPrefetchCard2(null)
      // VerifyRequiredError: the global VerifyGateModal already shows via the
      // 'archithon:verify-required' event dispatched in api/sessions.js.
      // Don't also show the generic red toast — let the modal be the only UI.
      if (!(err instanceof VerifyRequiredError)) {
        setSwipeError(err.message || 'Failed to start session')
      }
      // Callers that need to know (handleStartTaste) read this; others ignore it.
      return { failed: true, verify: err instanceof VerifyRequiredError }
    } finally {
      setIsSwipeLoading(false)
    }
  }

  // ── Shared results navigation ─────────────────────────────────────────────
  // Called from BOTH the action-card right-swipe AND the top "결과 보러 가기" button.
  // Navigates to the result page, fires getResult and runs ensureFreshReport in
  // regen-only mode (a board resumed via "continue exploring" whose report is now
  // out of date). First generations are NOT started here: ResultsPage's
  // auto-repair effect / BoardReportPage's auto-generate effect own those
  // (ResultsPage mounts on the navigate() below BEFORE this Promise.all resolves,
  // so a first generation here raced them into concurrent POSTs, BACK-REPORT-CACHE-1).
  // The regen path cannot race the auto-repair: it only runs when a report already
  // exists, and auto-repair needs the report to be missing.
  async function goToResults(project) {
    if (!project?.sessionId) {
      navigate('/user/me')
      return
    }
    const sessionId = project.sessionId
    const localId = project.id
    navigate('/result/' + sessionId)
    setIsResultLoading(true)
    // A like still saving is not in `project` yet.
    const extraLikes = getPendingLikeCards().length
    try {
      // Last like must be committed before the report is (re)built from the liked set.
      await awaitSwipesSettled()
      const [resultData] = await Promise.all([
        api.getResult({ session_id: sessionId }),
        ensureFreshReport(project, { extraLikes }),
      ])
      setProjects(prev => prev.map(p => p.id === localId ? {
        ...p,
        predictedLikes: resultData.predicted_like_images || [],
      } : p))
    } catch (err) {
      // ResultsPage fetches on entry; predictedLikes simply stays as it was.
      console.error(`[reportPath:goToResults.getResult] project=${project.backendId || localId}`, err)
    }
    finally { setIsResultLoading(false) }
  }

  // Shared session-end report step (swipe completion, Finish button, action-card
  // right-swipe). Re-fetches the board when it might own a report, then:
  //  - regen (report existed AND the liked set changed): regenerate through the
  //    shared reportJobs store (joins an already-running regeneration, so the
  //    paths cannot double-POST). The persona image is NEVER regenerated here:
  //    an existing image is kept as-is; only the owner's refresh button
  //    (useRegeneration.confirmImage) regenerates it.
  //  - allowFirst (swipe completion only): first generation, image starts
  //    immediately in parallel (facts-based prompt, no report needed).
  // Never throws. `extraLikes` = a like not yet reflected in `project`.
  // A like still saving here (the user chose "save now") forces regeneration.
  async function ensureFreshReport(project, { extraLikes = 0, allowFirst = false } = {}) {
    const backendId = project?.backendId
    const localId = project?.id
    if (!backendId) return
    // Read before the board fetch: a like committing in between must still count.
    const pendingLikes = getPendingLikeCards().length
    try {
      // The fetch's report_stale flag is authoritative; a brand-new temp board with
      // no local report/image cannot own a server report, so it skips the fetch.
      const mustFetch = shouldFetchBoardBeforeReport(project)
      let fetchFailed = false
      const fetched = mustFetch ? await api.getProject(backendId, { throwOnError: true }).catch((err) => {
        // Unknown board state: never treated as "0 likes / fresh" below.
        fetchFailed = true
        console.error(`[reportPath:ensureFreshReport.getProject] project=${backendId}`, err)
        return null
      }) : null
      const existingReport = project.finalReport || fetched?.final_report || null
      const existingImage = project.reportImage || fetched?.report_image || null
      const regen = shouldRegenerateAfterSession({
        hadReport: !!existingReport,
        newLikes: (project.likesSinceResume || 0) + extraLikes,
        reportStale: fetched ? fetched.report_stale === true : null,
        reportSigned: !!fetched?.final_report?.source_signature,
        pendingLikes,
      })
      const generating = allowFirst ? (regen || !existingReport) : regen
      const persistImage = img => {
        if (!img?.image_data) return
        setProjects(prev => prev.map(p => p.id === localId
          ? { ...p, reportImage: img.image_data, reportImageMime: img.mime_type } : p))
      }
      // PersonaReport shows progress from the shared image-job store; this only
      // persists the finished image into project state so remounts keep it.
      if (allowFirst && !regen && !existingImage) reportImageJobs.start(backendId).then(persistImage)
      let reportData = null
      if (generating) {
        const run = regen
          ? reportJobs.regenerate(backendId, {
              clientLikedCount: regenClientLikedCount({ cards: project.likedBuildings, extraLikes, board: fetched, pendingLikes }),
            })
          : reportJobs.generate(backendId, { clientLikedCount: countDistinctLikedCards(project.likedBuildings, extraLikes) })
        reportData = await run.catch((err) => {
          console.error(`[reportPath:ensureFreshReport.generate] project=${backendId} mode=${regen ? 'regen' : 'first'}`, err)
          return null
        })
      }
      // A failed generation must not promote the fetched (possibly stale) server
      // report to the local current report: keep only what the project already had,
      // so ResultsPage repair / the stale notice can recover.
      const finalReport = reportData?.final_report || (generating ? (project.finalReport || null) : existingReport)
      const axisScores = reportData?.axis_scores || (!generating ? fetched?.axis_scores : null) || null
      setProjects(prev => prev.map(p => p.id === localId ? {
        ...p,
        ...(finalReport ? { finalReport } : {}),
        ...(axisScores ? { axisScores } : {}),
        ...(!p.reportImage && existingImage ? { reportImage: existingImage, reportImageMime: fetched?.report_image_mime || p.reportImageMime } : {}),
        // Counter only resets once the report is known fresh (a failed regeneration
        // or a failed board fetch keeps the local fallback for legacy reports).
        ...(isReportKnownFresh({ generating, generated: !!reportData, fetchFailed }) ? { likesSinceResume: 0 } : {}),
      } : p))
      if (!reportData) return
      // The server renames the board to follow the new persona name (first
      // generation of a discovery_ draft, or regeneration of a never-renamed
      // board). Refresh the local name; non-blocking, a failed fetch leaves it.
      api.getProject(backendId).then(fresh => {
        const name = pickServerBoardName(fresh)
        if (!name) return
        setProjects(prev => prev.map(p => (p.id === localId && p.projectName !== name)
          ? { ...p, projectName: name } : p))
      }).catch((err) => {
        console.error(`[reportPath:ensureFreshReport.nameRefresh] project=${backendId}`, err)
      })
      // FRONT-RESULTS-SAVE-1: prime the save target when the report lands on a temp
      // project, but leave the sheet closed; the ResultsPage CTA opens it.
      if (finalReport && project.isTemp) {
        setSaveModalProject({ backendId, finalReport, localId })
      }
    } catch (err) {
      console.error(`[reportPath:ensureFreshReport] project=${backendId}`, err)
    }
  }
  // ── End shared results navigation ─────────────────────────────────────────

  // Called by ResultsPage after its auto-repair effect successfully generates
  // a report — owns the SaveBoardModal surfacing for temp projects that used to
  // live inline in goToResults. `data` is the generateReport response
  // ({ final_report, axis_scores }); `project` is the ResultsPage-local project
  // object at call time.
  function handleReportGenerated(project, data) {
    // A report landed outside the swipe-end flow: the local like counter no longer
    // says anything about staleness.
    if (data?.final_report && project?.id) {
      setProjects(prev => prev.map(p => p.id === project.id && p.likesSinceResume ? { ...p, likesSinceResume: 0 } : p))
    }
    if (data?.final_report && project?.backendId && project?.isTemp) {
      // FRONT-RESULTS-SAVE-1: prime the target but do NOT open the sheet.
      // Auto-opening covered the report the user just waited for; saving is now
      // driven by the "저장하고 프로필로" CTA in ResultsPage.
      setSaveModalProject({ backendId: project.backendId, finalReport: data.final_report, localId: project.id })
    }
  }

  async function handleSwipeCard(action) {
    if (swipeLock.current) {
      // Opting in to the report while the previous swipe is still saving must not
      // be dropped: the results screen waits for that swipe itself.
      if (action === 'like' && isActionCard(currentCard)) {
        await goToResults(projects.find(p => p.id === activeProjectId))
        return
      }
      // Card may have flown off-screen during the lock window.
      // Force TinderCard remount so it reappears centered instead of going blank.
      setCardResetToken(t => t + 1)
      return
    }
    swipeLock.current = true

    if (!currentCard || !activeProjectId) {
      swipeLock.current = false
      return
    }

    // ── Action card intercept ──────────────────────────────────────────────
    // The backend emits an action card (card_type 'action') when the session
    // converges. The user opts in to the report by right-swiping, or keeps
    // exploring by left-swiping. Neither swipe is recorded as a building like.
    if (isActionCard(currentCard)) {
      swipeLock.current = false
      if (action === 'like') {
        // RIGHT-swipe → navigate to persona report (opt-in).
        // Delegate to goToResults so the top button and this path share identical logic.
        const project = projects.find(p => p.id === activeProjectId)
        await goToResults(project)
      } else if (action === 'dislike') {
        // LEFT-swipe → keep exploring: mark that the user passed the action card
        // so the top "Finish & View Report" button becomes visible.
        setKeepExploringChosen(true)
        // Advance the queue without recording a swipe.
        if (prefetchCard) {
          setCurrentCard(prefetchCard)
          setPrefetchCard(prefetchCard2)
          setPrefetchCard2(null)
        } else {
          // No prefetch buffered — ask the backend for the next card.
          const project = projects.find(p => p.id === activeProjectId)
          if (project?.sessionId) {
            setIsSwipeLoading(true)
            try {
              const fresh = await api.getSessionState(project.sessionId)
              applySessionResponse(activeProjectId, fresh)
            } catch { /* leave currentCard as-is, user can retry */ }
            finally { setIsSwipeLoading(false) }
          }
        }
      }
      return
    }
    // ── End action card intercept ──────────────────────────────────────────

    const project = projects.find(p => p.id === activeProjectId)
    if (!project?.sessionId) {
      swipeLock.current = false
      return
    }

    const swipedCard = currentCard
    const savedPrefetch = prefetchCard
    const savedPrefetch2 = prefetchCard2
    const newSwipedIds = [...(project.swipedIds || []), swipedCard.image_id]

    // Optimistic UI: show prefetch card immediately for smooth UX.
    // Action cards are always instant-swappable (no image to preload).
    const canInstantSwap = !!savedPrefetch && (
      isActionCard(savedPrefetch) ||
      imagePreloadCache.current.has(savedPrefetch.image_url)
    )

    // -- Diagnostic log entry (populated as swipe progresses) --
    const _dbg = {
      n: ++swipeCount.current,
      action,
      cardId: swipedCard.image_id?.slice(-8) ?? '?',
      instant: canInstantSwap,
      instantReason: !savedPrefetch ? 'no_pf'
        : (canInstantSwap ? (isActionCard(savedPrefetch) ? 'action' : 'cached') : 'miss'),
      apiMs: 0,
      preloadMs: null,
      nextId: null,
      nextBlocked: false,
      fallback: false,
      pf: null,
      pf2: null,
      totalMs: 0,
      err: null,
      ts: Date.now(),
    }

    // Mark swipe in-flight: report generation waits until it is committed.
    swipeSettlerRef.current.increment()
    pendingLikeRef.current = action === 'like' ? swipedCard : null
    let released = false
    const releaseSwipe = ({ failed = false } = {}) => {
      if (released) return
      released = true
      pendingLikeRef.current = null
      swipeSettlerRef.current.decrement({ failed })
    }

    if (canInstantSwap) {
      setCurrentCard(savedPrefetch)
      setPrefetchCard(prefetchCard2)  // shift queue
      setPrefetchCard2(null)
      // Optimistic swipe-count bump so the progress bar advances in lockstep
      // with the visible card. Server response replaces with authoritative state.
      setSessionProgress(p => {
        if (!p) return p
        const next = {
          ...p,
          swipe_count: (p.swipe_count ?? 0) + 1,
        }
        if (action === 'like') next.like_count = (p.like_count ?? 0) + 1
        else next.dislike_count = (p.dislike_count ?? 0) + 1
        return next
      })
    } else {
      // Keep the current card visible with a loading overlay instead of
      // replacing it with null. Setting currentCard to null was the root cause
      // of Bug 1 (cards stop loading) -- if the user tried to interact while
      // null, the handler returned early and never recovered.
      setIsSwipeLoading(true)
    }

    try {
      // Tell the backend which cards the frontend has prefetched in its visible queue.
      // The backend merges these into exposed_ids before card selection, so it
      // never re-selects a card the user already has loaded. This is the core fix
      // for "cards stop loading" and "same card appears twice" bugs.
      const clientBufferIds = [savedPrefetch, savedPrefetch2]
        .filter(c => c && c.image_id && !isActionCard(c))
        .map(c => c.image_id)

      let result
      const swipePayload = {
        session_id: project.sessionId,
        image_id: swipedCard.image_id,
        action,
        client_buffer_ids: clientBufferIds,
      }

      const _apiT0 = Date.now()
      try {
        result = await api.recordSwipe(swipePayload)
      } catch (firstErr) {
        if (classifySwipeError(firstErr).kind !== 'network') throw firstErr
        // Retry once on network error
        result = await api.recordSwipe(swipePayload)
      }
      _dbg.apiMs = Date.now() - _apiT0

      // Backend confirmed -- now update local state
      setProjects(prev => prev.map(p => {
        if (p.id !== activeProjectId) return p
        return {
          ...p,
          swipedIds: newSwipedIds,
          likedBuildings: action === 'like' ? [...p.likedBuildings, swipedCard] : p.likedBuildings,
          likesSinceResume: (p.likesSinceResume || 0) + (action === 'like' ? 1 : 0),
        }
      }))
      // Committed: release now, not after image preload / report generation below.
      releaseSwipe()

      swipeRetryCount.current = 0
      setSwipeError(null)
      setSessionProgress({
        ...result.progress,
        confidence: result.confidence ?? null,
        can_continue: result.can_continue ?? false,
      })

      if (result.is_analysis_completed) {
        setIsSessionCompleted(true)
        setCurrentCard(null)
        setPrefetchCard(null)
        setPrefetchCard2(null)
        setSessionProgress(prev => ({
          ...(prev || {}),
          ...result.progress,
          confidence: result.confidence ?? null,
          can_continue: result.can_continue ?? false,
        }))
        setIsResultLoading(true)
        try {
          const resultPromise = api.getResult({ session_id: project.sessionId })
          resultPromise.catch(() => {}) // surfaced by the await below
          const [resultData] = await Promise.all([
            resultPromise,
            // Own swipe is already released; wait for any OTHER in-flight swipe
            // so the report's liked set includes every committed like.
            awaitOtherSwipesSettled().then(settled => {
              if (!settled) console.error(`[reportPath:swipeComplete.settle] project=${project.backendId || activeProjectId} report built before in-flight swipes settled`)
              return ensureFreshReport(project, { extraLikes: action === 'like' ? 1 : 0, allowFirst: true })
            }),
          ])
          setProjects(prev => prev.map(p => p.id === activeProjectId
            ? { ...p, predictedLikes: resultData.predicted_like_images || [] } : p))
        } catch (err) {
          // ResultsPage will attempt a fresh GET /result/ on entry.
          console.error(`[reportPath:swipeComplete.getResult] project=${project.backendId || activeProjectId}`, err)
        } finally {
          setIsResultLoading(false)
        }
      } else {
        if (canInstantSwap) {
          // User is looking at savedPrefetch (already swapped to currentCard).
          // Queue was shifted: prefetch=savedPrefetch2, prefetch_2=null.
          // Backend's result.next_image is the card that should come AFTER the
          // entire frontend buffer (backend's exposed_ids now includes [swiped,
          // savedPrefetch, savedPrefetch2, result.next_image]).
          // Use result.next_image as the new prefetch_2 (tail-fill the queue).
          // IGNORE result.prefetch_image and result.prefetch_image_2 on the
          // instant-swap path -- they describe the backend's view of rounds past
          // savedPrefetch, but the frontend only advances one step per swipe.
          // Using them would overwrite the frontend's authoritative queue and
          // cause drift (the root cause of "cards stop loading" and "same card
          // twice" bugs before this fix).
          _dbg.nextId = result.next_image?.image_id?.slice(-8) ?? null
          _dbg.pf = result.prefetch_image?.image_id?.slice(-8) ?? null
          _dbg.pf2 = result.prefetch_image_2?.image_id?.slice(-8) ?? null
          if (result.next_image) {
            setPrefetchCard2(result.next_image)
            // Action cards have no image to preload; skip preloadImage for them.
            if (result.next_image.image_url && !isActionCard(result.next_image)) {
              preloadImage(result.next_image)
            }
          } else {
            setPrefetchCard2(null)
          }
        } else {
          // Non-instant path: rebuild queue from backend response entirely.
          _dbg.nextId = result.next_image?.image_id?.slice(-8) ?? null
          _dbg.pf = result.prefetch_image?.image_id?.slice(-8) ?? null
          _dbg.pf2 = result.prefetch_image_2?.image_id?.slice(-8) ?? null
          if (result.next_image) {
            // Wait for the image to download before showing the card so the
            // transition from LoadingCard lands with the image already visible.
            // Action cards have no image — skip preload but still surface the card.
            if (!isActionCard(result.next_image)) {
              const _plT0 = Date.now()
              await preloadImage(result.next_image, { lookAhead: false })
              _dbg.preloadMs = Date.now() - _plT0
            }
            setCurrentCard(result.next_image)
          } else if (!result.is_analysis_completed) {
            // Pool temporarily exhausted — fall back to getSessionState (same as page refresh).
            // This re-runs the recommendation engine and returns the correct next card,
            // preventing the frozen/blank state caused by null next_image.
            _dbg.fallback = true
            try {
              const fresh = await api.getSessionState(project.sessionId)
              applySessionResponse(activeProjectId, fresh)
              return
            } catch {
              // If getSessionState also fails, leave currentCard=null (LoadingCard stays,
              // user sees "No more buildings" after loading clears in finally).
            }
          }
          setPrefetchCard(result.prefetch_image || null)
          setPrefetchCard2(result.prefetch_image_2 || null)
          preloadImage(result.prefetch_image)
          preloadImage(result.prefetch_image_2)
        }
      }
    } catch (e) {
      _dbg.err = e?.message ?? 'unknown'
      // Only revert UI if we hadn't already swapped to a different card
      // When canInstantSwap was true, user is already looking at savedPrefetch -- don't revert
      if (!canInstantSwap) {
        setCurrentCard(swipedCard)
        setPrefetchCard(savedPrefetch)
        setPrefetchCard2(savedPrefetch2)
      }
      const { kind, message } = classifySwipeError(e)
      if (kind === 'auth') {
        // core.js already dispatches on 401 — only dispatch here for 403
        if (e?.status !== 401) {
          window.dispatchEvent(new Event('archithon:session-expired'))
        }
      } else if (kind === 'network' && !canInstantSwap && swipeRetryCount.current < 1) {
        // Auto-retry once on network error, only when card was reverted (non-instant path)
        const retryCardId = swipedCard?.image_id
        const retryProjectId = activeProjectId
        swipeRetryCount.current += 1
        if (message) setSwipeError(message)
        setTimeout(() => {
          // Only retry if user hasn't switched cards OR changed/ended the project
          const cardMatches = currentCardRef.current?.image_id === retryCardId
          const projectMatches = activeProjectIdRef.current === retryProjectId
          if (cardMatches && projectMatches) {
            handleSwipeCard(action)
          } else {
            swipeRetryCount.current = 0
            setSwipeError(null)
          }
        }, 1500)
      } else {
        swipeRetryCount.current = 0
        if (message) setSwipeError(message)
      }
    } finally {
      _dbg.totalMs = Date.now() - _dbg.ts
      const log = swipeLog.current
      if (log.length >= 10) log.shift()
      log.push(_dbg)
      // Still held here = the POST did not commit. A delayed auto-retry runs after
      // the wait has ended, so it does not count towards this wait.
      releaseSwipe({ failed: true })
      setIsSwipeLoading(false)
      swipeLock.current = false
    }
  }

  async function handleExtendSession() {
    if (swipeLock.current) return
    const project = projects.find(p => p.id === activeProjectId)
    if (!project?.sessionId) return

    swipeLock.current = true
    setIsSwipeLoading(true)
    try {
      const result = await api.recordSwipe({
        session_id: project.sessionId,
        image_id: (project.swipedIds || []).slice(-1)[0] || '',
        action: 'like',
        client_buffer_ids: [],
        extend: true,
      })

      setIsSessionCompleted(false)
      setCurrentCard(result.next_image)
      setPrefetchCard(result.prefetch_image || null)
      setPrefetchCard2(result.prefetch_image_2 || null)
      setSessionProgress({
        ...result.progress,
        confidence: result.confidence ?? null,
        can_continue: result.can_continue ?? false,
      })
      if (result.next_image?.image_url) preloadImage(result.next_image, { lookAhead: false })
      if (result.prefetch_image?.image_url) preloadImage(result.prefetch_image)
      if (result.prefetch_image_2?.image_url) preloadImage(result.prefetch_image_2)
    } catch (e) {
      const { kind, message } = classifySwipeError(e)
      if (kind === 'auth') {
        // core.js already dispatches on 401 — only dispatch here for 403
        if (e?.status !== 401) {
          window.dispatchEvent(new Event('archithon:session-expired'))
        }
      } else if (message) {
        setSwipeError(message)
      }
    } finally {
      setIsSwipeLoading(false)
      swipeLock.current = false
    }
  }

  // Taste-start v2 (docs/decisions/2026-10-11-taste-start-redesign.md): start a
  // session from the 3 chosen cards + recognized tags in a fresh local project.
  async function handleStartTaste({ projectName, rawQuery, tags, startIds, excludeIds }) {
    const options = { tasteTags: tags, startIds, excludeIds }
    const name = projectName || t('search.untitledProject')
    const localId = `proj_${Date.now()}`
    setProjects(prev => [...prev, {
      id: localId, projectName: name, filters: { taste_tags: tags },
      likedBuildings: [], swipedIds: [], predictedLikes: [],
      sessionId: null, createdAt: new Date().toISOString(),
      deckImages: null, visibility: 'public',
      isTemp: true, // backend creates project with is_temp=True; saved on board save
    }])
    setActiveProjectId(localId)
    // Stay on the start page until the POST succeeds so a failure never leaves
    // an orphan local project (sessionId null) on /swipe.
    const r = await initSession(localId, {}, null, null, name, rawQuery || '', false, options)
    if (r?.failed) {
      setProjects(prev => prev.filter(p => p.id !== localId))
      setActiveProjectId(prev => (prev === localId ? null : prev))
      setSwipeError(null)
      return r.verify ? 'verify' : 'error'
    }
    navigate('/swipe')
    return 'ok'
  }

  // mergedGuest: a guest was merged into this account, so the boards on screen
  // now belong to it.
  async function handleLogin(user, { mergedGuest = false } = {}) {
    // user may be a string (mock) or an object from backend {user_id, display_name, access, refresh}
    const id = typeof user === 'object' ? (user.user_id || user.id || String(user)) : String(user)
    if (typeof user === 'object' && user.access) {
      api.setTokens(user.access, user.refresh)
    }
    sessionStorage.setItem('archithon_user', id)
    const needsOnboarding = typeof user === 'object' && user.onboarding_required === true
    if (needsOnboarding) sessionStorage.setItem(ONBOARDING_FLAG_KEY, '1')
    else sessionStorage.removeItem(ONBOARDING_FLAG_KEY)
    // Clear Discovery draft session so a re-login always starts a brand-new collection.
    // Same five keys as handleLogout — prevents a stale draftLikeCount >= 10 from
    // triggering a premature Taste card on the next Discovery visit.
    sessionStorage.removeItem('discovery_draft_id')
    sessionStorage.removeItem('discovery_draft_likes')
    sessionStorage.removeItem('discovery_deck_v4')
    sessionStorage.removeItem('discovery_seen_ids')
    sessionStorage.removeItem('discovery_continue_after_trigger')
    const run = ++loginRunRef.current
    // Load this user's stored list together with the id: the persist effect
    // would otherwise overwrite it with the previous (empty) list.
    const stored = JSON.parse(localStorage.getItem(`archithon_projects_${id}`) || '[]')
    setUserId(id)
    setProjects(prev => seedLoginProjects(stored, mergedGuest ? prev : []))
    setActiveProjectId(null)
    setTempCompletedProject(null)
    setLoginSyncing(true)
    if (typeof user === 'object') {
      hydrate(user.theme, user.font)
      hydrateLanguage(user.language)
    }
    setCurrentCard(null)
    setSessionProgress(null)
    setIsSessionCompleted(false)
    navigate(needsOnboarding ? '/onboarding' : '/')

    // Sync projects from backend (if JWT available)
    try {
      const { results: backendProjects } = await api.listProjects()
      if (backendProjects.length > 0) {
        const allLikedIds = [...new Set(backendProjects.flatMap(p => extractLikedIds(p.liked_ids)))]
        const allCards = await api.getBuildings(allLikedIds)
        if (run !== loginRunRef.current) return
        const cardMap = Object.fromEntries(allCards.map(c => [c.image_id, c]))
        const mapped = backendProjects.map(p => ({
          id: String(p.project_id),
          backendId: String(p.project_id),
          projectName: p.name,
          visibility: p.visibility || 'public',
          isTemp: p.is_temp ?? false,
          filters: p.filters || {},
          likedBuildings: extractLikedIds(p.liked_ids).map(bid => cardMap[bid]).filter(Boolean),
          swipedIds: [...extractLikedIds(p.liked_ids), ...(p.disliked_ids || [])],
          predictedLikes: [],
          finalReport: p.final_report || null,
          reportImage: p.report_image || null,
          reportImageMime: p.report_image_mime || null,
          axisScores: p.axis_scores || null,
          sessionId: p.latest_session_id || null,
          latestSessionMeta: p.latest_session_meta || null,
          createdAt: p.created_at,
          deckImages: null,
        }))
        const activeId = activeProjectIdRef.current
        setProjects(prev => mergeSyncedProjects(prev, mapped, activeId))
      }
    } catch {
      // Project sync failed -- the list stored on this device stays
    } finally {
      if (run === loginRunRef.current) {
        loginSyncedRef.current = true
        setLoginSyncing(false)
      }
    }
  }

  function handleLogout() {
    if (loggingOut.current) return
    loggingOut.current = true
    loginRunRef.current++
    const refresh = localStorage.getItem('archithon_refresh')
    api.logout(refresh)   // blacklists refresh token, clears JWT from localStorage
    // Purge ALL archithon_chat_* keys so stale chat doesn't surface on a shared device.
    purgeChatCache()
    reportImageJobs.reset()
    reportJobs.reset()
    sessionStorage.removeItem('archithon_user')
    sessionStorage.removeItem(ONBOARDING_FLAG_KEY)
    // Clear Discovery session so a re-login starts a brand-new collection
    sessionStorage.removeItem('discovery_draft_id')
    sessionStorage.removeItem('discovery_draft_likes')
    sessionStorage.removeItem('discovery_deck_v4')
    sessionStorage.removeItem('discovery_seen_ids')
    sessionStorage.removeItem('discovery_continue_after_trigger')
    setUserId(null)
    setProjects([])
    setActiveProjectId(null)
    setCurrentCard(null)
    setSessionProgress(null)
    setIsSessionCompleted(false)
    loggingOut.current = false
    navigate('/login')
  }

  // Resume an interrupted swipe session from a board card.
  // boardId == project_id (String). Looks up the local project entry to get
  // its filters + stored sessionId, then navigates to /swipe.
  // BUG #2 fix: if the board is NOT in local `projects` (e.g. invoked from
  // BoardDetailPage which fetches its own board list), fetch the project from
  // the API, build a synthetic local entry, upsert it into `projects`, then
  // initSession with project_id so the backend resumes by project (Case #3).
  async function handleResumeProject(boardId) {
    const id = String(boardId)
    let project = projects.find(p => p.id === id)
    if (!project) {
      // Board not in local state — fetch from API and build a minimal entry.
      let fetched = null
      try {
        fetched = await api.getProject(id)
      } catch { /* fall through — initSession will handle the failure */ }
      const syntheticProject = {
        id,
        backendId: fetched?.project_id || id,
        projectName: fetched?.name || 'Untitled',
        filters: fetched?.filters || {},
        likedBuildings: [],
        swipedIds: [],
        predictedLikes: [],
        sessionId: fetched?.latest_session_id || null,
        createdAt: fetched?.created_at || new Date().toISOString(),
        deckImages: null,
        visibility: fetched?.visibility || 'public',
        isTemp: fetched?.is_temp ?? false,
        // Seed the existing report/image so the session-complete guards know a
        // report already exists (regenerate only if new likes arrive).
        ...(fetched?.final_report ? { finalReport: fetched.final_report } : {}),
        ...(fetched?.axis_scores ? { axisScores: fetched.axis_scores } : {}),
        ...(fetched?.report_image ? { reportImage: fetched.report_image, reportImageMime: fetched.report_image_mime } : {}),
        likesSinceResume: 0,
      }
      setProjects(prev => prev.find(p => p.id === id) ? prev : [...prev, syntheticProject])
      project = syntheticProject
    } else {
      setProjects(prev => prev.map(p => p.id === id ? { ...p, likesSinceResume: 0 } : p))
    }
    setActiveProjectId(id)
    navigate('/swipe')
    await initSession(id, project.filters, project.sessionId || null, null, project.projectName)
  }

  // ── SaveBoardModal callbacks ────────────────────────────────────────────────
  function handleBoardSaved({ name, visibility }) {
    if (saveModalProject?.localId) {
      setProjects(prev => prev.map(p =>
        p.id === saveModalProject.localId
          ? { ...p, isTemp: false, projectName: name, visibility }
          : p
      ))
    }
    setShowSaveModal(false)
    setSaveModalProject(null)
    setTempCompletedProject(null)
    // Land on the shared persona report page (FULL-REPORT-UI-1); it shows the
    // "saved" toast itself (location.state.saved), so no global toast here.
    const savedBackendId = saveModalProject?.backendId
    navigate(savedBackendId ? `/board/${savedBackendId}` : '/user/me', { state: { saved: true } })
  }

  // CTA entry point from ResultsPage. A board that is already saved has nothing
  // to name, so it skips straight to the profile; a temp one opens the sheet.
  function handleRequestSave(project) {
    // Same id resolution as ResultsPage (falls back to project.id) so the CTA
    // never silently skips the save for a temp board lacking backendId.
    const backendId = resolveProjectBackendId(project)
    if (!backendId || !project?.isTemp) {
      navigate('/user/me')
      return
    }
    setSaveModalProject({
      backendId,
      finalReport: project.finalReport,
      localId: project.id,
    })
    setShowSaveModal(true)
  }

  function handleBoardSaveClose() {
    setShowSaveModal(false)
    setSaveModalProject(null)
  }

  // Returns true only when the board is really gone: deleted via the API, or
  // removed locally because it never had a backend row. API failure → false
  // (banner stays so the user can retry). Busy ref blocks double-clicks.
  const tempDeleteBusyRef = useRef(false)
  async function handleTempDelete() {
    const proj = tempCompletedProject
    if (!proj || tempDeleteBusyRef.current) return false
    tempDeleteBusyRef.current = true
    try {
      if (proj.backendId) {
        await api.deleteProject(proj.backendId).catch(err => {
          if (err?.status !== 404) throw err // 404: already deleted on another device
        })
      }
      if (proj.localId) {
        setProjects(prev => prev.filter(p => p.id !== proj.localId))
      }
      setTempCompletedProject(null)
      return true
    } catch {
      return false
    } finally {
      tempDeleteBusyRef.current = false
    }
  }
  // ────────────────────────────────────────────────────────────────────────────

  // Drop a left-behind board only if it is truly empty (utils/discardableBoard).
  // Runs in the background; never delays navigation.
  async function discardIfAbandoned(project) {
    // Pending likes are read before the first await: a like still saving counts.
    if (!await discardBoard(project, getPendingLikeCards().length)) return
    setProjects(prev => prev.filter(p => p.backendId !== project.backendId))
  }

  function exitSwipe(path) {
    discardIfAbandoned(activeProject)
    setActiveProjectId(null)
    navigate(path)
  }

  const sharedLayoutProps = {
    userId,
    onLogout: handleLogout,
    activeProject,
    activeProjectId,
    currentCard,
    sessionProgress,
    isSessionCompleted,
    isSwipeLoading,
    isResultLoading,
    keepExploringChosen,
    onSwipe: handleSwipeCard,
    onExtendSession: handleExtendSession,
    onViewResults: () => { goToResults(activeProject) },
    cardResetToken,
    onExitToNewProject: () => exitSwipe('/search'),
    onExitToHome: () => exitSwipe('/discovery'),
    nextCard: prefetchCard,
  }

  return (
    <ErrorBoundary>
      <Routes>
        <Route path="/login" element={
          userId ? <Navigate to="/" replace /> : (
            <Suspense fallback={<RouteFallback />}>
              <LoginPage onLogin={handleLogin} />
            </Suspense>
          )
        } />

        <Route path="/auth/kakao/callback" element={
          <Suspense fallback={<RouteFallback />}>
            <KakaoCallbackPage onLogin={handleLogin} />
          </Suspense>
        } />

        <Route path="/onboarding" element={
          userId ? (
            <Suspense fallback={<RouteFallback />}>
              <OnboardingPage />
            </Suspense>
          ) : <Navigate to="/login" replace />
        } />

        <Route element={
          <ProtectedRoute userId={userId}>
            <MainLayout {...sharedLayoutProps} />
          </ProtectedRoute>
        }>
          <Route index element={<Navigate to="/search" replace />} />
          <Route path="discovery" element={<DiscoveryPage showToast={setGlobalToast} onLogout={handleLogout} />} />
          <Route path="search" element={
            <TasteStartPage
              onStartTaste={handleStartTaste} onLogout={handleLogout} showToast={setGlobalToast}
              reentry={tempCompletedProject ? (
                // Re-entry banner — rendered in TasteStartPage's flow (empty state only).
                <ReportReentryBanner
                  project={tempCompletedProject}
                  onSave={() => {
                    setSaveModalProject(tempCompletedProject)
                    setShowSaveModal(true)
                  }}
                  onDelete={async () => {
                    if (await handleTempDelete()) {
                      setGlobalToast({ message: t('modalB3.reportBanner.deleted'), type: 'info' })
                    }
                  }}
                />
              ) : null}
            />
          } />
          <Route path="swipe" element={null} />
          <Route path="library" element={<Navigate to="/user/me" replace />} />
          <Route path="library/:folderId" element={<Navigate to="/user/me" replace />} />
          <Route path="user/me" element={<UserProfilePage {...sharedLayoutProps} />} />
          <Route path="user/:userId" element={<UserProfilePage {...sharedLayoutProps} />} />
          <Route path="result/:sessionId" element={<ResultsPage projects={projects} setProjects={setProjects} onReportGenerated={handleReportGenerated} awaitSwipesSettled={awaitSwipesSettled} settleWait={settleWait} getPendingLikeCards={getPendingLikeCards} onLogout={handleLogout} onRequestSave={handleRequestSave} />} />
          <Route path="buildings/:buildingId" element={<BuildingDetailPage onLogout={handleLogout} />} />
          <Route path="board/:boardId" element={<BoardRoute onResume={handleResumeProject} onLogout={handleLogout} />} />
          {/* Legacy URL: the report now lives on /board/:boardId (state kept for the post-save toast). */}
          <Route path="board/:boardId/report" element={<BoardReportRedirect />} />
          <Route path="upload" element={<UploadWorkPage onLogout={handleLogout} />} />
          <Route path="my/liked-offices" element={<Navigate to="/user/me" replace />} />
          <Route path="architects/:architectId" element={<ArchitectProfilePage onLogout={handleLogout} />} />
          <Route path="notifications" element={<NotificationInboxScreen onLogout={handleLogout} />} />
          <Route path="assessment" element={<AssessmentPage onLogout={handleLogout} />} />
          <Route path="people" element={<PeopleDiscoveryPage onLogout={handleLogout} />} />
          {/* FRONT-MESSAGES-TAB-1 — 메시지 탭. /messages = 받은 요청 + 대화 목록,
              /messages/:conversationId = 대화. 같은 페이지가 둘 다 렌더한다. */}
          <Route path="messages" element={<MessagesPage onLogout={handleLogout} />} />
          <Route path="messages/:conversationId" element={<MessagesPage onLogout={handleLogout} />} />
          {/* FRONT-COMP-PROTO-1 — 공모전 팀빌딩 프로토타입. Social 탭의 두 번째
              세그먼트. 목 데이터 + localStorage 만 쓰며 백엔드가 없다. */}
          <Route path="competitions" element={<CompetitionListPage onLogout={handleLogout} />} />
          <Route path="competitions/:competitionId" element={<CompetitionDetailPage onLogout={handleLogout} />} />
          <Route path="settings" element={<SettingsPage onLogout={handleLogout} />}>
            <Route path="edit-profile" element={<EditProfileScreen onLogout={handleLogout} />} />
            <Route path="account" element={<AccountScreen onLogout={handleLogout} />} />
            <Route path="notifications" element={<NotificationsScreen onLogout={handleLogout} />} />
            <Route path="appearance" element={<AppearanceScreen onLogout={handleLogout} />} />
          </Route>
          {/* ADMIN-DASH-1: operator dashboard + DB Check (URL / Settings entry, no TabBar link) */}
          <Route path="admin" element={<AdminGate />}>
            <Route index element={<AdminPage onLogout={handleLogout} />} />
            <Route path="db-check" element={<DbCheckPage />} />
          </Route>
          <Route path="db-check" element={<Navigate to="/admin/db-check" replace />} />
        </Route>

        <Route path="*" element={<NotFoundRedirect userId={userId} showToast={setGlobalToast} message={t('notFound')} />} />
      </Routes>

      {swipeError && (
        <div style={{
          position: 'fixed', bottom: 'var(--tabbar-clearance)', left: '50%', transform: 'translateX(-50%)',
          background: 'rgba(220, 38, 38, 0.92)', color: '#fff', padding: '10px 20px',
          borderRadius: 8, fontSize: 14, fontWeight: 500, zIndex: 9999,
          pointerEvents: 'none', boxShadow: '0 4px 12px rgba(0,0,0,0.3)',
        }}>
          {swipeError}
        </div>
      )}

      {globalToast && (
        <div style={{
          position: 'fixed',
          bottom: location.pathname === '/search' ? 'calc(var(--tabbar-clearance) + 76px)' : 'var(--tabbar-clearance)',
          left: '50%',
          transform: 'translateX(-50%)',
          background: 'color-mix(in srgb, var(--color-surface, #F6F8FA) 72%, transparent)',
          backdropFilter: 'blur(12px)',
          WebkitBackdropFilter: 'blur(12px)',
          border: globalToast.type === 'success'
            ? '1px solid var(--accent-2, #8250DF)'
            : globalToast.type === 'error'
              ? '1px solid var(--color-destructive, #D73A49)'
              : '1px solid var(--color-border, rgba(0,0,0,0.08))',
          borderRadius: 999,
          padding: '10px 16px',
          fontSize: 14,
          fontWeight: 500,
          color: 'var(--color-text, #1F2328)',
          zIndex: 9998,
          pointerEvents: 'none',
          whiteSpace: 'nowrap',
          boxShadow: '0 4px 12px rgba(0,0,0,0.12)',
        }}>
          {globalToast.message}
        </div>
      )}

      {/* SaveBoardModal — shown after report completion for temp projects, or from banner */}
      {showSaveModal && saveModalProject && (
        <Suspense fallback={null}>
          <SaveBoardModal
            projectId={saveModalProject.backendId}
            finalReport={saveModalProject.finalReport}
            onSaved={handleBoardSaved}
            onClose={handleBoardSaveClose}
          />
        </Suspense>
      )}

      {verifyGateOpen && (
        <Suspense fallback={null}>
        <VerifyGateModal
          reason={verifyGateReason}
          onClose={() => {
            setVerifyGateOpen(false)
          }}
          onPromoted={async (user, merged) => {
            setVerifyGateOpen(false)

            if (merged) {
              // Branch 1: guest deleted, merged into existing verified account.
              // Re-run full login flow to re-sync userId, projects, localStorage.
              if (user) await handleLogin(user, { mergedGuest: true })
              window.dispatchEvent(new CustomEvent('archithon:verified'))
              setGlobalToast({ message: t('auth.toastVerifiedMerged'), type: 'success' })
              return
            }

            // Branch 2: in-place promote (guest user_id preserved, is_guest → false).
            // Update user object if provided (e.g. re-fetch /auth/me/ to refresh state).
            if (user) {
              const id = user.user_id || user.id
              if (id) sessionStorage.setItem('archithon_user', String(id))
              if (user.access) api.setTokens(user.access, user.refresh)
            }

            // Let status-dependent UI (FollowCta) refetch now that is_guest is false.
            window.dispatchEvent(new CustomEvent('archithon:verified'))

            setGlobalToast({
              message: verifyGateReason === 'messaging'
                ? t('messaging.verifiedToast')
                : verifyGateReason === 'old-id'
                  ? t('auth.toastGoogleLinked')
                  : t('auth.toastVerifiedCanCreate'),
              type: 'success',
            })
          }}
        />
        </Suspense>
      )}
    </ErrorBoundary>
  )
}
