import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ApiError, errorMessage, UNAUTHORIZED_EVENT } from '../../api/client'
import { auth, type User } from '../../api/platform'
import { Wordmark } from '../../ui/controls'
import { SessionContext } from './session'

type State = { kind: 'checking' } | { kind: 'signed-out'; reason?: string } | { kind: 'signed-in'; user: User }

/** Shows the sign-in page until a session exists; the session is an HttpOnly cookie. */
export function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ kind: 'checking' })

  const refresh = useCallback(async () => {
    try {
      setState({ kind: 'signed-in', user: await auth.me() })
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) setState({ kind: 'signed-out' })
      else setState({ kind: 'signed-out', reason: errorMessage(err) })
    }
  }, [])

  useEffect(() => {
    let live = true
    auth
      .me()
      .then((user) => live && setState({ kind: 'signed-in', user }))
      .catch((err: unknown) => {
        if (!live) return
        if (err instanceof ApiError && err.status === 401) setState({ kind: 'signed-out' })
        else setState({ kind: 'signed-out', reason: errorMessage(err) })
      })
    const expired = () => setState({ kind: 'signed-out', reason: 'Your session has ended. Please sign in again.' })
    window.addEventListener(UNAUTHORIZED_EVENT, expired)
    return () => {
      live = false
      window.removeEventListener(UNAUTHORIZED_EVENT, expired)
    }
  }, [])

  const signOut = useCallback(async () => {
    try {
      await auth.logout()
    } finally {
      setState({ kind: 'signed-out' })
    }
  }, [])

  if (state.kind === 'checking')
    return (
      <div className="pf-auth" aria-busy="true">
        <p className="faint">Checking your session…</p>
      </div>
    )
  if (state.kind === 'signed-out')
    return <SignIn reason={state.reason} onSignedIn={(user) => setState({ kind: 'signed-in', user })} />
  return (
    <SessionContext.Provider value={{ user: state.user, signOut, refresh }}>{children}</SessionContext.Provider>
  )
}

function SignIn({ reason, onSignedIn }: { reason?: string; onSignedIn: (user: User) => void }) {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const session =
        mode === 'login' ? await auth.login(email, password) : await auth.register(email, password, name)
      onSignedIn(session.user)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="pf-auth">
      <form className="pf-card glass-strong pf-form" onSubmit={submit} aria-label={mode === 'login' ? 'Sign in' : 'Create account'}>
        <Wordmark />
        <h1 className="page-title">{mode === 'login' ? 'Sign in' : 'Create your account'}</h1>
        {reason && <p className="notice small">{reason}</p>}
        {mode === 'register' && (
          <label>
            Name
            <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} autoComplete="name" />
          </label>
        )}
        <label>
          Email
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="email" />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={mode === 'register' ? 10 : 1}
            autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          />
        </label>
        {mode === 'register' && <span className="faint small">At least 10 characters.</span>}
        {error && (
          <p role="alert" className="alert">
            {error}
          </p>
        )}
        <button type="submit" className="btn btn-dark" disabled={busy}>
          {busy ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create account'}
        </button>
        <button
          type="button"
          className="btn btn-text"
          onClick={() => {
            setMode(mode === 'login' ? 'register' : 'login')
            setError(null)
          }}
        >
          {mode === 'login' ? 'New here? Create an account' : 'Already have an account? Sign in'}
        </button>
      </form>
    </div>
  )
}
