/**
 * pages/LoginPage.jsx
 * Single-screen social login: Google (auth-code popup) or Kakao (redirect).
 * Accounts made earlier with ID + password sign in through a quiet fallback
 * form, then are asked to link Google (VerifyGateModal, reason 'old-id').
 * First-time users are sent to /onboarding by App.handleLogin
 * (user.onboarding_required) to pick their ID, affiliation and objective.
 *
 * Visual language: business-card ("paper card") — see components/cardLanguage.js.
 */

import { useState } from 'react'
import type { CSSProperties, FormEvent } from 'react'
import { useLocation } from 'react-router-dom'
import styles from './LoginPage.module.css'
import * as api from '../api/client.ts'
import GoogleLoginButton from '../components/GoogleLoginButton.tsx'
import KakaoLoginButton from '../components/KakaoLoginButton.tsx'
import PageTopControls from '../components/PageTopControls.tsx'
import PasswordInput from '../components/PasswordInput.tsx'
import { hasGoogleLogin, idLoginErrorKey, shouldPromptGoogleLink } from '../utils/loginFlow.ts'
import { useTranslation } from '../i18n/index.ts'
import { paperFaceStyle, inkGhostStyle, inkPrimaryStyle, paperInputStyle, baseLabelStyle } from '../components/cardLanguage.ts'

export default function LoginPage({ onLogin }) {
  const { t } = useTranslation()
  const location = useLocation()

  const [loading, setLoading] = useState(null)
  const [error, setError]     = useState<{ key?: string; params?: Record<string, unknown>; text?: string } | null>(location.state?.error === 'kakao' ? { key: 'login.kakaoFailed' } : null)

  const [showIdForm, setShowIdForm] = useState(false)
  const [handle, setHandle]     = useState('')
  const [password, setPassword] = useState('')

  const googleConfigured = hasGoogleLogin(import.meta.env.VITE_GOOGLE_CLIENT_ID)
  const isBusy           = loading !== null
  const errorText        = error && (error.key ? t(error.key, error.params) : error.text)

  async function handleGoogleSuccess(codeResponse) {
    setLoading('google')
    setError(null)
    try {
      const user = await api.socialLogin('google', { code: codeResponse.code })
      onLogin(user)
    } catch (err) {
      const detail = err?.data?.detail || err?.message || 'Unknown error'
      setError({ key: 'login.error.googleFailed', params: { detail } })
    } finally {
      setLoading(null)
    }
  }

  function handleGoogleError(errorResponse) {
    const detail = errorResponse?.error_description || errorResponse?.error || 'cancelled or failed'
    setError({ key: 'login.error.googleError', params: { detail } })
    setLoading(null)
  }

  function handleGoogleNonOAuthError(err) {
    if (err?.type === 'popup_closed') {
      setError(null)
    } else if (err?.type === 'popup_failed_to_open') {
      setError({ key: 'login.error.popupBlocked' })
    } else {
      setError({ key: 'login.error.loginStart' })
    }
    setLoading(null)
  }

  // Inside the ID form while it is open: below the card it would be off a small screen.
  const errorLine = (
    <p role="alert" style={showIdForm ? { ...errorStyle, minHeight: 0 } : errorStyle}>
      {errorText || ''}
    </p>
  )

  async function handleIdSubmit(e: FormEvent) {
    e.preventDefault()
    setLoading('id')
    setError(null)
    try {
      const user = await api.login(handle.trim(), password)
      onLogin(user)
      // onLogin has set the user and navigated by now (both before its first
      // await), so the globally mounted gate modal can show.
      if (googleConfigured && shouldPromptGoogleLink(user)) {
        window.dispatchEvent(new CustomEvent('archithon:verify-required', { detail: { reason: 'old-id' } }))
      }
    } catch (err) {
      setError({ key: idLoginErrorKey(err) })
    } finally {
      setLoading(null)
    }
  }

  async function handleDevClick() {
    setError(null)
    setLoading('dev')
    try {
      const secret = import.meta.env.VITE_DEV_LOGIN_SECRET
      if (!secret) throw new Error('VITE_DEV_LOGIN_SECRET not set in frontend/.env')
      const user = await api.devLogin(secret)
      onLogin(user)
    } catch (err) {
      setError({ key: 'login.error.devFailed', params: { detail: err.message } })
    } finally {
      setLoading(null)
    }
  }

  return (
    <div className={styles.page} style={pageStyle}>
      <PageTopControls />
      <main style={mainStyle}>
        <section className={styles.cardIn} style={cardStyle} aria-label={t('login.google')}>
          <h1 style={titleStyle}>Arch<span style={{ color: 'var(--accent-1)' }}>ibe</span></h1>
          <p style={taglineStyle}>{t('login.tagline')}</p>

          <div style={buttonColStyle}>
            {googleConfigured && (
              <GoogleLoginButton
                onSuccess={handleGoogleSuccess}
                onError={handleGoogleError}
                onNonOAuthError={handleGoogleNonOAuthError}
                disabled={isBusy}
                loading={loading === 'google'}
                label={t('login.google')}
                className={styles.btn}
                style={{ width: '100%', minHeight: 48, borderRadius: 12 }}
              />
            )}
            <KakaoLoginButton disabled={isBusy} />
          </div>

          <button
            type="button"
            className={styles.btn}
            onClick={() => setShowIdForm(v => !v)}
            disabled={isBusy}
            aria-expanded={showIdForm}
            style={idToggleStyle(isBusy)}
          >
            {t('login.idToggle')}
          </button>

          {showIdForm && (
            <form onSubmit={handleIdSubmit} style={buttonColStyle}>
              <label style={fieldStyle}>
                <span style={baseLabelStyle}>{t('login.idLabel')}</span>
                <input
                  type="text"
                  value={handle}
                  onChange={e => setHandle(e.target.value)}
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  disabled={isBusy}
                  className={`${styles.input} ${styles.idInput}`}
                  style={inputStyle}
                />
              </label>
              <label style={fieldStyle}>
                <span style={baseLabelStyle}>{t('login.passwordLabel')}</span>
                <PasswordInput
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                  autoComplete="current-password"
                  required
                  disabled={isBusy}
                  className={`${styles.input} ${styles.idInput}`}
                  style={inputStyle}
                />
              </label>
              {errorLine}
              <button type="submit" className={styles.btn} disabled={isBusy} style={inkPrimaryStyle(isBusy)}>
                {t('login.idSubmit')}
              </button>
            </form>
          )}

          {import.meta.env.DEV && (
            <button
              type="button"
              className={styles.btn}
              onClick={handleDevClick}
              disabled={isBusy}
              style={inkGhostStyle(isBusy)}
            >
              {t('login.dev.button')}
            </button>
          )}
        </section>

        {!showIdForm && errorLine}
      </main>
    </div>
  )
}

