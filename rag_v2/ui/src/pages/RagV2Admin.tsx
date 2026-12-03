import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { useRagAuth, v2Api } from './RagV2Auth'
import './RagV2.css'

type UsageSummary = {
  today_requests: number
  today_cost_cny: number
  daily_budget_cny: number
  month_requests: number
  month_cost_cny: number
  monthly_budget_cny: number
  recent: { id: string; username: string; question: string; total_ms: number; cost_cny: number; status: string; created_at: string }[]
}

type UserRow = { id: string; username: string; display_name: string; role: string; daily_limit: number; is_active: number }
type BlacklistRow = { id: string; pattern: string; note: string; created_by: string }

type CardRow = {
  id: string
  title: string
  content: string
  card_kind: string
  project_name: string
  product_line: string
  action_13: string
  effective_date: string
  replaces_hint: string
  status: 'PENDING' | 'ACTIVE' | 'REVOKED'
  created_by: string
  approved_by?: string | null
  updated_at: string
}

type GapRow = {
  id: string
  question: string
  ask_count: number
  last_answer_preview: string
  status: string
  updated_at: string
}

export function RagV2Admin() {
  const { user } = useRagAuth()
  const [tab, setTab] = useState<'growth' | 'gaps' | 'usage' | 'users' | 'blacklist' | 'upload'>('growth')
  const [usage, setUsage] = useState<UsageSummary | null>(null)
  const [users, setUsers] = useState<UserRow[]>([])
  const [blacklist, setBlacklist] = useState<BlacklistRow[]>([])
  const [cards, setCards] = useState<CardRow[]>([])
  const [cardStatus, setCardStatus] = useState<string>('')
  const [cardPL, setCardPL] = useState<string>('')
  const [gaps, setGaps] = useState<GapRow[]>([])
  const [resolvingGap, setResolvingGap] = useState<GapRow | null>(null)
  const [metaOpts, setMetaOpts] = useState<{ product_lines: string[]; actions_13: string[] }>({
    product_lines: ['跨产品线公共'],
    actions_13: ['通用'],
  })
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  useEffect(() => {
    void v2Api<{ product_lines: string[]; actions_13: string[] }>('/cards/meta')
      .then(setMetaOpts)
      .catch(() => undefined)
  }, [])

  const loadTab = useCallback(async (t: typeof tab) => {
    setErr('')
    try {
      if (t === 'growth') {
        const qs = new URLSearchParams()
        if (cardStatus) qs.set('status', cardStatus)
        if (cardPL) qs.set('product_line', cardPL)
        setCards((await v2Api<{ items: CardRow[] }>('/cards?' + qs.toString())).items)
      } else if (t === 'gaps') {
        setGaps((await v2Api<{ items: GapRow[] }>('/admin/gaps?status=OPEN')).items)
      } else if (t === 'usage') setUsage(await v2Api<UsageSummary>('/admin/usage'))
      else if (t === 'users') setUsers((await v2Api<{ items: UserRow[] }>('/admin/users')).items)
      else if (t === 'blacklist') setBlacklist((await v2Api<{ items: BlacklistRow[] }>('/admin/blacklist')).items)
    } catch (e) {
      setErr(e instanceof Error ? e.message : '加载失败')
    }
  }, [cardStatus, cardPL])

  useEffect(() => {
    if (user?.role === 'admin') void loadTab(tab)
  }, [tab, user, loadTab])

  if (user?.role !== 'admin') {
    return (
      <section className="panel">
        <h1>管理工作台</h1>
        <p>当前账号（{user?.display_name}）为普通内网用户，仅管理员可执行知识卡审批、缺口补齐、用户管理与资料上传操作。</p>
      </section>
    )
  }

  async function changeCardStatus(id: string, status: 'ACTIVE' | 'REVOKED') {
    setErr('')
    setMsg('')
    try {
      await v2Api('/admin/cards/' + id, { method: 'PATCH', body: JSON.stringify({ status }) })
      setMsg(status === 'ACTIVE' ? '知识卡已批准并向量化生效！' : '知识卡已下架回滚，立即退出检索。')
      await loadTab('growth')
    } catch (e) {
      setErr(e instanceof Error ? e.message : '操作失败')
    }
  }

  async function onResolveGap(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!resolvingGap) return
    const fd = new FormData(e.currentTarget)
    try {
      await v2Api(`/admin/gaps/${resolvingGap.id}/resolve`, {
        method: 'POST',
        body: JSON.stringify({
          title: fd.get('title'),
          content: fd.get('content'),
          project_name: fd.get('project_name'),
          product_line: fd.get('product_line'),
          action_13: fd.get('action_13'),
          effective_date: new Date().toISOString().slice(0, 10),
        }),
      })
      setResolvingGap(null)
      setMsg('已补齐缺口并向量化入库生效！')
      await loadTab('gaps')
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : '补齐失败')
    }
  }

  async function onAddUser(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    try {
      await v2Api('/admin/users', {
        method: 'POST',
        body: JSON.stringify({
          username: fd.get('username'),
          display_name: fd.get('display_name'),
          password: fd.get('password'),
          role: fd.get('role'),
          daily_limit: Number(fd.get('daily_limit')),
        }),
      })
      e.currentTarget.reset()
      await loadTab('users')
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : '新增失败')
    }
  }

  async function onAddBlacklist(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fd = new FormData(e.currentTarget)
    try {
      await v2Api('/admin/blacklist', {
        method: 'POST',
        body: JSON.stringify({ pattern: fd.get('pattern'), note: fd.get('note') }),
      })
      e.currentTarget.reset()
      await loadTab('blacklist')
    } catch (e2) {
      setErr(e2 instanceof Error ? e2.message : '添加失败')
    }
  }

  async function onUpload(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const fileInput = e.currentTarget.elements.namedItem('file') as HTMLInputElement
    const file = fileInput.files?.[0]
    if (!file) return
    setMsg('正在解析并向量化入库，请稍候…')
    setErr('')
    try {
      const buf = await file.arrayBuffer()
      const bytes = new Uint8Array(buf)
      let bin = ''
      for (let i = 0; i < bytes.length; i += 8192) {
        bin += String.fromCharCode(...bytes.subarray(i, i + 8192))
      }
      const res = await v2Api<{ file_name: string; status: string; chunks_added: number }>('/admin/upload', {
        method: 'POST',
        body: JSON.stringify({ file_name: file.name, content_base64: btoa(bin) }),
      })
      setMsg(`完成：${res.file_name}（状态 ${res.status}，新增 ${res.chunks_added} 个片段）`)
    } catch (e2) {
      setMsg('')
      setErr(e2 instanceof Error ? e2.message : '上传失败')
    }
  }

  return (
    <section className="panel">
      <span className="eyebrow">ADMIN CONSOLE · KNOWLEDGE GROWTH</span>
      <h1>管理员控制台</h1>
      <div className="ragv2-tabs">
        {([
          ['growth', '知识成长与审批'],
          ['gaps', '知识缺口看板'],
          ['usage', '费用与审计'],
          ['users', '用户与额度'],
          ['blacklist', '敏感黑名单'],
          ['upload', '上传资料'],
        ] as const).map(([k, label]) => (
          <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>
      {err && <p className="ragv2-err">{err}</p>}
      {msg && <p className="ragv2-ok">{msg}</p>}

      {tab === 'growth' && (
        <div>
          <div className="ragv2-inline-form" style={{ alignItems: 'center' }}>
            <select value={cardStatus} onChange={e => setCardStatus(e.target.value)}>
              <option value="">全部状态</option>
              <option value="PENDING">待审核 (PENDING)</option>
              <option value="ACTIVE">已生效 (ACTIVE)</option>
              <option value="REVOKED">已下架 (REVOKED)</option>
            </select>
            <select value={cardPL} onChange={e => setCardPL(e.target.value)}>
              <option value="">全部产品线</option>
              {metaOpts.product_lines.map(p => <option key={p} value={p}>{p}</option>)}
            </select>
            <a className="outline-button" href="/api/v2/admin/cards/export.zip" target="_blank" rel="noreferrer">
              导出 Obsidian Markdown (.zip)
            </a>
          </div>
          {cards.length === 0 ? <p>暂无知识卡记录。</p> : (
            <table className="ragv2-table">
              <thead><tr><th>标题与正文</th><th>分类标签</th><th>状态</th><th>提交/审核人</th><th>操作</th></tr></thead>
              <tbody>
                {cards.map(c => (
                  <tr key={c.id}>
                    <td>
                      <b>{c.title}</b> <small>({c.effective_date})</small>
                      <div style={{ color: '#475569', marginTop: 4 }}>{c.content.slice(0, 160)}{c.content.length > 160 ? '…' : ''}</div>
                    </td>
                    <td>{c.product_line}<br /><small>{c.action_13}</small>{c.project_name && <><br /><small>项目：{c.project_name}</small></>}</td>
                    <td>{c.status}</td>
                    <td>{c.created_by}{c.approved_by ? ` / ${c.approved_by}` : ''}</td>
                    <td>
                      {c.status !== 'ACTIVE' && <button onClick={() => void changeCardStatus(c.id, 'ACTIVE')}>批准生效</button>}{' '}
                      {c.status === 'ACTIVE' && <button onClick={() => void changeCardStatus(c.id, 'REVOKED')}>下架回滚</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {tab === 'gaps' && (
        <div>
          <p>自动收集全员提问中「未命中资料」或「未覆盖」的高频缺口，可直接一键补充知识卡：</p>
          {resolvingGap && (
            <form className="ragv2-draft-box" onSubmit={onResolveGap} style={{ marginBottom: 14 }}>
              <b>补齐缺口：{resolvingGap.question}</b>
              <div className="ragv2-draft-grid" style={{ marginTop: 8 }}>
                <label>标题<input name="title" defaultValue={resolvingGap.question.slice(0, 30)} required /></label>
                <label>关联项目<input name="project_name" placeholder="可选" /></label>
                <label>产品线<select name="product_line">{metaOpts.product_lines.map(p => <option key={p} value={p}>{p}</option>)}</select></label>
                <label>设计管理13动作<select name="action_13">{metaOpts.actions_13.map(a => <option key={a} value={a}>{a}</option>)}</select></label>
              </div>
              <label className="ragv2-draft-full">标准答案 / 知识正文<textarea name="content" rows={3} required /></label>
              <div className="ragv2-draft-foot">
                <button className="primary-button" type="submit">保存并立即入库生效</button>{' '}
                <button type="button" onClick={() => setResolvingGap(null)}>取消</button>
              </div>
            </form>
          )}
          {gaps.length === 0 ? <p>当前暂无未解决的知识缺口。</p> : (
            <table className="ragv2-table">
              <thead><tr><th>提问内容</th><th>提问次数</th><th>最近回复摘要</th><th>操作</th></tr></thead>
              <tbody>
                {gaps.map(g => (
                  <tr key={g.id}>
                    <td>{g.question}</td>
                    <td>{g.ask_count}</td>
                    <td>{g.last_answer_preview}</td>
                    <td>
                      <button onClick={() => setResolvingGap(g)}>补充答案</button>{' '}
                      <button onClick={() => void v2Api('/admin/gaps/' + g.id, { method: 'PATCH', body: JSON.stringify({ status: 'IGNORED' }) }).then(() => loadTab('gaps'))}>忽略</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {tab === 'usage' && usage && (
        <div>
          <p>今日调用：<b>{usage.today_requests}</b> 次（¥{usage.today_cost_cny} / 上限 ¥{usage.daily_budget_cny}） · 本月调用：<b>{usage.month_requests}</b> 次（¥{usage.month_cost_cny} / 上限 ¥{usage.monthly_budget_cny}）</p>
          <table className="ragv2-table">
            <thead><tr><th>时间</th><th>用户</th><th>问题</th><th>耗时</th><th>费用</th><th>状态</th></tr></thead>
            <tbody>
              {usage.recent.map(r => (
                <tr key={r.id}><td>{r.created_at}</td><td>{r.username}</td><td>{r.question}</td><td>{r.total_ms}ms</td><td>¥{Number(r.cost_cny).toFixed(4)}</td><td>{r.status}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'users' && (
        <div>
          <form className="ragv2-inline-form" onSubmit={onAddUser}>
            <input name="username" placeholder="账号" required />
            <input name="display_name" placeholder="姓名" required />
            <input name="password" type="password" placeholder="密码(>=6位)" required minLength={6} />
            <select name="role"><option value="user">普通用户</option><option value="admin">管理员</option></select>
            <input name="daily_limit" type="number" defaultValue={100} />
            <button className="primary-button" type="submit">新增账号</button>
          </form>
          <table className="ragv2-table">
            <thead><tr><th>账号</th><th>姓名</th><th>角色</th><th>日限额</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>
              {users.map(u => (
                <tr key={u.id}>
                  <td>{u.username}</td><td>{u.display_name}</td><td>{u.role}</td><td>{u.daily_limit}</td><td>{u.is_active ? '启用' : '停用'}</td>
                  <td><button onClick={() => void v2Api('/admin/users/' + u.id, { method: 'PATCH', body: JSON.stringify({ is_active: !u.is_active }) }).then(() => loadTab('users'))}>{u.is_active ? '停用' : '启用'}</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'blacklist' && (
        <div>
          <form className="ragv2-inline-form" onSubmit={onAddBlacklist}>
            <input name="pattern" placeholder="文件名或关键词匹配（如 *涉密*）" required style={{ flex: 1 }} />
            <input name="note" placeholder="备注" />
            <button className="primary-button" type="submit">添加过滤规则</button>
          </form>
          <table className="ragv2-table">
            <thead><tr><th>规则</th><th>备注</th><th>添加人</th><th>操作</th></tr></thead>
            <tbody>
              {blacklist.map(b => (
                <tr key={b.id}>
                  <td>{b.pattern}</td><td>{b.note}</td><td>{b.created_by}</td>
                  <td><button onClick={() => void v2Api('/admin/blacklist/' + b.id, { method: 'DELETE' }).then(() => loadTab('blacklist'))}>删除</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'upload' && (
        <form onSubmit={onUpload}>
          <p>支持上传 <code>.md / .txt / .docx / .xlsx / .pptx / .pdf</code>，自动解析切片、调用 Qwen3-8B 向量化并增量入库：</p>
          <input type="file" name="file" required />{' '}
          <button className="primary-button" type="submit">上传并入库</button>
        </form>
      )}
    </section>
  )
}
