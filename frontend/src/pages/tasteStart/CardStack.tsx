import { useState, useRef, useMemo } from 'react'
import { useImageTelemetry } from '../../hooks/useImageTelemetry.ts'
import TasteCardDetail from '../../components/TasteCardDetail.tsx'
import TasteCardGallery from '../../components/TasteCardGallery.tsx'
import TasteCardReport, { ReportIcon } from '../../components/TasteCardReport.tsx'
import fb from '../../components/TasteFeedback.module.css'
import { buildChips, cardZIndex } from '../../utils/tasteStart.ts'
import { preloadPhoto } from '../../utils/preloadPhoto.ts'
import { CARD_W, CARD_MAX_H, tagLabel } from './shared.ts'
import ps from '../TasteStartPage.module.css'

function CardImage({ card, priority }) {
  const [loaded, setLoaded] = useState(false)
  const [failed, setFailed] = useState(false)
  const showImg = card.image_url && !failed
  const { onLoad, onError } = useImageTelemetry({ buildingId: card.image_id, context: 'taste_start_card' })
  return (
    <>
      {!loaded && <div className="skeleton-shimmer" style={{ position: 'absolute', inset: 0 }} />}
      {showImg ? (
        <img
          src={card.image_url} srcSet={card.image_srcset || undefined}
          alt={card.image_title || ''} draggable={false}
          loading="eager" {...{ fetchpriority: priority ? 'high' : 'auto' }}
          onLoad={e => { setLoaded(true); onLoad(e) }}
          onError={e => { setFailed(true); setLoaded(true); onError(e) }}
          style={{
            width: '100%', height: '100%', objectFit: 'cover', display: 'block',
            opacity: loaded ? 1 : 0, transition: 'opacity 0.3s',
          }}
        />
      ) : null}
    </>
  )
}

const blankUi = id => ({ id, exp: false, gal: false, galSeen: false, panel: false })

