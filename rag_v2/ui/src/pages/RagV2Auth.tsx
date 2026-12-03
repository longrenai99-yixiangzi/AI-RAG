import { createContext, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import './RagV2.css'

export type RagUser = {
  id: string
  username: string
  display_name: string
  role: 'admin' | 'user'
  daily_limit: number
}

type AuthCtx = {
  user: RagUser | null
  logout: () => Promise<void>
  refreshAuth: () => Promise<void>
}

const RagV2AuthContext = createContext<AuthCtx>({
  user: null,
  logout: async () => {},
  refreshAuth: async () => {},
})

export function useRagAuth() {
  return useContext(RagV2AuthContext)
}

export async function v2Api<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch('/api/v2' + path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }))
    throw new Error(typeof err.detail === 'string' ? err.detail : res.statusText)
  }
  return res.json()
}

export function RagV2AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<RagUser | null>(null)
  const [checking, setChecking] = useState(true)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const refreshAuth = useCallback(async () => {
    try {
      const data = await v2Api<{ user: RagUser }>('/auth/me')
      setUser(data.user)
    } catch {
      setUser(null)
    } finally {
      setChecking(false)
    }
  }, [])

  useEffect(() => {
    void refreshAuth()
  }, [refreshAuth])

  const logout = useCallback(async () => {
    await v2Api('/auth/logout', { method: 'POST' }).catch(() => undefined)
    setUser(null)
  }, [])

  async function onLogin(e: FormEvent) {
    e.preventDefault()
    setError('')
    setBusy(true)
    try {
      const res = await v2Api<{ user: RagUser }>('/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      })
      setUser(res.user)
      setPassword('')
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败')
    } finally {
      setBusy(false)
    }
  }

  if (checking) {
    return <div className="ragv2-loading">正在验证内网登录状态…</div>
  }

  if (!user) {
    return (
      <div className="ragv2-login-wrap">
        <form className="ragv2-login-card" onSubmit={onLogin}>
          <span className="eyebrow">KNOWLEDGE OS · INTRANET</span>
          <h1>设计管理企业知识库</h1>
          <p>请使用内网分配的账号登录，浏览知识框架与使用 AI 问答。</p>
          <label>
            账号
            <input value={username} onChange={e => setUsername(e.target.value)} required autoComplete="username" />
          </label>
          <label>
            密码
            <input type="password" value={password} onChange={e => setPassword(e.target.value)} required autoComplete="current-password" />
          </label>
          {error && <p className="ragv2-err">{error}</p>}
          <button className="primary-button" type="submit" disabled={busy}>
            {busy ? '登录中…' : '登录知识库'}
          </button>
        </form>
      </div>
    )
  }

  return (
    <RagV2AuthContext.Provider value={{ user, logout, refreshAuth }}>
      {children}
    </RagV2AuthContext.Provider>
  )
}
