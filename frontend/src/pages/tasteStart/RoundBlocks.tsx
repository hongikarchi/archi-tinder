import ps from '../TasteStartPage.module.css'
import { CARD_W, CARD_MAX_H } from './shared.ts'

export function LoadingBlock({ label }) {
  return (
    <div role="status" aria-label={label} style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 10, padding: '4px 0' }}>
      <div className={ps.skelBlock} style={{ width: CARD_W, aspectRatio: '280 / 380', maxHeight: CARD_MAX_H, borderRadius: 'var(--radius-lg)' }} />
      <span style={{ fontSize: 'var(--fs-caption)', color: 'var(--color-text-muted)' }}>{label}</span>
    </div>
  )
}

export function UserBubble({ text }) {
  return (
    <div style={{ alignSelf: 'flex-end', maxWidth: '85%' }}>
      <div style={{
        padding: '10px 14px', borderRadius: 16, borderBottomRightRadius: 4,
        fontSize: 13, lineHeight: 1.5, whiteSpace: 'pre-wrap', wordBreak: 'break-word',
        background: 'var(--color-user-bubble)', color: 'var(--color-user-bubble-text)',
      }}>{text}</div>
    </div>
  )
}
