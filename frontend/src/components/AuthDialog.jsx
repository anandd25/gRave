import { useEffect, useRef, useState } from 'react'
import { login, signup } from '../lib/api'

const USERNAME_RE = /^[a-z0-9_.-]{3,24}$/

export default function AuthDialog({ open, reason, onClose, onSignedIn }) {
  const [mode, setMode] = useState('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [show, setShow] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const dialogRef = useRef(null)
  const userRef = useRef(null)

  useEffect(() => {
    const d = dialogRef.current
    if (!d) return
    if (open && !d.open) {
      d.showModal() // native modal: traps focus, Esc closes, background inert
      setError('')
      setPassword('')
      setConfirm('')
      setTimeout(() => userRef.current?.focus(), 0)
    } else if (!open && d.open) {
      d.close()
    }
  }, [open])

  const name = username.trim().toLowerCase()
  const signingUp = mode === 'signup'

  function validate() {
    if (!USERNAME_RE.test(name)) return 'Usernames are 3-24 characters: letters, numbers, dots, dashes or underscores.'
    if (password.length < 8) return 'Passwords are at least 8 characters.'
    if (signingUp && password !== confirm) return 'The passwords do not match.'
    return ''
  }

  async function submit(e) {
    e.preventDefault()
    const problem = validate()
    if (problem) return setError(problem)
    setBusy(true)
    setError('')
    try {
      const user = signingUp ? await signup(name, password) : await login(name, password)
      setPassword('')
      setConfirm('')
      onSignedIn(user)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  const input = 'w-full rounded border border-spirit/40 bg-crypt px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ecto'

  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="auth-title"
      className="m-auto w-[22rem] max-w-[92vw] rounded-lg border border-spirit/50 bg-tomb p-0 text-bone shadow-2xl backdrop:bg-crypt/80"
    >
      <form onSubmit={submit} className="space-y-3 p-5" noValidate>
        <div className="flex items-center justify-between">
          <h2 id="auth-title" className="font-display text-2xl text-ecto glow-ecto">
            {signingUp ? 'Join the crypt' : 'Welcome back'}
          </h2>
          <button type="button" onClick={onClose} aria-label="Close"
            className="rounded border border-spirit/40 px-2 text-bone/70 hover:border-spirit focus-visible:outline-2 focus-visible:outline-ecto">✕</button>
        </div>
        {reason && <p className="text-xs text-bone/60">{reason}</p>}

        <div className="flex gap-1 rounded border border-spirit/30 p-0.5" role="group" aria-label="Log in or sign up">
          {[['login', 'Log in'], ['signup', 'Sign up']].map(([m, label]) => (
            <button key={m} type="button" aria-pressed={mode === m} onClick={() => { setMode(m); setError('') }}
              className={`flex-1 rounded px-2 py-1 text-xs font-bold focus-visible:outline-2 focus-visible:outline-ecto ${
                mode === m ? 'bg-spirit/25 text-spirit' : 'text-bone/60'}`}>
              {label}
            </button>
          ))}
        </div>

        <div>
          <label htmlFor="auth-user" className="mb-1 block text-xs text-bone/70">Username</label>
          <input id="auth-user" ref={userRef} value={username} onChange={(e) => setUsername(e.target.value)}
            autoComplete="username" autoCapitalize="none" spellCheck={false} maxLength={24} className={input} />
          {signingUp && <p className="mt-1 text-[10px] text-bone/40">3-24 characters: a-z, 0-9, . _ -</p>}
        </div>
        <div>
          <label htmlFor="auth-pass" className="mb-1 block text-xs text-bone/70">Password</label>
          <input id="auth-pass" type={show ? 'text' : 'password'} value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete={signingUp ? 'new-password' : 'current-password'} maxLength={128} className={input} />
        </div>
        {signingUp && (
          <div>
            <label htmlFor="auth-confirm" className="mb-1 block text-xs text-bone/70">Confirm password</label>
            <input id="auth-confirm" type={show ? 'text' : 'password'} value={confirm} onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password" maxLength={128} className={input} />
          </div>
        )}
        <label className="flex items-center gap-2 text-xs text-bone/60">
          <input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} className="accent-spirit" />
          Show password
        </label>

        {error && <p className="rounded border border-blood/40 bg-blood/10 p-2 text-xs text-blood" role="alert">{error}</p>}

        <button type="submit" disabled={busy}
          className="w-full rounded border border-ecto px-3 py-2 text-sm font-bold text-ecto hover:bg-ecto/10 disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-ecto">
          {busy ? 'Opening the gates…' : signingUp ? 'Create account' : 'Log in'}
        </button>
        <p className="text-center text-[11px] text-bone/40">
          {signingUp ? 'Already have an account? ' : 'New here? '}
          <button type="button" onClick={() => { setMode(signingUp ? 'login' : 'signup'); setError('') }}
            className="text-spirit underline hover:text-ecto">
            {signingUp ? 'Log in' : 'Create one'}
          </button>
        </p>
      </form>
    </dialog>
  )
}
