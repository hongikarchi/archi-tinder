import { useEffect, useState } from 'react'
import { useTranslation } from '../i18n/index.ts'
import { promoteErrorText } from './promoteError.ts'
import styles from './DiscoveryPromoteOverlay.module.css'

// Blocking overlay for the trigger-card right-swipe promote call.
// phase: 'loading' | 'error'. Captures all pointer input over the card stack.
// Past SLOW_AFTER_MS of loading the title is replaced (same slot, no second line).
const SLOW_AFTER_MS = 5000

interface DiscoveryPromoteOverlayProps {
  phase: 'loading' | 'error'
  errorInfo?: any // TODO(ts): promoteErrorText input (components/promoteError.ts)
  onRetry: () => void
  onBack: () => void
}

export default function DiscoveryPromoteOverlay({ phase, errorInfo, onRetry, onBack }: DiscoveryPromoteOverlayProps) {
  const { t } = useTranslation()
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    if (phase !== 'loading') return
    const timer = setTimeout(() => setSlow(true), SLOW_AFTER_MS)
    return () => {
      clearTimeout(timer)
      setSlow(false)
    }
  }, [phase])

  if (phase === 'error') {
    // Retrying alone cannot fix these two, so they keep their own message.
    const reason = errorInfo?.reason
    const specific = reason === 'verify_required' || reason === 'unauthorized'
    return (
      <div className={`${styles.overlay} ${styles.fail}`} role="alert">
        <div className={styles.icon}>
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <polyline points="23 4 23 10 17 10" />
            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
          </svg>
        </div>
        <div className={styles.msg}>
          {specific ? promoteErrorText(t, { reason }) : t('discovery.promoteFailedTitle')}
        </div>
        <div className={styles.actions}>
          <button type="button" className={`${styles.btn} ${styles.back}`} onClick={onBack}>
            {t('discovery.backToDiscovery')}
          </button>
          <button type="button" className={`${styles.btn} ${styles.retry}`} onClick={onRetry}>
            {t('discovery.retry')}
          </button>
        </div>
      </div>
    )
  }
  return (
    <div className={styles.overlay} role="status" aria-live="polite">
      <div className={styles.ring} style={{ animation: 'spin 0.8s linear infinite' }} />
      <div className={styles.msg}>{t(slow ? 'discovery.tasteAnalyzingSlow' : 'discovery.tasteAnalyzingWait')}</div>
    </div>
  )
}
