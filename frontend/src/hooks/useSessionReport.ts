import { useState, useRef } from 'react'
import * as api from '../api/client.ts'
import { reportImageJobs } from './useReportImageJob.ts'
import { reportJobs } from './useReportJobs.ts'
import { shouldRegenerateAfterSession, shouldFetchBoardBeforeReport, isReportKnownFresh, pickServerBoardName, countDistinctLikedCards, regenClientLikedCount } from '../utils/reportStale.ts'
import { createSwipeSettler } from '../utils/swipeSettle.ts'
import { createSettleWait } from '../utils/settleWait.ts'

/** The report step of a swipe session and the wait for swipes still saving. */
export function useSessionReport({ navigate, setProjects, onTempReportReady }) {
  const [isResultLoading, setIsResultLoading] = useState(false)
  // Uncommitted recordSwipe() POSTs + waiter registry: report generation awaits
  // the last swipe so it never builds from a liked set missing the final like.
  const swipeSettlerRef = useRef(null)
  if (!swipeSettlerRef.current) swipeSettlerRef.current = createSwipeSettler()
  // The Finish-click wait (timeline + choices), shared by goToResults and
  // ResultsPage so both see one state and "save now" releases both.
  const [settleWait] = useState(() => createSettleWait(swipeSettlerRef.current))
  const awaitSwipesSettled = () => settleWait.start()
  // The liked card whose POST has not committed yet (swipes are serialized).
  const pendingLikeRef = useRef(null)
  const getPendingLikeCards = () => (pendingLikeRef.current ? [pendingLikeRef.current] : [])
  // For the swipe-completion flow, which has already released its own unit.
  const awaitOtherSwipesSettled = () => swipeSettlerRef.current.wait()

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
        onTempReportReady({ backendId, finalReport, localId })
      }
    } catch (err) {
      console.error(`[reportPath:ensureFreshReport] project=${backendId}`, err)
    }
  }
  // ── End shared results navigation ─────────────────────────────────────────

  return {
    swipeSettlerRef, settleWait, awaitSwipesSettled, pendingLikeRef, getPendingLikeCards,
    awaitOtherSwipesSettled, isResultLoading, setIsResultLoading, goToResults, ensureFreshReport,
  }
}
