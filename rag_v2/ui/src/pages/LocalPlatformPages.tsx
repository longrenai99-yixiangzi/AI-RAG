import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { ExistingAsk, ExistingLibrary } from './PlatformContent'
import { PlatformSearch } from './PlatformTools'
import type { Snapshot, Knowledge } from './PlatformWorkbench'
import { platformApi as api } from './platformApi'
import './PlatformWorkbench.css'
import './LocalPlatformPages.css'
import { ProcessingOverview } from './SourceProcessing'

function useSnapshot() {
  const [data, setData] = useState<Snapshot | null>(null)
  const [error, setError] = useState('')
  const refresh = useCallback(async () => {
    try { setData(await api<Snapshot>('state')); setError('') }
    catch (e) { setError(e instanceof Error ? e.message : '本机平台暂时无法连接'); throw e }
  }, [])
  useEffect(() => { refresh().catch(() => undefined) }, [refresh])
  return { data, error, refresh }
}

export function LocalScopeNotice() {
  return <p className="panel local-scope-note">内网统一知识库（Knowledge OS 知识体系框架 + RAG v2 流式问答）。已接入「设计管理（含 09 图纸审查风险库）」与「技术管理（33 个业务模块 2,818 份资料）」，全库已接入 Qwen3-8B 向量与 GPU 重排检索。<Link to="/materials">查看当前检索资料</Link> · <Link to="/ai">进入 AI 问答</Link></p>
}

export function LocalDashboard() {
  const { data, error, refresh } = useSnapshot()
  return <>
    <section className="page-hero"><div><span className="eyebrow">KNOWLEDGE OS · RAG V2</span><h1>企业工程管理知识库</h1><p>覆盖设计管理、技术管理（科技管理待补充），在同一入口查看当前资料、流式提问与精确统计。</p></div><Link className="outline-button" to="/framework">查看知识框架</Link></section>
    {error && <p role="alert" className="runtime-error">{error} <button onClick={() => refresh().catch(() => undefined)}>重新连接</button></p>}
    <section className="runtime-metrics">
      <article><b>{data?.runtime?.sources ?? '读取中'}</b><span>已入库资料</span></article>
      <article><b>{data?.runtime?.records ?? '读取中'}</b><span>索引知识片段</span></article>
      <article><b>Qwen3-8B</b><span>GPU 向量检索</span></article>
      <article><b>DeepSeek</b><span>流式多轮问答</span></article>
    </section>
    <LocalScopeNotice />
    <section className="domain-grid">
      <Link className="space-card" to="/framework"><span className="space-type">业务导航</span><h3>知识框架</h3><p>沿用共用分类定义，设计管理按既定四类13动作浏览。</p></Link>
      <Link className="space-card" to="/materials"><span className="space-type">资料查阅</span><h3>当前资料</h3><p>查看当前检索来源及证据片段，支持直接发起提问。</p></Link>
      <Link className="space-card" to="/ai"><span className="space-type">问答与引用</span><h3>业务问答</h3><p>多轮连续追问、跨项目经验总结与原文角标溯源。</p></Link>
    </section>
    {data && <p className="state-version">当前引擎：{data.runtime?.content_revision || 'RAG-V2'}</p>}
  </>
}

export function LocalAsk() {
  const { data, error, refresh } = useSnapshot()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  if (error) return <section className="panel"><h1>业务问答</h1><p role="alert">{error}</p><button onClick={() => refresh().catch(() => undefined)}>重新连接</button></section>
  if (!data) return <section className="panel" role="status">正在读取本机资料范围与问答策略……</section>
  return <><section className="page-hero compact"><div><span className="eyebrow">BUSINESS Q&amp;A</span><h1>业务问答</h1><p>与当前资料、管理记录共用同一本机服务。当前修订：{data.runtime?.content_revision || '待核对'}。</p></div><Link className="outline-button" to="/framework">返回知识框架</Link></section>
    <div className="platform-workbench local-platform"><ExistingAsk data={data} actor="本机负责人" seed={params.get('q') || ''} refresh={refresh} openCandidate={() => navigate('/manage?tab=candidates')} /></div></>
}

export function LocalLibrary() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  return <><section className="page-hero compact"><div><span className="eyebrow">SOURCE LIBRARY</span><h1>当前检索资料</h1><p>本页读取当前问答服务的资料清单；正文处理及核验程度见来源说明。原件路径保持稳定。</p></div><Link className="outline-button" to="/catalog">业务分类目录</Link></section>
    <div className="platform-workbench local-platform"><ExistingLibrary seed={params.get('q') || ''} progressSeed={params.get('progress') || ''} ask={q => navigate('/ai?q=' + encodeURIComponent(q))} /></div></>
}

export function LocalKnowledgeSearch() {
  const { data, error } = useSnapshot()
  const navigate = useNavigate()
  if (error) return <p role="alert" className="runtime-error">{error}</p>
  if (!data) return <p role="status">正在读取已发布知识……</p>
  return <div className="platform-workbench local-platform"><PlatformSearch data={data} search={query => api<{ items: Knowledge[]; notice: string }>('search?' + query)} openKnowledge={() => navigate('/manage?tab=knowledge')} /></div>
}

export function LocalUnavailable() {
  return <section className="panel"><h1>此历史入口尚未接通当前版本</h1><p>可通过知识框架、当前资料和业务问答使用本机有限资料版。</p><Link to="/framework">返回知识框架</Link> · <Link to="/manage">管理工作台</Link></section>
}
