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
import * as api from './api/client.ts'
import { extractLikedIds, purgeChatCache } from './utils/appHelpers.ts'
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
import { createBoardDiscarder } from './utils/discardableBoard.ts'
import { seedLoginProjects, mergeSyncedProjects, reentryTargets, toLocalProjects } from './utils/loginSync.ts'
import { ONBOARDING_FLAG_KEY } from './utils/onboardingFlag.ts'
import { clearDiscoverySession } from './utils/discoveryDeck.ts'
import { useSessionReport } from './hooks/useSessionReport.ts'
import { useSwipeSession } from './hooks/useSwipeSession.ts'
import AppToasts from './components/AppToasts.tsx'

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

  const [activeProjectId, setActiveProjectId] = useState(() => {
    const id = sessionStorage.getItem('archithon_user')
    return localStorage.getItem(`archithon_activeId_${id}`) || null
  })
  const [projects, setProjects] = useState(() => {
    const id = sessionStorage.getItem('archithon_user')
    return JSON.parse(localStorage.getItem(`archithon_projects_${id}`) || '[]')
  })

  const report = useSessionReport({ navigate, setProjects, onTempReportReady: setSaveModalProject })
  const { settleWait, awaitSwipesSettled, getPendingLikeCards, isResultLoading, goToResults } = report
  const [discardBoard] = useState(() => createBoardDiscarder({
    getBoard: id => api.getProject(id, { throwOnError: true }),
    deleteBoard: id => api.deleteProject(id),
  }))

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

  const {
    currentCard, cardResetToken, prefetchCard, sessionProgress, isSwipeLoading, isSessionCompleted,
    swipeError, setSwipeError, keepExploringChosen, activeProjectIdRef,
    applySessionResponse, initSession, handleSwipeCard, clearCard,
  } = useSwipeSession({ userId, projects, setProjects, activeProjectId, pathname: location.pathname, report })

  const activeProject = projects.find(p => p.id === activeProjectId) || null

  const loggingOut = useRef(false)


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
    clearDiscoverySession()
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
    clearCard()
    navigate(needsOnboarding ? '/onboarding' : '/')

    // Sync projects from backend (if JWT available)
    try {
      const { results: backendProjects } = await api.listProjects()
      if (backendProjects.length > 0) {
        const allLikedIds = [...new Set(backendProjects.flatMap(p => extractLikedIds(p.liked_ids)))]
        const allCards = await api.getBuildings(allLikedIds)
        if (run !== loginRunRef.current) return
        const mapped = toLocalProjects(backendProjects, allCards)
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
    clearDiscoverySession()
    setUserId(null)
    setProjects([])
    setActiveProjectId(null)
    clearCard()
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

      <AppToasts swipeError={swipeError} globalToast={globalToast} pathname={location.pathname} />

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
