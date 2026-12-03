import { useEffect, useState } from 'react'
import { domains, getChildren, getAncestors } from '../../data/mock/knowledgeTree'
import type { KnowledgeNode } from '../../types/knowledge'

type Props = { selectedId: string; onSelect: (node: KnowledgeNode) => void }

export function KnowledgeTree({ selectedId, onSelect }: Props) {
  const [expandedCategoryId, setExpandedCategoryId] = useState<string>()
  const [expandedLeafId,setExpandedLeafId]=useState<string>()
  useEffect(() => {
    const chain=getAncestors(selectedId)
    const category=chain.find(n=>domains.some(d=>d.id===n.parentId))
    if(category){setExpandedCategoryId(category.id);const leaf=chain.find(n=>n.parentId===category.id);if(leaf)setExpandedLeafId(leaf.id)}
  }, [selectedId])
  return <div className="knowledge-tree">
    {domains.map((domain) => <div className="tree-domain" key={domain.id}>
      <button className={selectedId === domain.id ? 'selected' : ''} onClick={() => onSelect(domain)}><b>{domain.name}</b><span>{domain.childrenCount}</span></button>
      {getChildren(domain.id).map((category) => <div key={category.id} className="tree-category">
        <button className={`tree-child ${selectedId === category.id ? 'selected' : ''}`} onClick={() => { onSelect(category); setExpandedCategoryId(expandedCategoryId === category.id ? undefined : category.id) }}><span>{category.name}</span><small>{category.sourceCount} 条资料</small></button>
        {expandedCategoryId === category.id && getChildren(category.id).map((leaf) => <div key={leaf.id}><button className={`tree-leaf ${selectedId === leaf.id ? 'selected' : ''}`} onClick={() => {onSelect(leaf);setExpandedLeafId(expandedLeafId===leaf.id?undefined:leaf.id)}}><span>{leaf.name}</span><small>{leaf.sourceCount} 条资料</small></button>{expandedLeafId===leaf.id&&getChildren(leaf.id).map(child=><button className={`tree-leaf ${selectedId===child.id?'selected':''}`} style={{paddingLeft:32}} key={child.id} onClick={()=>onSelect(child)}><span>{child.name}</span><small>{child.sourceCount} 条资料</small></button>)}</div>)}
      </div>)}
    </div>)}
  </div>
}