const pageStyle: CSSProperties = {
  // body is overflow:hidden, so the page scrolls itself once the ID form is open.
  height: 'var(--page-height)',
  overflowY: 'auto',
  display: 'grid',
  placeItems: 'center',
  padding: '64px 16px 16px',
  boxSizing: 'border-box',
}

const mainStyle: CSSProperties = {
  width: '100%',
  maxWidth: 380,
  display: 'flex',
  flexDirection: 'column',
  alignItems: 'center',
  gap: 16,
}

const cardStyle: CSSProperties = {
  ...paperFaceStyle({ radius: 20 }),
  width: '100%',
  boxSizing: 'border-box',
  padding: '40px 32px',
  gap: 20,
}

const titleStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text)',
  fontSize: 28,
  fontWeight: 700,
  letterSpacing: '-0.01em',
  textAlign: 'center',
}

const taglineStyle: CSSProperties = {
  margin: 0,
  color: 'var(--color-text-2)',
  fontSize: 15,
  fontWeight: 500,
  lineHeight: 1.55,
  textAlign: 'center',
}

const buttonColStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 10,
}

const idToggleStyle = (disabled: boolean): CSSProperties => ({
  ...inkGhostStyle(disabled),
  minHeight: 44,
  fontSize: 'var(--fs-body)',
})

const fieldStyle: CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  gap: 6,
}

const inputStyle: CSSProperties = {
  ...paperInputStyle,
  border: undefined, // .idInput owns it, so the focus border-color can apply
  borderRadius: 'var(--radius-md)',
  fontSize: 'var(--fs-emphasis)', // 16px: iOS zooms into smaller fields
}

const errorStyle: CSSProperties = {
  minHeight: 35,
  color: 'var(--color-destructive, #D73A49)',
  fontSize: 12,
  fontWeight: 500,
  fontFamily: 'var(--font-family)',
  margin: 0,
  textAlign: 'center',
  lineHeight: 1.45,
}
