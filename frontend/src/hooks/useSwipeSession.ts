import { useState, useEffect, useRef } from 'react'
import * as api from '../api/client.ts'
import { useTranslation } from '../i18n/index.ts'
import { VerifyRequiredError } from '../api/projects.ts'
import { preloadPhoto } from '../utils/preloadPhoto.ts'
import { normalizeFilters, classifySwipeError, isActionCard } from '../utils/appHelpers.ts'

/** The swipe session: the card queue, start/resume and every swipe. */
export function useSwipeSession({ userId, projects, setProjects, activeProjectId, pathname, report }) {
  const {
    swipeSettlerRef, pendingLikeRef, awaitOtherSwipesSettled, setIsResultLoading,
    goToResults, ensureFreshReport,
  } = report
  const { t } = useTranslation()

  const [currentCard, setCurrentCard] = useState(null)
  const [cardResetToken, setCardResetToken] = useState(0)
  const [prefetchCard, setPrefetchCard] = useState(null)
  const [prefetchCard2, setPrefetchCard2] = useState(null)
  const [sessionProgress, setSessionProgress] = useState(null)
  const [isSwipeLoading, setIsSwipeLoading] = useState(false)
  const imagePreloadCache = useRef(new Set())
  const [isSessionCompleted, setIsSessionCompleted] = useState(false)
  const [swipeError, setSwipeError] = useState(null)
  // keepExploringChosen: true once the user LEFT-swipes the action card.
  // Gates the top "Finish & View Report" button so it only appears AFTER the
  // action card is passed, not the moment action_card_shown arrives from the backend.
  const [keepExploringChosen, setKeepExploringChosen] = useState(false)

  // Auto-dismiss swipe error toast after 3 seconds
  useEffect(() => {
    if (!swipeError) return
    const timer = setTimeout(() => setSwipeError(null), 3000)
    return () => clearTimeout(timer)
  }, [swipeError])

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

  // On refresh, re-init swipe session if the user was on the swipe route
  const swipeRestored = useRef(false)
  const swipeLock = useRef(false)
  const swipeRetryCount = useRef(0)
  const swipeRetryTimer = useRef(null)
  const currentCardRef = useRef(null)
  const activeProjectIdRef = useRef(null)

  // Keep currentCardRef in sync so setTimeout closures can read live card identity
  useEffect(() => { currentCardRef.current = currentCard }, [currentCard])
  // Keep activeProjectIdRef in sync so setTimeout closures detect project-switch / session-end
  useEffect(() => { activeProjectIdRef.current = activeProjectId }, [activeProjectId])
  useEffect(() => {
    if (swipeRestored.current) return
    if (pathname === '/swipe' && activeProjectId && userId) {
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

  // Fill the look-ahead slots from the first one: the server can send
  // prefetch_image_2 without prefetch_image, and a card behind an empty slot is lost.
  function setLookAhead(result) {
    const cards = [result.prefetch_image, result.prefetch_image_2].filter(Boolean)
    setPrefetchCard(cards[0] || null)
    setPrefetchCard2(cards[1] || null)
    return cards
  }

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
    setLookAhead(result).forEach(card => preloadImage(card))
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

  async function handleActionCardSwipe(action) {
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
            // applySessionResponse reads this from the server; the pass happened here.
            setKeepExploringChosen(true)
          } catch { /* leave currentCard as-is, user can retry */ }
          finally { setIsSwipeLoading(false) }
        }
      }
    }
  }

  function showNextBeforeSave(action, canInstantSwap, savedPrefetch) {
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
  }

  async function finishCompletedSession(action, project, result) {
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
  }

  function refillQueueTail(result, savedPrefetch2) {
    // User is looking at savedPrefetch (already swapped to currentCard).
    // Queue was shifted: prefetch=savedPrefetch2, prefetch_2=null.
    // The new card goes into the first empty slot.
    // Backend's result.next_image is the card that should come AFTER the
    // entire frontend buffer (backend's exposed_ids now includes [swiped,
    // savedPrefetch, savedPrefetch2, result.next_image]).
    // Use result.next_image to tail-fill the queue.
    // IGNORE result.prefetch_image and result.prefetch_image_2 on the
    // instant-swap path -- they describe the backend's view of rounds past
    // savedPrefetch, but the frontend only advances one step per swipe.
    // Using them would overwrite the frontend's authoritative queue and
    // cause drift (the root cause of "cards stop loading" and "same card
    // twice" bugs before this fix).
    const setTail = savedPrefetch2 ? setPrefetchCard2 : setPrefetchCard
    if (result.next_image) {
      setTail(result.next_image)
      // Action cards have no image to preload; skip preloadImage for them.
      if (result.next_image.image_url && !isActionCard(result.next_image)) {
        preloadImage(result.next_image)
      }
    } else {
      setTail(null)
    }
  }

  async function rebuildQueue(project, result) {
    // Non-instant path: rebuild queue from backend response entirely.
    if (result.next_image) {
      // Wait for the image to download before showing the card so the
      // transition from LoadingCard lands with the image already visible.
      // Action cards have no image — skip preload but still surface the card.
      if (!isActionCard(result.next_image)) {
        await preloadImage(result.next_image, { lookAhead: false })
      }
      setCurrentCard(result.next_image)
    } else if (!result.is_analysis_completed) {
      // Pool temporarily exhausted — fall back to getSessionState (same as page refresh).
      // This re-runs the recommendation engine and returns the correct next card,
      // preventing the frozen/blank state caused by null next_image.
      try {
        const fresh = await api.getSessionState(project.sessionId)
        applySessionResponse(activeProjectId, fresh)
        return
      } catch {
        // If getSessionState also fails, leave currentCard=null (LoadingCard stays,
        // user sees "No more buildings" after loading clears in finally).
      }
    }
    setLookAhead(result).forEach(card => preloadImage(card))
  }

  function handleSwipeFailure(e, { action, canInstantSwap, swipedCard, savedPrefetch, savedPrefetch2 }) {
    // Only revert UI if we hadn't already swapped to a different card
    // When canInstantSwap was true, user is already looking at savedPrefetch -- don't revert
    if (!canInstantSwap) {
      setCurrentCard(swipedCard)
      setPrefetchCard(savedPrefetch)
      setPrefetchCard2(savedPrefetch2)
      // Same card as before, so only a remount brings it back after it flew off.
      setCardResetToken(n => n + 1)
    }
    const { kind, status } = classifySwipeError(e)
    if (kind === 'auth') {
      // core.js already dispatches on 401 — only dispatch here for 403
      if (e?.status !== 401) {
        window.dispatchEvent(new Event('archithon:session-expired'))
      }
      // No message: the app moves to the login screen.
    } else if (kind === 'network' && !canInstantSwap && swipeRetryCount.current < 1) {
      // Auto-retry once on network error, only when card was reverted (non-instant path)
      const retryCardId = swipedCard?.image_id
      const retryProjectId = activeProjectId
      swipeRetryCount.current += 1
      setSwipeError(t('swipe.error.retrying'))
      swipeRetryTimer.current = setTimeout(() => {
        swipeRetryTimer.current = null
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
      if (kind === 'network') {
        setSwipeError(t(canInstantSwap ? 'swipe.error.notSaved' : 'swipe.error.swipeAgain'))
      } else {
        setSwipeError(t(`swipe.error.${kind}`, { status }))
      }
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
      await handleActionCardSwipe(action)
      return
    }
    // ── End action card intercept ──────────────────────────────────────────

    const project = projects.find(p => p.id === activeProjectId)
    if (!project?.sessionId) {
      swipeLock.current = false
      return
    }

    // A swipe made while the auto-retry waits replaces it (the card is back on screen).
    if (swipeRetryTimer.current) {
      clearTimeout(swipeRetryTimer.current)
      swipeRetryTimer.current = null
      swipeRetryCount.current = 0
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

    showNextBeforeSave(action, canInstantSwap, savedPrefetch)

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

      try {
        result = await api.recordSwipe(swipePayload)
      } catch (firstErr) {
        if (classifySwipeError(firstErr).kind !== 'network') throw firstErr
        // Retry once on network error
        result = await api.recordSwipe(swipePayload)
      }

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
        await finishCompletedSession(action, project, result)
      } else {
        if (canInstantSwap) {
          refillQueueTail(result, savedPrefetch2)
        } else {
          await rebuildQueue(project, result)
        }
      }
    } catch (e) {
      handleSwipeFailure(e, { action, canInstantSwap, swipedCard, savedPrefetch, savedPrefetch2 })
    } finally {
      // Still held here = the POST did not commit. A delayed auto-retry runs after
      // the wait has ended, so it does not count towards this wait.
      releaseSwipe({ failed: true })
      setIsSwipeLoading(false)
      swipeLock.current = false
    }
  }

  function clearCard() {
    setCurrentCard(null)
    setSessionProgress(null)
    setIsSessionCompleted(false)
  }

  return {
    currentCard, cardResetToken, prefetchCard, sessionProgress, isSwipeLoading, isSessionCompleted,
    swipeError, setSwipeError, keepExploringChosen, activeProjectIdRef,
    applySessionResponse, initSession, handleSwipeCard, clearCard,
  }
}
