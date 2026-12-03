import snapshot from './knowledge-contract.generated.json'
import type { KnowledgeNode } from '../types/knowledge'
import { documentFacets, documentFacet, facetForNode, facetNodeId } from './documentFacets'

export type MaterialRecord = { id:string; path:string; absolute_path:string; title:string; extension:string; primary:string|null; related:string[]; subtopics:string[]; domain:string; product_line_candidates:string[]; classification_review:string; layer:string; answer_eligible:boolean; eligibility_reason:string }
const records: MaterialRecord[] = snapshot.records
export const sharedKnowledge = { ...snapshot, records }
export const isSharedNode = (id: string) => id === 'domain-design' || id === 'domain-technical' || id === 'domain-science' || id.startsWith('design-code-') || id.startsWith('tech-topic-')
export const codeForNode = (id: string) => id.startsWith('design-code-') ? id.slice('design-code-'.length).split('~')[0] : ''
export function recordMatchesNode(r:MaterialRecord,id:string) {
  const code=codeForNode(id),facet=facetForNode(id)
  return (!code||r.primary===code||r.primary?.startsWith(code+'.')||r.subtopics.includes(code))&&(!facet||documentFacet(r)===facet)
}
type Subtopic={id:string;name:string;clause:string;page:number}
export const sharedSubtopics=snapshot.subtopics as Record<string,Subtopic[]>

const date = snapshot.architecture.defined_on
const makeNode = (id: string, name: string, parentId?: string, code = ''): KnowledgeNode => {
  const rows = records.filter(r => r.domain === 'design' && r.layer !== '候选待审核' && recordMatchesNode(r,id))
  return { id, name, parentId, type: parentId ? (code.includes('.') ? 'knowledge' : 'category') : 'domain', description: facetForNode(id) ? '按资料名称和身份形成的浏览分组，原主分类与原件路径不变；不是制度适用性认定。' : '现有资料浏览；分类线索待抽检，资料数量不代表已审核知识或问答覆盖率。', childrenCount: 0, knowledgeCount: 0, sourceCount: rows.length, coverage: 0, tags: ['设计管理'], relatedTopics: [], updatedAt: date }
}
type TechnicalTopic = { name: string; sourceCount: number }
const technicalTopics = ((snapshot as typeof snapshot & { technical_topics?: TechnicalTopic[] }).technical_topics || [])
  .filter(t => typeof t.name === 'string' && t.name.length > 0 && Number.isInteger(t.sourceCount) && t.sourceCount >= 0)

export const sharedNodes: KnowledgeNode[] = [
  makeNode('domain-design', '设计管理'),
  ...snapshot.taxonomy.flatMap(section => [makeNode('design-code-' + section.id, section.id + ' ' + section.name, 'domain-design', section.id), ...section.children.flatMap(([code, name]) => [makeNode('design-code-' + code, code + ' ' + name, 'design-code-' + section.id, code),
    ...(sharedSubtopics[code] || []).map(t => makeNode('design-code-' + t.id, t.id + ' ' + t.name, 'design-code-' + code, t.id)),
    ...(code === '01.01' ? documentFacets.filter(([kind]) => records.some(r => r.layer !== '候选待审核' && r.primary === code && documentFacet(r) === kind)).map(([kind, label]) => makeNode(facetNodeId(code, kind), label, 'design-code-' + code, code)) : []),
  ])]),
  { ...makeNode('design-code-09', '09 图纸审查风险库', 'domain-design', '09'), sourceCount: records.filter(r => r.primary === '09' || r.primary?.startsWith('09.')).length, description: '图纸审查相关资料的浏览入口，实际范围以当前数据为准。' },
  { ...makeNode('domain-technical', '技术管理'), sourceCount: technicalTopics.length ? technicalTopics.reduce((sum, t) => sum + t.sourceCount, 0) : records.filter(r => r.domain === 'technical').length, description: '技术管理资料及分类由本机配置提供。' },
  ...technicalTopics.map(t => ({ ...makeNode('tech-topic-' + t.name, t.name, 'domain-technical', t.name), type: 'category' as const, sourceCount: t.sourceCount, description: '技术管理分类；资料数量不代表已审核知识。' })),
  { ...makeNode('domain-science', '科技管理（后续补充）'), sourceCount: records.filter(r => r.domain === 'science').length, description: '预留管理域；待科技管理资料整理后接入。' },
]
for (const node of sharedNodes) node.childrenCount = sharedNodes.filter(child => child.parentId === node.id).length
