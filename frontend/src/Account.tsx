import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, LogIn, LogOut, UserRound } from 'lucide-react'
import { ApiError, beginGoogleLogin, getProfile, logout, type Profile } from './api'

const loginFailed = 'Не удалось войти через Google. Попробуйте ещё раз.'
const loginUnavailable = 'Вход через Google пока недоступен.'
const authMessages = new Map([
  ['denied', 'Вы отменили вход через Google.'],
  ['failed', loginFailed],
  ['unavailable', loginUnavailable],
])

export function Account({ onSessionChange }: { onSessionChange?: () => void } = {}) {
  const [user, setUser] = useState<Profile | null>(null)
  const previousProfile = useRef<Profile | null | undefined>(undefined)
  const applyProfile = useCallback((current: Profile | null) => {
    const previous = previousProfile.current
    previousProfile.current = current
    if (previous !== undefined && (previous?.name !== current?.name || previous?.picture !== current?.picture)) {
      onSessionChange?.()
    }
    setUser(current)
  }, [onSessionChange])
  const [avatarFailed, setAvatarFailed] = useState(false)
  const [signingIn, setSigningIn] = useState(false)
  const [signingOut, setSigningOut] = useState(false)
  const [message, setMessage] = useState(() => {
    const status = new URLSearchParams(location.search).get('auth')
    return authMessages.get(status ?? '') ?? ''
  })
  const signOutRequest = useRef<AbortController | null>(null)
  const signInRequest = useRef<AbortController | null>(null)
  const restoreLoginFocus = useRef(false)
  const loginButton = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    const url = new URL(location.href)
    if (authMessages.has(url.searchParams.get('auth') ?? '')) {
      url.searchParams.delete('auth')
      history.replaceState(history.state, '', url)
    }
    const restore = (event: PageTransitionEvent) => {
      if (event.persisted) {
        signInRequest.current?.abort()
        signInRequest.current = null
        setSigningIn(false)
      }
    }
    window.addEventListener('pageshow', restore)
    return () => {
      window.removeEventListener('pageshow', restore)
      signInRequest.current?.abort()
      signOutRequest.current?.abort()
    }
  }, [])

  useEffect(() => {
    if (signingOut) return
    let controller: AbortController | undefined
    function refresh() {
      controller?.abort()
      controller = new AbortController()
      const { signal } = controller
      getProfile(signal).then(({ user: current }) => {
        if (!signal.aborted) applyProfile(current)
      }).catch(() => {
        // The catalog remains usable while the profile endpoint is unavailable.
      })
    }
    refresh()
    const timer = window.setInterval(refresh, 60_000)
    window.addEventListener('focus', refresh)
    return () => {
      controller?.abort()
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
    }
  }, [signingOut, applyProfile])

  useEffect(() => setAvatarFailed(false), [user?.picture])

  async function signIn() {
    if (signInRequest.current || signOutRequest.current) return
    const controller = new AbortController()
    signInRequest.current = controller
    setSigningIn(true)
    setMessage('')
    try {
      const locationUrl = await beginGoogleLogin(controller.signal)
      if (!controller.signal.aborted) window.location.assign(locationUrl)
    } catch (error) {
      if (controller.signal.aborted) return
      signInRequest.current = null
      setSigningIn(false)
      setMessage(error instanceof ApiError && error.details.status === 503 ? loginUnavailable : loginFailed)
    }
  }

  async function signOut() {
    if (signOutRequest.current || signInRequest.current) return
    const controller = new AbortController()
    signOutRequest.current = controller
    setSigningOut(true)
    setMessage('')
    try {
      await logout(controller.signal)
      if (!controller.signal.aborted) {
        restoreLoginFocus.current = true
        applyProfile(null)
      }
    } catch {
      if (!controller.signal.aborted) setMessage('Не удалось выйти. Попробуйте ещё раз.')
    } finally {
      signOutRequest.current = null
      if (!controller.signal.aborted) setSigningOut(false)
    }
  }

  useEffect(() => {
    if (!user && !signingOut && restoreLoginFocus.current) {
      loginButton.current?.focus()
      restoreLoginFocus.current = false
    }
  }, [user, signingOut])

  return <div className="account">
    {user ? <details className="account-details" onKeyDown={event => {
      if (event.key === 'Escape') {
        event.currentTarget.open = false
        event.currentTarget.querySelector('summary')?.focus()
      }
    }}>
      <summary className="account-summary" aria-label={`Профиль: ${user.name}`}>
        <span className="account-avatar">
          {user.picture && !avatarFailed
            ? <img src={user.picture} alt="" referrerPolicy="no-referrer" onError={() => setAvatarFailed(true)} />
            : <UserRound aria-hidden="true" />}
        </span>
        <span className="account-name">{user.name}</span>
        <ChevronDown className="account-chevron" aria-hidden="true" />
      </summary>
      <div className="account-menu">
        <strong>{user.name}</strong>
        <button type="button" className="nav-button" onClick={signOut} disabled={signingOut}>
          <LogOut aria-hidden="true" /> Выйти
        </button>
        {message && <div className="account-feedback" role="status">{message}</div>}
      </div>
    </details> : <button ref={loginButton} type="button" className="outline-button"
      disabled={signingIn} onClick={signIn}>
      <LogIn aria-hidden="true" /> Войти
    </button>}
    {!user && message && <div className="account-message" role="status">{message}</div>}
  </div>
}
