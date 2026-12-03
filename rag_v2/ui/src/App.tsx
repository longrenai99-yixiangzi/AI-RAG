import { Component, type ErrorInfo, type ReactNode } from 'react'
import { Link, Navigate, Route, Routes } from 'react-router-dom'
import { AppLayout } from './components/layout/AppLayout'
import { Dashboard } from './pages/Dashboard'
import { KnowledgeFramework } from './pages/KnowledgeFramework'
import { KnowledgeNode } from './pages/KnowledgeNode'
import { KnowledgeSources } from './pages/KnowledgeSources'
import { KnowledgeSpace } from './pages/KnowledgeSpace'
import { AIChat } from './pages/AIChat'
import { BatchWorkbench } from './pages/BatchWorkbench'
import { TopicKnowledge } from './pages/TopicKnowledge'
import { SearchResults } from './pages/SearchResults'
import { Diagnostics } from './pages/Diagnostics'
import { GoldReview } from './pages/GoldReview'
import { ExistingMaterials } from './pages/ExistingMaterials'
import { PlatformWorkbench } from './pages/PlatformWorkbench'

import { LOCAL_PLATFORM } from './localPlatform'
import { LocalDashboard, LocalLibrary, LocalKnowledgeSearch, LocalScopeNotice, LocalUnavailable } from './pages/LocalPlatformPages'
import { RagV2AuthProvider } from './pages/RagV2Auth'
import { RagV2Chat } from './pages/RagV2Chat'
import { RagV2Admin } from './pages/RagV2Admin'

export default function App() {
  if (LOCAL_PLATFORM) return <AppErrorBoundary><RagV2AuthProvider><Routes>
    <Route element={<AppLayout />}>
      <Route path="/" element={<LocalDashboard />} />
      <Route path="/knowledge-os" element={<LocalDashboard />} />
      <Route path="/framework" element={<><LocalScopeNotice /><KnowledgeFramework /></>} />
      <Route path="/catalog" element={<ExistingMaterials />} />
      <Route path="/knowledge/:id" element={<KnowledgeSpace />} />
      <Route path="/node/:id" element={<KnowledgeNode />} />
      <Route path="/materials" element={<LocalLibrary />} />
      <Route path="/sources" element={<LocalLibrary />} />
      <Route path="/ai" element={<RagV2Chat />} />
      <Route path="/manage" element={<RagV2Admin />} />
      <Route path="/search" element={<LocalKnowledgeSearch />} />
      <Route path="/projects" element={<Navigate to="/manage" replace />} />
      <Route path="/favorites" element={<Navigate to="/framework" replace />} />
      <Route path="/recent" element={<Navigate to="/ai" replace />} />
      <Route path="*" element={<LocalUnavailable />} />
    </Route>
  </Routes></RagV2AuthProvider></AppErrorBoundary>
  return <AppErrorBoundary><Routes>
    <Route path="/manage" element={<PlatformWorkbench />} />
    <Route element={<AppLayout />}>
      <Route path="/" element={<Dashboard />} />
      <Route path="/knowledge-os" element={<Dashboard />} />
      <Route path="/framework" element={<KnowledgeFramework />} />
      <Route path="/materials" element={<ExistingMaterials />} />
      <Route path="/knowledge/:id" element={<KnowledgeSpace />} />
      <Route path="/node/:id" element={<KnowledgeNode />} />
      <Route path="/topics" element={<TopicKnowledgeList />} />
      <Route path="/topics/:id" element={<TopicKnowledge />} />
      <Route path="/projects" element={<Navigate to="/manage?tab=projects" replace />} />
      <Route path="/ai" element={<AIChat />} />
      <Route path="/batch" element={<BatchWorkbench />} />
      <Route path="/sources" element={<KnowledgeSources />} />
      <Route path="/search" element={<SearchResults />} />
      <Route path="/knowledge-os/diagnostics" element={<Diagnostics />} />
      <Route path="/knowledge-os/gold-review" element={<GoldReview />} />
      <Route path="/favorites" element={<Navigate to="/manage?tab=favorites" replace />} />
      <Route path="/recent" element={<Navigate to="/manage?tab=recent" replace />} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Route>
  </Routes></AppErrorBoundary>
}

class AppErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Knowledge OS UI render failure', error, info)
  }

  render() {
    if (!this.state.error) return this.props.children
    return <main className="panel runtime-error-page"><h1>页面渲染失败</h1><p>后端问题记录仍然保留。请点击下方按钮清理本机当前会话后重试。</p><pre>{this.state.error.message}</pre><button className="primary-button" onClick={() => { localStorage.removeItem('v2_trial_ai_chat_messages'); localStorage.removeItem('v2_trial_ai_chat_draft'); location.reload() }}>清理当前会话并重试</button></main>
  }
}

function TopicKnowledgeList() {
  return <section className="topic-index"><span className="eyebrow">CROSS-DOMAIN TOPICS</span><h1>专题知识</h1><p>V0.1 已预置 EPC、价值创造和 AI 三个横向专题入口。</p><div className="topic-index-links"><Link to="/topics/epc">EPC</Link><Link to="/topics/value">价值创造</Link><Link to="/topics/ai">AI</Link></div></section>
}
