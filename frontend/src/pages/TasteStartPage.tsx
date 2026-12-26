import { useState, useRef, useEffect } from 'react'
import { recognizeTaste, findTasteCards } from '../api/taste.ts'
import { submitCardReport, cancelCardReport, submitQueryReport, cancelQueryReport } from '../api/feedback.ts'
import { useTranslation } from '../i18n/index.ts'
import PageLogoHeader from '../components/PageLogoHeader.tsx'
import PageTopControls from '../components/PageTopControls.tsx'
import PageBackButton from '../components/PageBackButton.tsx'
import { stepIndex, isTypingTarget, buildStartDeck } from '../utils/tasteStart.ts'
import Round from './tasteStart/Round.tsx'
import Composer from './tasteStart/Composer.tsx'
import { LoadingBlock, UserBubble } from './tasteStart/RoundBlocks.tsx'
import QueryReportSheet from './tasteStart/QueryReportSheet.tsx'
import { loadRounds } from './tasteStart/shared.ts'

const MAX_EXCLUDE = 100

export default function TasteStartPage({ onStartTaste, onLogout, showToast, reentry = null }) {
  const { t, language } = useTranslation()
  const userId = sessionStorage.getItem('archithon_user') || 'anon'
  const storageKey = `archithon_taste_${userId}_new`

  const [rounds, setRounds] = useState(() => loadRounds(storageKey))
  const [pending, setPending] = useState(null) // { text } while recognize is in flight
  const [input, setInput] = useState('')
  const [error, setError] = useState('')
  const [busyRoundId, setBusyRoundId] = useState(null)
  const [starting, setStarting] = useState(false)
  const scrollRef = useRef(null)
  const endRef = useRef(null)
  const composerRef = useRef(null)
  const [composerH, setComposerH] = useState(84)
  const roundsRef = useRef(rounds)
  const [sheetRoundId, setSheetRoundId] = useState(null) // round whose query-report sheet is open
  const sheetOpenRef = useRef(false)
  const recognizeReq = useRef(0) // request-id: stale recognize responses are ignored

  useEffect(() => { roundsRef.current = rounds }, [rounds])
  useEffect(() => { sheetOpenRef.current = sheetRoundId !== null }, [sheetRoundId])

  // Persist rounds (refresh keeps them).
  useEffect(() => {
    try { sessionStorage.setItem(storageKey, JSON.stringify(rounds)) } catch { /* quota: ignore */ }
  }, [storageKey, rounds])

  const latest = rounds[rounds.length - 1] || null
  const sheetRound = rounds.find(r => r.id === sheetRoundId) || null
  const inRounds = rounds.length > 0 || pending !== null

  // Arrow keys act on the latest round, never while typing.
  useEffect(() => {
    function onKey(e) {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (isTypingTarget(document.activeElement) || sheetOpenRef.current) return
      const last = roundsRef.current[roundsRef.current.length - 1]
      if (!last || last.cards.length === 0) return
      e.preventDefault()
      const dir = e.key === 'ArrowRight' ? 1 : -1
      setRounds(prev => prev.map(r => r.id === last.id ? { ...r, index: stepIndex(r.index, dir, r.cards.length) } : r))
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // Measure the fixed composer (grows with error text) instead of hard-coding it.
  useEffect(() => {
    const el = composerRef.current
    if (!el) return undefined
    const measure = () => {
      setComposerH(Math.ceil(el.getBoundingClientRect().height))
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [inRounds])

  // Scroll the new round (or the loading placeholder) into view.
  useEffect(() => {
    if (pending) {
      endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    } else if (latest) {
      const sc = scrollRef.current
      const el = sc?.querySelector(`#taste-round-${latest.id}`)
      if (!sc || !el) return
      const scTop = sc.getBoundingClientRect().top
      // Prefer the round top just below the fixed top controls (top 16 + 28 = 44, +20 air)
      // so the user's query bubble stays visible ...
      let target = el.getBoundingClientRect().top - scTop + sc.scrollTop - 64
      // ... but never at the cost of the primary CTA sliding under the fixed composer.
      const cta = el.querySelector('[data-taste-cta]')
      const composerTop = composerRef.current?.getBoundingClientRect().top
      if (cta && composerTop != null) {
        const ctaBottom = cta.getBoundingClientRect().bottom - scTop + sc.scrollTop
        target = Math.max(target, ctaBottom + 12 - (composerTop - scTop))
      }
      sc.scrollTo({ top: Math.max(0, target), behavior: 'smooth' })
    }
  }, [latest?.id, pending]) // eslint-disable-line react-hooks/exhaustive-deps

  function stepRound(id, dir) {
    setRounds(prev => prev.map(r => r.id === id ? { ...r, index: stepIndex(r.index, dir, r.cards.length) } : r))
  }

  function errorMessage(err) {
    if (err?.status === 403 && err?.data?.detail === 'verify_required') {
      const reason = err?.data?.reason || 'board_limit_reached'
      window.dispatchEvent(new CustomEvent('archithon:verify-required', { detail: { reason } }))
      return ''
    }
    return err?.status === 429 ? t('search.tasteRateLimited') : t('search.tasteError')
  }

  async function handleSend() {
    const text = input.trim()
    if (!text || pending) return
    setError('')
    setPending({ text })
    const reqId = ++recognizeReq.current
    try {
      const res = await recognizeTaste({ text })
      if (reqId !== recognizeReq.current) return
      const round = {
        id: `r${Date.now()}`,
        text,
        source: res.source,
        tags: res.tags,
        cards: res.cards,
        reports: {},
        queryReport: null,
        shown: res.cards.map(c => c.card.image_id),
        index: 0,
        exhausted: false,
      }
      setRounds(prev => [...prev, round])
      setInput('')
    } catch (err) {
      if (reqId !== recognizeReq.current) return
      setError(errorMessage(err)) // typed text stays in the composer
    } finally {
      if (reqId === recognizeReq.current) setPending(null)
    }
  }

  async function handleFindAgain(id) {
    const round = rounds.find(r => r.id === id)
    if (!round || busyRoundId) return
    setBusyRoundId(id)
    setError('')
    try {
      const cards = await findTasteCards({ tags: round.tags, excludeIds: round.shown })
      setRounds(prev => prev.map(r => {
        if (r.id !== id) return r
        if (cards.length === 0) return { ...r, exhausted: true }
        const shown = [...new Set([...r.shown, ...cards.map(c => c.card.image_id)])]
        return { ...r, cards, shown, index: 0, exhausted: false }
      }))
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusyRoundId(null)
    }
  }

  async function handleStart(round) {
    if (starting || round.cards.length === 0) return
    const { startIds, excludeIds } = buildStartDeck({
      cards: round.cards, shown: round.shown, reports: round.reports, max: MAX_EXCLUDE,
    })
    if (startIds.length === 0) return
    setStarting(true)
    setError('')
    let status = 'error'
    try {
      status = await onStartTaste({
        projectName: '',
        rawQuery: round.text,
        tags: round.tags,
        startIds,
        excludeIds,
      })
    } catch { status = 'error' }
    // Keep the conversation in sessionStorage until the session really started.
    if (status === 'ok') {
      try { sessionStorage.removeItem(storageKey) } catch { /* ignore */ }
    } else if (status !== 'verify') {
      setError(t('search.tasteStartFailed')) // the verify modal is the only UI for 403
    }
    setStarting(false)
  }

  function notify(message, type = 'info') { showToast?.({ message, type }) }
  function patchRound(id, fn) { setRounds(prev => prev.map(r => (r.id === id ? fn(r) : r))) }

  async function handleCardReport(roundId, j, form) {
    const round = roundsRef.current.find(r => r.id === roundId)
    const item = round?.cards[j]
    if (!item) return false
    const id = item.card.image_id
    const again = !!round.reports?.[id]
    try {
      await submitCardReport({
        round_key: round.id,
        query_text: round.text,
        tags: round.tags,
        source: round.source || 'dictionary',
        language: language === 'en' ? 'en' : 'ko',
        canonical_bld_id: id,
        card_rank: j + 1,
        hit: item.hit,
        total: item.total,
        reason: form.reason || null,
        sub_reasons: form.sub,
        wrong_tags: form.reason === 'tag' ? form.tags : [],
        comment: form.text,
      })
    } catch {
      notify(t('search.tasteReportFailed'), 'error')
      return false
    }
    patchRound(roundId, r => ({ ...r, reports: { ...(r.reports || {}), [id]: form } }))
    notify(again ? t('search.tasteToastEdited') : t('search.tasteToastReported'), 'success')
    return true
  }

  async function handleCardCancel(roundId, j) {
    const round = roundsRef.current.find(r => r.id === roundId)
    const id = round?.cards[j]?.card.image_id
    if (!id) return false
    try {
      await cancelCardReport({ round_key: round.id, canonical_bld_id: id })
    } catch {
      notify(t('search.tasteReportFailed'), 'error')
      return false
    }
    patchRound(roundId, r => {
      const reports = { ...(r.reports || {}) }
      delete reports[id]
      return { ...r, reports }
    })
    notify(t('search.tasteToastCanceled'), 'info')
    return true
  }

  async function handleQuerySubmit(roundId, form) {
    const round = roundsRef.current.find(r => r.id === roundId)
    if (!round) return
    const again = !!round.queryReport
    try {
      await submitQueryReport({
        round_key: round.id,
        query_text: round.text,
        tags: round.tags,
        source: round.source || 'dictionary',
        language: language === 'en' ? 'en' : 'ko',
        wrong_tags: form.tags,
        comment: form.text,
      })
    } catch {
      notify(t('search.tasteReportFailed'), 'error')
      return
    }
    patchRound(roundId, r => ({ ...r, queryReport: form }))
    setSheetRoundId(null)
    notify(again ? t('search.tasteToastEdited') : t('search.tasteToastQuerySent'), 'success')
  }

  async function handleQueryCancel(roundId) {
    try {
      await cancelQueryReport({ round_key: roundId })
    } catch {
      notify(t('search.tasteReportFailed'), 'error')
      return
    }
    patchRound(roundId, r => ({ ...r, queryReport: null }))
    setSheetRoundId(null)
    notify(t('search.tasteToastCanceled'), 'info')
  }

  function handleNewConversation() {
    if (rounds.length > 0 && !window.confirm(t('search.newConversationConfirm'))) return
    recognizeReq.current++ // invalidate any in-flight recognize
    setRounds([])
    setPending(null)
    setInput('')
    setError('')
    try { sessionStorage.removeItem(storageKey) } catch { /* ignore */ }
  }

  const errorEl = error ? (
    <div role="alert" style={{ fontSize: 'var(--fs-caption)', color: 'var(--color-destructive)', marginTop: 8 }}>{error}</div>
  ) : null

  return (
    <div style={{
      height: 'var(--page-height)', overflow: 'hidden', background: 'var(--color-bg)',
      display: 'flex', flexDirection: 'column',
    }}>
      <PageTopControls
        band
        onLogout={onLogout}
        leading={
          <PageBackButton
            inline
            onClick={handleNewConversation}
            label={t('search.newConversation')}
            icon={
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="1 4 1 10 7 10" />
                <path d="M3.51 15a9 9 0 1 0 .49-4.5" />
              </svg>
            }
          />
        }
      />

      {!inRounds ? (
        <div style={{
          flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column',
          alignItems: 'center',
          paddingTop: reentry ? 56 : 24, paddingLeft: 16, paddingRight: 16, paddingBottom: 'var(--tabbar-clearance)',
        }}>
          {/* margin:auto centers when there is room and, unlike justify-content:center,
              never clips the top when the banner makes the column taller than the screen. */}
          <div style={{ width: '100%', maxWidth: 420, margin: 'auto 0' }}>
            {reentry && <div style={{ marginBottom: 20 }}>{reentry}</div>}
            <PageLogoHeader padding="0" marginBottom={20} />
            <h2 style={{
              fontSize: 30, fontWeight: 500, lineHeight: 1.25, margin: '0 0 24px',
              textAlign: 'center', letterSpacing: '-0.01em', color: 'var(--color-text)',
            }}>
              {t('search.tasteHeadlineLine1')}<br />
              <span style={{ color: 'var(--accent-1)' }}>{t('search.tasteHeadlineLine2')}</span>
            </h2>
            <Composer
              value={input} onChange={setInput} onSubmit={handleSend}
              disabled={false} rows={3}
              placeholder={t('search.tastePlaceholder')} sendLabel={t('search.tasteSend')}
            />
            {errorEl}
          </div>
        </div>
      ) : (
        <>
          <div ref={scrollRef} style={{
            flex: 1, overflowY: 'auto', overflowX: 'hidden', padding: '0 16px',
            paddingBottom: `calc(var(--tabbar-clearance) + ${composerH}px)`,
          }}>
            <div style={{ width: '100%', maxWidth: 480, margin: '0 auto', display: 'flex', flexDirection: 'column', gap: 36 }}>
              <PageLogoHeader padding="60px 16px 6px" />
              {rounds.map(r => (
                <Round
                  key={r.id} round={r} isLatest={pending === null && r.id === latest?.id} language={language} t={t}
                  busy={busyRoundId === r.id} starting={starting}
                  onStep={stepRound} onFindAgain={handleFindAgain} onStart={handleStart}
                  onCardReport={handleCardReport} onCardCancel={handleCardCancel} onQuerySheet={setSheetRoundId} sheetOpen={sheetRoundId !== null}
                />
              ))}
              {pending && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
                  <UserBubble text={pending.text} />
                  <LoadingBlock label={t('search.tasteRoundLoading')} />
                </div>
              )}
              <div ref={endRef} />
            </div>
          </div>

          <div ref={composerRef} style={{
            position: 'fixed', bottom: 'var(--tabbar-clearance)', left: 0, right: 0,
            padding: '12px 16px', zIndex: 30,
            background: 'linear-gradient(to top, var(--color-bg) 80%, transparent)',
          }}>
            <div style={{ maxWidth: 480, margin: '0 auto' }}>
              <Composer
                value={input} onChange={setInput} onSubmit={handleSend}
                disabled={pending !== null} rows={1}
                placeholder={t('search.inputPlaceholder')} sendLabel={t('search.tasteSend')}
              />
              {errorEl}
            </div>
          </div>
        </>
      )}

      {sheetRound && (
        <QueryReportSheet
          key={sheetRound.id} round={sheetRound} language={language} t={t}
          onClose={() => setSheetRoundId(null)}
          onSubmit={form => handleQuerySubmit(sheetRound.id, form)}
          onCancel={() => handleQueryCancel(sheetRound.id)}
        />
      )}
    </div>
  )
}
