import { FormEvent, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { LOCAL_PLATFORM } from '../../localPlatform'
import { useRagAuth } from '../../pages/RagV2Auth'

export function TopBar() {
  const [keyword, setKeyword] = useState('')
  const navigate = useNavigate()
  const { user, logout } = useRagAuth()
  const submit = (event: FormEvent) => {
    event.preventDefault()
    const value = keyword.trim()
    navigate(LOCAL_PLATFORM ? (value ? `/materials?q=${encodeURIComponent(value)}` : '/materials') : (value ? `/search?q=${encodeURIComponent(value)}` : '/search'))
  }

  return (
    <header className="topbar">
      <div className="topbar-title">知识框架工作台 · RAG v2</div>
      <form className="global-search" onSubmit={submit}>
        <input value={keyword} onChange={(event) => setKeyword(event.target.value)} placeholder={LOCAL_PLATFORM ? '查找当前资料名称' : '搜索知识节点、专题或来源'} />
        <button type="submit">搜索</button>
      </form>
      <div className="profile">
        <span className="avatar">{(user?.display_name || '用').slice(0, 1)}</span>
        <span>{user?.display_name || '内网用户'}</span>
        {user && <button type="button" className="outline-button" style={{ padding: '4px 10px', fontSize: 12 }} onClick={() => void logout()}>退出</button>}
      </div>
    </header>
  )
}
