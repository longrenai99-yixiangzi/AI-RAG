import { useCallback, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useRagAuth, v2Api } from './RagV2Auth'
import './RagV2.css'

type Citation = {
  citation_id: number
  file_name: string
  display_name: string
  display_location: string
  excerpt: string
  context_text: string
}

type CardDraft = {
  title: string
  content: string
  card_kind: string
  project_name: string
  product_line: string
  action_13: string
  effective_date: string
  replaces_hint: string
  source_question?: string
  savedNote?: string
}

type Msg = {
  id: string
  role: 'user' | 'assistant'
  content: string
  citations?: Citation[]
  meta?: { timings_ms?: { ttft_ms?: number; total_ms?: number }; cost_cny?: number }
  draft?: CardDraft | null
  sourceQuestion?: string
}

type ConvSummary = { id: string; title: string; updated_at: string }

function escapeHtml(s: string) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function renderMarkdown(text: string) {
  let html = escapeHtml(text)
  html = html.replace(/((?:^\|.+\|\s*\n)+)/gm, block => {
    const lines = block.trim().split('\n')
    if (lines.length < 2) return block
    const rows = lines.filter((_, i) => i !== 1).map(l => l.split('|').slice(1, -1).map(c => c.trim()))
    if (!rows.length) return block
    const thead = '<thead><tr>' + rows[0].map(c => `<th>${c}</th>`).join('') + '</tr></thead>'
    const tbody = '<tbody>' + rows.slice(1).map(r => '<tr>' + r.map(c => `<td>${c}</td>`).join('') + '</tr>').join('') + '</tbody>'
    return `<table>${thead}${tbody}</table>`
  })
  html = html.replace(/^### (.+)$/gm, '<h4>$1</h4>').replace(/^## (.+)$/gm, '<h3>$1</h3>').replace(/^# (.+)$/gm, '<h2>$1</h2>')
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/\[(\d+)\]/g, '<span class="ragv2-cite-tag" data-cite="$1">[$1]</span>')
  html = html.replace(/\n/g, '<br/>')
  return html
}

