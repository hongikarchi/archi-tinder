import { useMemo } from 'react'
import fb from '../../components/TasteFeedback.module.css'
import { buildChips, tagKey, keptCards } from '../../utils/tasteStart.ts'
import CardStack from './CardStack.tsx'
import { LoadingBlock, UserBubble } from './RoundBlocks.tsx'
import { tagLabel } from './shared.ts'
import ps from '../TasteStartPage.module.css'

function TagChip({ tag, matched, language, t }) {
  const dim = !matched
  return (
    <span
      title={matched ? t('search.tasteTagMatched') : t('search.tasteTagMissed')}
      style={{
        display: 'inline-flex', alignItems: 'center', gap: 4,
        fontSize: 'var(--fs-caption)', fontWeight: 500, padding: '4px 10px', borderRadius: 999,
        color: 'var(--accent-1)',
        background: 'color-mix(in srgb, var(--accent-1) 10%, transparent)',
        border: '1px solid color-mix(in srgb, var(--accent-1) 22%, transparent)',
        opacity: dim ? 0.5 : 1,
        textDecoration: dim ? 'line-through' : 'none',
      }}
    >
      <span aria-hidden="true">{matched ? '✓' : '✕'}</span>
      {tagLabel(tag, language)}
      <span style={{
        position: 'absolute', width: 1, height: 1, margin: -1, padding: 0,
        overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0,
      }}>{` (${matched ? t('search.tasteTagMatched') : t('search.tasteTagMissed')})`}</span>
    </span>
  )
}

export default function Round({ round, isLatest, language, t, busy, starting, onStep, onFindAgain, onStart, onCardReport, onCardCancel, onQuerySheet, sheetOpen }) {
  const front = round.cards[round.index] || round.cards[0]
  const chips = useMemo(() => buildChips(round.tags, front?.matched_keys), [round.tags, front])
  const n = round.cards.length
  const reports = round.reports || {}
  const kept = keptCards(round.cards, reports).length
  return (
    <div id={`taste-round-${round.id}`} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <UserBubble text={round.text} />

      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 6 }}>
        {chips.length > 0 && (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {chips.map(({ tag, matched }) => (
              <TagChip key={tagKey(tag)} tag={tag} matched={matched} language={language} t={t} />
            ))}
          </div>
        )}
        {round.tags.length > 0 && (
          <button type="button" className={fb.queryLink} onClick={() => onQuerySheet(round.id)}>
            {round.queryReport ? t('search.tasteQueryLinkSent') : t('search.tasteQueryLink')}
          </button>
        )}
      </div>

      {n === 0 ? (
        <div style={{ fontSize: 'var(--fs-body)', color: 'var(--color-text-muted)', textAlign: 'center', padding: '16px 0' }}>
          {t('search.tasteNoCards')}
        </div>
      ) : busy ? (
        <LoadingBlock label={t('search.tasteRoundLoading')} />
      ) : (
        <>
          <CardStack
            round={round} index={round.index}
            onStep={dir => onStep(round.id, dir)}
            rankLabel={k => t('search.tasteRankLabel', { n: k })}
            t={t} language={language} sheetOpen={sheetOpen}
            onSubmitReport={(j, form) => onCardReport(round.id, j, form)}
            onCancelReport={j => onCardCancel(round.id, j)}
          />
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6 }}>
            {front && front.total > 0 && (
              <div style={{ fontSize: 'var(--fs-caption)', color: 'var(--color-text-muted)' }}>
                {t('search.tasteTagsMatch', { n: front.total, m: front.hit })}
              </div>
            )}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 'var(--fs-caption)', color: 'var(--color-text-dim)' }}>
              <span>{t('search.tasteCardPosition', { k: round.index + 1, n })}</span>
              <span style={{ display: 'flex', gap: 5 }} aria-hidden="true">
                {round.cards.map((_, j) => (
                  <span key={j} style={{
                    width: 6, height: 6, borderRadius: '50%',
                    background: j === round.index ? 'var(--color-text)' : 'var(--color-surface-3)',
                    boxShadow: reports[round.cards[j].card.image_id] ? '0 0 0 2px var(--color-destructive)' : 'none',
                  }} />
                ))}
              </span>
            </div>
          </div>
        </>
      )}

      {isLatest && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, maxWidth: 360, width: '100%', alignSelf: 'center' }}>
          <button type="button" data-taste-cta="" className={ps.ctaPrimary} disabled={kept === 0 || busy || starting} onClick={() => onStart(round)} aria-busy={starting}>
            {starting ? t('search.tasteStarting') : kept === n ? t('search.tasteStartSwiping') : t('search.tasteStartSwipingN', { n: kept })}
          </button>
          <button type="button" className={ps.ctaSecondary} disabled={busy || starting || round.exhausted} onClick={() => onFindAgain(round.id)}>
            {t('search.tasteFindAgain')}
          </button>
          {round.exhausted && (
            <div style={{ fontSize: 'var(--fs-caption)', color: 'var(--color-text-dim)', textAlign: 'center' }}>
              {t('search.tasteNoMoreCards')}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
