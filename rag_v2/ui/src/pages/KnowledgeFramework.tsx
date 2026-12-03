import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { KnowledgeMap } from '../components/knowledge/KnowledgeMap'
import { KnowledgeTree } from '../components/knowledge/KnowledgeTree'
import { domains, getAncestors, getChildren, getNode } from '../data/mock/knowledgeTree'
import type { KnowledgeNode } from '../types/knowledge'
import { isSharedNode, sharedKnowledge, recordMatchesNode } from '../data/sharedKnowledge'
import { LOCAL_PLATFORM } from '../localPlatform'
import { useSourceProcessing } from './SourceProcessing'

export function KnowledgeFramework() {
  const [params] = useSearchParams()
  const requestedNode = params.get('node')
  const initial = getNode(requestedNode || '') || domains[0]
  const [selected, setSelected] = useState<KnowledgeNode>(initial)
  useEffect(() => setSelected(getNode(requestedNode || '') || domains[0]), [requestedNode])
  const children = useMemo(() => getChildren(selected.id), [selected])
  const ancestors = getAncestors(selected.id)
  const {data:processing}=useSourceProcessing()
  const pathKey=(p:string)=>p.replaceAll('\\','/').toLowerCase()
  const isTechNode = selected.id === 'domain-technical' || selected.id.startsWith('tech-topic-')
  const isDrawingReviewNode = selected.id === 'design-code-09'
  const domain = isTechNode ? 'technical' : selected.id === 'domain-science' ? 'science' : 'design'
  const paths = new Set(sharedKnowledge.records.filter(r => r.domain === domain && r.layer !== '候选待审核' && recordMatchesNode(r, selected.id)).map(r => pathKey(r.absolute_path)))
  const matched = processing?.available && isSharedNode(selected.id) && !isTechNode ? processing.items.filter(r => paths.has(pathKey(r.source_path)) || Boolean(r.original_source_path && paths.has(pathKey(r.original_source_path)))) : null
  const structured = matched?.filter(r => r.processing.structured_units > 0).length
  const viewHref = isTechNode
    ? `/materials?q=${encodeURIComponent(selected.id.startsWith('tech-topic-') ? selected.id.slice('tech-topic-'.length) : '技术管理')}`
    : isDrawingReviewNode
      ? `/materials?q=${encodeURIComponent('图审')}`
      : `/knowledge/${selected.id}`

  return <>
    <section className="page-hero compact"><div><span className="eyebrow">KNOWLEDGE FRAMEWORK</span><h1>知识框架</h1><p>逐级查看企业知识体系、知识关系和节点属性。</p></div></section>
    <section className="framework-layout">
      <article className="panel tree-panel"><div className="panel-title"><h2>知识体系</h2><span>3大板块</span></div><KnowledgeTree selectedId={selected.id} onSelect={setSelected} /></article>
      <article className="panel map-panel"><div className="panel-title"><h2>知识地图</h2><span>按需展开</span></div><div className="breadcrumbs">{ancestors.map((node) => <button key={node.id} onClick={() => setSelected(node)}>{node.name}</button>)}</div><KnowledgeMap node={selected} children={children} onSelect={setSelected} /></article>
      <article className="panel detail-panel"><div className="panel-title"><h2>节点信息</h2><span>{selected.type}</span></div><span className="detail-domain">{ancestors[0]?.name}</span><h3>{selected.name}</h3><p>{selected.description}</p><div className="detail-metrics"><div><b>{selected.childrenCount}</b><span>配置子节点</span></div><div><b>{LOCAL_PLATFORM ? structured ?? (isTechNode ? "待核验" : "读取中") : "待统计"}</b><span>{LOCAL_PLATFORM ? "含已核结构单元来源" : "已生效知识"}</span></div><div><b>{isSharedNode(selected.id) ? selected.sourceCount : "待统计"}</b><span>资料记录（不含候选）</span></div></div>{LOCAL_PLATFORM && <p>{isTechNode || isDrawingReviewNode ? `当前节点已正式入库 ${selected.sourceCount} 份有效资料，支持在「当前资料」与「业务问答」中直接检索。` : matched ? `当前分类路径已匹配本期来源 ${matched.length} 项。分类关系仍待核对，不将未匹配资料标为待上传。` : "当前节点的处理记录正在关联；未将空白样例视为需要重新上传。"}</p>}<div className="tag-row">{selected.tags.map((tag) => <span key={tag}>{tag}</span>)}</div><div className="related-list"><b>关联专题</b>{selected.relatedTopics.map((topic) => <span key={topic}>#{topic.toUpperCase()}</span>)}</div><Link className="primary-link" to={isSharedNode(selected.id) ? viewHref : `/knowledge/${selected.id}`}>{isSharedNode(selected.id) ? "查看现有资料" : "进入历史知识空间"}</Link></article>
    </section>
  </>
}