export default function CardStack({ round, index, onStep, rankLabel, t, language, onSubmitReport, onCancelReport, sheetOpen }) {
  const cards = round.cards
  const reports = round.reports || {}
  const [dragX, setDragX] = useState(0)
  const [uiState, setUiState] = useState(() => blankUi(null))
  const startX = useRef(null)
  const startT = useRef(0)
  const moved = useRef(false)

  // Detail / gallery / report-panel state belongs to the front card; moving to
  // another card (or a new deck) implicitly resets it.
  const frontItem = cards[index]
  const frontId = frontItem?.card.image_id ?? null
  // Reset when the front card changes (A->B->A must not resurrect A's state)
  // or while the round-report sheet is open (one Escape closes one thing).
  if (uiState.id !== frontId || (sheetOpen && (uiState.exp || uiState.gal || uiState.galSeen || uiState.panel))) {
    setUiState(blankUi(frontId))
  }
  const ui = uiState.id === frontId ? uiState : blankUi(frontId)
  function patch(p) {
    setUiState(prev => ({ ...(prev.id === frontId ? prev : blankUi(frontId)), ...p }))
  }
  const chips = useMemo(
    () => buildChips(round.tags, frontItem?.matched_keys),
    [round.tags, frontItem],
  )

  function onPointerDown(e) {
    // Buttons, the report panel and the gallery close button never start a drag/tap.
    if (e.target.closest?.('[data-nodrag]')) return
    startX.current = e.clientX
    startT.current = Date.now()
    moved.current = false
    e.currentTarget.setPointerCapture?.(e.pointerId)
  }
  function onPointerMove(e) {
    if (startX.current === null) return
    const dx = e.clientX - startX.current
    if (Math.abs(dx) > 8) moved.current = true
    setDragX(Math.max(-120, Math.min(120, dx)))
  }
  function finish(e, cancelled) {
    if (startX.current === null) return
    const dx = e.clientX - startX.current
    startX.current = null
    setDragX(0)
    if (cancelled) return
    if (dx <= -40) onStep(1)
    else if (dx >= 40) onStep(-1)
    else if (!moved.current && Date.now() - startT.current < 300) {
      // tap: close the gallery, else toggle the detail (ignored while reporting)
      if (ui.gal) patch({ gal: false })
      else if (!ui.panel) {
        patch({ exp: !ui.exp })
        // The details hold the gallery button: ask for its first picture now.
        preloadPhoto(frontItem?.card.gallery?.[0], frontItem?.card.gallery_srcset?.[0])
      }
    }
  }

  return (
    <div
      className={ps.stack}
      tabIndex={0}
      role="group"
      aria-label={t('search.tasteCardStackAria')}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={e => finish(e, false)}
      onPointerCancel={e => finish(e, true)}
      style={{ width: `calc(${CARD_W} + 28px)`, margin: '0 auto' }}
    >
      <div style={{ position: 'relative', width: CARD_W, aspectRatio: '280 / 380', maxHeight: CARD_MAX_H }}>
        {cards.map((item, j) => {
          const rel = j - index
          const c = item.card
          const hidden = rel < 0
          const isFront = rel === 0
          const tx = hidden ? -50 : rel * 14 + (isFront ? dragX : 0)
          const scale = hidden ? 0.95 : 1 - 0.05 * rel
          const reported = !!reports[c.image_id]
          const galOpen = isFront && ui.gal
          return (
            <div
              key={c.image_id}
              className={`${ps.card} ${isFront && dragX !== 0 ? ps.cardDragging : ''}`}
              style={{
                width: '100%', height: '100%',
                transform: `translateX(${tx}px) scale(${scale})`,
                opacity: hidden ? 0 : 1,
                zIndex: cardZIndex(rel),
                pointerEvents: isFront ? 'auto' : 'none',
              }}
            >
              <div style={{
                position: 'absolute', inset: 0, transformStyle: 'preserve-3d',
                transform: galOpen ? 'rotateY(180deg)' : 'none',
                transition: 'transform var(--motion-flip) var(--motion-ease)',
              }}>
                <div style={{
                  position: 'absolute', inset: 0, overflow: 'hidden', borderRadius: 'var(--radius-lg)',
                  backfaceVisibility: 'hidden', WebkitBackfaceVisibility: 'hidden',
                  pointerEvents: isFront && !galOpen ? 'auto' : 'none',
                }}>
                  <CardImage card={c} priority={isFront} />
                  <span style={{
                    position: 'absolute', top: 12, left: 12, zIndex: 4,
                    fontSize: 'var(--fs-caption)', fontWeight: 600, color: '#fff',
                    background: 'var(--color-scrim)', borderRadius: 999, padding: '3px 10px',
                  }}>{rankLabel(j + 1)}</span>
                  <TasteCardDetail
                    card={c} t={t}
                    expanded={isFront && ui.exp}
                    captionHidden={isFront && ui.panel}
                    interactive={isFront}
                    onOpenGallery={() => patch({ gal: true, galSeen: true, exp: true })}
                  />
                  {isFront && (
                    <>
                      <div className={`${fb.veil} ${ui.panel ? fb.veilOn : ''}`}>
                        {ui.panel && (
                          <TasteCardReport
                            key={c.image_id}
                            chips={chips}
                            prev={reports[c.image_id] || null}
                            t={t}
                            tagLabel={tag => tagLabel(tag, language)}
                            onClose={() => patch({ panel: false })}
                            onSubmit={async form => {
                              const ok = await onSubmitReport(j, form)
                              if (ok) patch({ panel: false })
                            }}
                            onCancelReport={async () => {
                              const ok = await onCancelReport(j)
                              if (ok) patch({ panel: false })
                            }}
                          />
                        )}
                      </div>
                      <button
                        type="button" data-nodrag=""
                        className={`${fb.reportBtn} ${reported ? fb.reportBtnOn : ''}`}
                        aria-label={t('search.tasteReportAria')} title={t('search.tasteReportAria')}
                        aria-pressed={reported}
                        onClick={() => patch({ panel: !ui.panel, exp: false })}
                      ><ReportIcon /></button>
                    </>
                  )}
                </div>
                {isFront && ui.galSeen && (
                  <div style={{
                    position: 'absolute', inset: 0, overflow: 'hidden', borderRadius: 'var(--radius-lg)',
                    backfaceVisibility: 'hidden', WebkitBackfaceVisibility: 'hidden',
                    transform: 'rotateY(180deg)', background: '#000',
                    pointerEvents: ui.gal ? 'auto' : 'none',
                  }}>
                    <TasteCardGallery
                      card={c} active={ui.gal}
                      closeLabel={t('search.tasteReportClose')}
                      onClose={() => patch({ gal: false })}
                    />
                  </div>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
