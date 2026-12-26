/**
 * components/VerifyGateModal.jsx
 * Shown when a guest user tries to create a 4th board (board_limit_reached).
 * Terminal-aesthetic copy matches the LoginPage wizard.
 * On Google verify success → links email (POST /auth/link-email/) → flips
 * is_guest=False → re-fetches /auth/me/ → calls onPromoted(freshUser, false)
 * → closes modal.
 *
 * Mounted globally in App.jsx. Listens for 'archithon:verify-required' event.
 * Also opened after an ID + password login with no linked provider (reason
 * 'old-id', dispatched by LoginPage).
 *
 * Verify flow: uses useGoogleEmailVerify (same as AccountScreen "구글로 이메일 인증").
 * To change the verify logic, edit src/hooks/useGoogleEmailVerify.js — NOT this file.
 *
 * UI-CONSISTENCY-B Phase 2b: rebuilt on the shared `Modal` component (chosen
 * as the simplest existing modal to prove it out). Visual changes vs. the
 * previous hand-rolled dialog: backdrop `--color-scrim-soft` (0.55) ->
 * `--color-scrim-modal` (0.4, DESIGN.md §1.4/§8.10 standard); width 440 ->
 * 480; radius 16 -> `--radius-md` (12); title 17px -> `--fs-heading` (20px);
 * gained a top-right (X) close button; now renders as a mobile bottom sheet
 * (<=768px) instead of always being a centered box. `zIndex={10100}`
 * preserved so it still stacks above other modals.
 */

import { hasGoogleLogin } from '../utils/loginFlow.ts'
import { useGoogleEmailVerify } from '../hooks/useGoogleEmailVerify.ts'
import { useTranslation } from '../i18n/index.ts'
import GoogleVerifyButton from './GoogleVerifyButton.tsx'
import Modal from './Modal.tsx'

// Copy per gate reason; anything not listed is the board-limit gate.
const DEFAULT_COPY = { title: 'auth.gateTitle', body: 'auth.gateBody', button: 'auth.gateVerifyBtn' }
const REASON_COPY: Record<string, typeof DEFAULT_COPY> = {
  messaging: { title: 'auth.gateMessagingTitle', body: 'auth.gateMessagingBody', button: 'auth.gateVerifyBtn' },
  'old-id': { title: 'auth.gateOldIdTitle', body: 'auth.gateOldIdBody', button: 'auth.gateOldIdBtn' },
}

interface VerifyGateModalProps {
  onClose: () => void
  onPromoted: (freshUser: any, merged: boolean) => void // TODO(ts): user shape lives in App state
  reason?: string | null
}

export default function VerifyGateModal({ onClose, onPromoted, reason = null }: VerifyGateModalProps) {
  const googleConfigured = hasGoogleLogin(import.meta.env.VITE_GOOGLE_CLIENT_ID)
  const { t } = useTranslation()
  // The board-limit copy would be wrong for the other reasons.
  const copy = REASON_COPY[reason ?? ''] ?? DEFAULT_COPY

  // useGoogleLogin is NOT called here — it lives inside GoogleVerifyButton,
  // which is only rendered when googleConfigured === true (inside GoogleOAuthProvider).

  // Shared verify hook — identical flow to AccountScreen "구글로 이메일 인증".
  // onVerified: guest is now verified (is_guest=false). Pass freshUser to
  // onPromoted so App.jsx can re-sync state, then close the modal.
  const {
    loading,
    error,
    onSuccess: handleVerifySuccess,
    onError: handleVerifyError,
    onNonOAuthError: handleVerifyNonOAuthError,
  } = useGoogleEmailVerify({
    onVerified: (freshUser) => {
      // link-email does NOT merge accounts (no token swap, no merged flag).
      // Treat as in-place promote: merged=false, pass the fresh user object.
      onPromoted(freshUser, false)
      onClose()
    },
  })

  return (
    <Modal
      open
      onClose={onClose}
      title={t(copy.title)}
      zIndex={10100}
      closeLabel={t('auth.gateCancelAria')}
    >
      <p style={{
        fontSize: 14,
        color: 'var(--color-text-dim)',
        margin: '0 0 20px',
        lineHeight: 1.55,
      }}>
        {t(copy.body)}
      </p>

      {error && (
        <p style={{
          color: 'var(--color-destructive, #D73A49)',
          fontSize: 13,
          margin: '0 0 14px',
          lineHeight: 1.4,
        }}>
          {t(error.key, error.params)}
          {reason === 'old-id' && error.key === 'auth.verifyAlreadyLinked' && ` ${t('auth.oldIdStillWorks')}`}
        </p>
      )}

      <div style={{ display: 'grid', gap: 10 }}>
        {/* GoogleVerifyButton conditionally rendered so hook stays inside GoogleOAuthProvider */}
        {googleConfigured ? (
          <GoogleVerifyButton
            onSuccess={handleVerifySuccess}
            onError={handleVerifyError}
            onNonOAuthError={handleVerifyNonOAuthError}
            disabled={loading}
            loading={loading}
            label={t(copy.button)}
          />
        ) : (
          <p style={{
            fontSize: 13,
            color: 'var(--color-text-dim)',
            margin: 0,
            textAlign: 'center',
          }}>
            {t('auth.gateGoogleUnavailable')}
          </p>
        )}

        <button
          type="button"
          onClick={onClose}
          disabled={loading}
          aria-label={t('auth.gateCancelAria')}
          style={{
            minHeight: 46,
            borderRadius: 'var(--radius-md)',
            border: '1px solid var(--color-border)',
            background: 'transparent',
            color: 'var(--color-text)',
            fontSize: 14,
            fontWeight: 600,
            fontFamily: 'inherit',
            cursor: loading ? 'default' : 'pointer',
            opacity: loading ? 0.5 : 1,
          }}
        >
          {t('auth.gateLater')}
        </button>
      </div>

      {/* Legal footer */}
      <p style={{
        fontSize: 'var(--fs-caption)',
        color: 'var(--color-text-dim)',
        margin: '16px 0 0',
        lineHeight: 1.45,
        textAlign: 'center',
      }}>
        {t('auth.gateFooter')}
      </p>
    </Modal>
  )
}