export function RagV2Chat() {
  const { user } = useRagAuth()
  const [params] = useSearchParams()
  const [convs, setConvs] = useState<ConvSummary[]>([])
  const [convId, setConvId] = useState<string | null>(null)
  const [messages, setMessages] = useState<Msg[]>([])
  const [input, setInput] = useState(params.get('q') || '')
  const [busy, setBusy] = useState(false)
  const [metaOpts, setMetaOpts] = useState<{ product_lines: string[]; actions_13: string[] }>({
    product_lines: ['跨产品线公共'],
    actions_13: ['通用'],
  })
  const msgEndRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const q = params.get('q')
    if (q) setInput(q)
  }, [params])

  useEffect(() => {
    void v2Api<{ product_lines: string[]; actions_13: string[] }>('/cards/meta')
      .then(setMetaOpts)
      .catch(() => undefined)
  }, [])

  const loadConvs = useCallback(async () => {
    const res = await v2Api<{ items: ConvSummary[] }>('/conversations')
    setConvs(res.items)
  }, [])

  useEffect(() => {
    void loadConvs()
  }, [loadConvs])

  useEffect(() => {
    msgEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  async function openConv(id: string) {
    const conv = await v2Api<{ id: string; messages: Msg[] }>('/conversations/' + id)
    setConvId(conv.id)
    setMessages(conv.messages)
  }

  async function deleteConv(id: string) {
    await v2Api('/conversations/' + id, { method: 'DELETE' })
    if (convId === id) {
      setConvId(null)
      setMessages([])
    }
    await loadConvs()
  }

  async function triggerDraft(msgId: string, question: string, answer: string, mode: 'SUPPLEMENT' | 'CURATED_QA') {
    setMessages(prev =>
      prev.map(m =>
        m.id === msgId
          ? {
              ...m,
              draft: {
                title: '正在提炼知识卡草稿…',
                content: answer.slice(0, 600),
                card_kind: mode,
                project_name: '',
                product_line: '跨产品线公共',
                action_13: '通用',
                effective_date: new Date().toISOString().slice(0, 10),
                replaces_hint: '',
                source_question: question,
              },
            }
          : m
      )
    )
    try {
      const res = await v2Api<{ draft: CardDraft }>('/cards/extract', {
        method: 'POST',
        body: JSON.stringify({ question: question || '知识补充', answer, conversation_id: convId, mode }),
      })
      setMessages(prev => prev.map(m => (m.id === msgId ? { ...m, draft: { ...res.draft, source_question: question } } : m)))
    } catch {
      // keep editable fallback
    }
  }

  function updateDraftField(msgId: string, field: keyof CardDraft, value: string) {
    setMessages(prev =>
      prev.map(m => (m.id === msgId && m.draft ? { ...m, draft: { ...m.draft, [field]: value } } : m))
    )
  }

  async function submitDraft(msgId: string, draft: CardDraft) {
    const isAdmin = user?.role === 'admin'
    try {
      const res = await v2Api<{ activated: boolean }>('/cards', {
        method: 'POST',
        body: JSON.stringify({
          title: draft.title,
          content: draft.content,
          card_kind: draft.card_kind,
          project_name: draft.project_name,
          product_line: draft.product_line,
          action_13: draft.action_13,
          effective_date: draft.effective_date,
          replaces_hint: draft.replaces_hint,
          source_question: draft.source_question || '',
          source_conversation_id: convId,
          publish_now: isAdmin,
        }),
      })
      const note = res.activated
        ? '已立即向量化入库，全员下一轮提问即刻生效！'
        : '已提交至管理员后台待审核池，批准后生效。'
      setMessages(prev =>
        prev.map(m => (m.id === msgId && m.draft ? { ...m, draft: { ...m.draft, savedNote: note } } : m))
      )
    } catch (err) {
      const msg = err instanceof Error ? err.message : '保存失败'
      setMessages(prev =>
        prev.map(m => (m.id === msgId && m.draft ? { ...m, draft: { ...m.draft, savedNote: '失败：' + msg } } : m))
      )
    }
  }

  async function send() {
    const q = input.trim()
    if (!q || busy) return
    setBusy(true)
    setInput('')
    const userMsg: Msg = { id: 'u_' + Date.now(), role: 'user', content: q }
    const asstId = 'a_' + Date.now()
    const initAsst: Msg = { id: asstId, role: 'assistant', content: '正在检索相关资料…', citations: [], sourceQuestion: q }
    setMessages(prev => [...prev, userMsg, initAsst])

    let acc = ''
    let activeCid = convId
    let cites: Citation[] = []

    try {
      const res = await fetch('/api/v2/chat/stream', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, conversation_id: convId }),
      })
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }))
        throw new Error(err.detail || res.statusText)
      }
      const reader = res.body!.getReader()
      const dec = new TextDecoder()
      let buf = ''
      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        buf += dec.decode(value, { stream: true })
        const parts = buf.split('\n\n')
        buf = parts.pop() || ''
        for (const part of parts) {
          const evM = part.match(/^event:\s*(.+)$/m)
          const dataM = part.match(/^data:\s*(.+)$/m)
          if (!evM || !dataM) continue
          const ev = evM[1].trim()
          const payload = JSON.parse(dataM[1])
          if (ev === 'meta') {
            activeCid = payload.conversation_id
            setConvId(activeCid)
            cites = payload.citations || []
            setMessages(prev =>
              prev.map(m => (m.id === asstId ? { ...m, content: `已命中 ${cites.length} 条参考资料，正在生成回答…`, citations: cites } : m))
            )
          } else if (ev === 'delta') {
            acc += payload.text
            setMessages(prev => prev.map(m => (m.id === asstId ? { ...m, content: acc } : m)))
          } else if (ev === 'growth_draft') {
            setMessages(prev =>
              prev.map(m => (m.id === asstId ? { ...m, draft: { ...payload.draft, source_question: payload.source_question } } : m))
            )
          } else if (ev === 'done') {
            setMessages(prev => prev.map(m => (m.id === asstId ? { ...m, citations: cites, meta: payload.meta } : m)))
            await loadConvs()
          } else if (ev === 'error') {
            setMessages(prev => prev.map(m => (m.id === asstId ? { ...m, content: '生成失败：' + payload.detail } : m)))
          }
        }
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : '请求失败'
      setMessages(prev => prev.map(m => (m.id === asstId ? { ...m, content: '错误：' + msg } : m)))
    } finally {
      setBusy(false)
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    void send()
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      void send()
    }
  }

  return (
    <div className="ragv2-chat-shell">
      <section className="page-hero compact">
        <div>
          <span className="eyebrow">BUSINESS Q&amp;A · SELF-GROWING RAG V2</span>
          <h1>业务问答（Qwen3-8B + GPU 重排 + 对话自生长）</h1>
          <p>支持多轮追问、纠错/补充秒级生成知识卡入库、精选问答沉淀与原文角标溯源。</p>
        </div>
        <Link className="outline-button" to="/framework">返回知识框架</Link>
      </section>

      <div className="ragv2-chat-layout">
        <aside className="ragv2-conv-panel">
          <button
            className="primary-button"
            style={{ width: '100%', marginBottom: 10 }}
            onClick={() => {
              setConvId(null)
              setMessages([])
            }}
          >
            + 新建对话
          </button>
          <div className="ragv2-conv-list">
            {convs.map(c => (
              <div key={c.id} className={`ragv2-conv-row ${convId === c.id ? 'active' : ''}`}>
                <button className="ragv2-conv-title" onClick={() => void openConv(c.id)}>{c.title}</button>
                <button className="ragv2-conv-del" onClick={() => void deleteConv(c.id)} title="删除">✕</button>
              </div>
            ))}
          </div>
        </aside>

        <section className="ragv2-chat-main">
          <div
            className="ragv2-messages"
            onClick={e => {
              const target = e.target as HTMLElement
              if (target.classList.contains('ragv2-cite-tag')) {
                const cid = target.dataset.cite
                const card = target.closest('.ragv2-msg')?.querySelector(`details[data-cite-id="${cid}"]`) as HTMLDetailsElement | null
                if (card) {
                  card.open = true
                  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
                }
              }
            }}
          >
            {messages.length === 0 && (
              <div className="ragv2-empty">
                <p>你可以直接提问，或在对话中直接说「补充一下：…」「不对，最新已改为…」让知识库自生长：</p>
                <div className="ragv2-samples">
                  {[
                    '如何查询设计进度计划的管理要求？',
                    '示例项目的合同工期是多少？',
                    '如何核对设计方案的参考依据？',
                  ].map(sample => (
                    <button key={sample} type="button" onClick={() => setInput(sample)}>{sample}</button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m, idx) => {
              const prevQ = m.sourceQuestion || (idx > 0 && messages[idx - 1].role === 'user' ? messages[idx - 1].content : '')
              return (
                <div key={m.id} className={`ragv2-msg ${m.role}`}>
                  {m.role === 'user' ? (
                    <div>{m.content}</div>
                  ) : (
                    <>
                      <div className="ragv2-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(m.content) }} />
                      {!!m.citations?.length && (
                        <div className="ragv2-cites">
                          {m.citations.map(c => (
                            <details key={c.citation_id} data-cite-id={c.citation_id} className="ragv2-cite-card">
                              <summary>[{c.citation_id}] {c.display_name} · {c.display_location}</summary>
                              <pre>{c.context_text || c.excerpt}</pre>
                            </details>
                          ))}
                        </div>
                      )}
                      {m.meta?.timings_ms && (
                        <div className="ragv2-meta">
                          首字 {m.meta.timings_ms.ttft_ms ?? '-'}ms · 总耗时 {m.meta.timings_ms.total_ms ?? '-'}ms · 费用约 ¥{(m.meta.cost_cny || 0).toFixed(4)}
                        </div>
                      )}
                      {!busy && (
                        <div className="ragv2-msg-actions">
                          <button type="button" onClick={() => void triggerDraft(m.id, prevQ, m.content, 'SUPPLEMENT')}>
                            纠错 / 补充知识
                          </button>
                          <button type="button" onClick={() => void triggerDraft(m.id, prevQ, m.content, 'CURATED_QA')}>
                            沉淀为精选知识
                          </button>
                        </div>
                      )}
                      {m.draft && (
                        <div className="ragv2-draft-box">
                          <div className="ragv2-draft-head">
                            <b>已提炼知识卡草稿（可编辑后{user?.role === 'admin' ? '立即入库' : '提交审核'}）</b>
                            <button type="button" onClick={() => setMessages(prev => prev.map(x => (x.id === m.id ? { ...x, draft: null } : x)))}>
                              收起
                            </button>
                          </div>
                          <div className="ragv2-draft-grid">
                            <label>
                              标题
                              <input value={m.draft.title} onChange={e => updateDraftField(m.id, 'title', e.target.value)} />
                            </label>
                            <label>
                              关联项目
                              <input value={m.draft.project_name} onChange={e => updateDraftField(m.id, 'project_name', e.target.value)} placeholder="无则留空" />
                            </label>
                            <label>
                              产品线
                              <select value={m.draft.product_line} onChange={e => updateDraftField(m.id, 'product_line', e.target.value)}>
                                {metaOpts.product_lines.map(p => <option key={p} value={p}>{p}</option>)}
                              </select>
                            </label>
                            <label>
                              设计管理13动作
                              <select value={m.draft.action_13} onChange={e => updateDraftField(m.id, 'action_13', e.target.value)}>
                                {metaOpts.actions_13.map(a => <option key={a} value={a}>{a}</option>)}
                              </select>
                            </label>
                            <label>
                              生效日期
                              <input value={m.draft.effective_date} onChange={e => updateDraftField(m.id, 'effective_date', e.target.value)} />
                            </label>
                            <label>
                              替代旧口径说明
                              <input value={m.draft.replaces_hint} onChange={e => updateDraftField(m.id, 'replaces_hint', e.target.value)} placeholder="如：替代原《XX》中的旧数值" />
                            </label>
                          </div>
                          <label className="ragv2-draft-full">
                            知识正文
                            <textarea rows={3} value={m.draft.content} onChange={e => updateDraftField(m.id, 'content', e.target.value)} />
                          </label>
                          <div className="ragv2-draft-foot">
                            {m.draft.savedNote ? (
                              <span className="ragv2-ok">{m.draft.savedNote}</span>
                            ) : (
                              <button className="primary-button" type="button" onClick={() => void submitDraft(m.id, m.draft!)}>
                                {user?.role === 'admin' ? '确认立即入库（全员秒生效）' : '提交管理员审核'}
                              </button>
                            )}
                          </div>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )
            })}
            <div ref={msgEndRef} />
          </div>

          <form className="ragv2-composer" onSubmit={onSubmit}>
            <textarea
              rows={2}
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder="输入业务问题，或说“补充一下：…”让知识库自生长（Enter 发送）…"
            />
            <button className="primary-button" type="submit" disabled={busy || !input.trim()}>
              {busy ? '生成中…' : '发送'}
            </button>
          </form>
        </section>
      </div>
    </div>
  )
}
