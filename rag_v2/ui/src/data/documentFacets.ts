// Browsing facets classify titles and file identities; they do not approve business applicability.
import type { MaterialRecord } from './sharedKnowledge'

export const documentFacets = [
  ['rules','制度、办法与实施细则'], ['manuals','手册、指南与指导意见'],
  ['checklists','标准、审查与评价清单'], ['notices','通知与发布文件'],
  ['plans','工作计划与建设方案'], ['research','研究论文'],
  ['forms','表单与申请单'], ['navigation','导航与链接页'], ['other','其他待核对资料'],
] as const

export function documentFacet(record:MaterialRecord):string {
  if(['navigation_only','navigation','generated_or_navigation_note'].includes(record.eligibility_reason)||record.path.startsWith('wiki/'))return 'navigation'
  const title=record.title
  if(/研究|论文|探讨|作用分析/.test(title)||record.extension==='.caj')return 'research'
  if(/通知|印发|发布/.test(title))return 'notices'
  if(/工作计划|建设方案/.test(title))return 'plans'
  if(/审查要点|检查表|评价表|清单|使用说明/.test(title))return 'checklists'
  if(/手册|指南|指导意见/.test(title))return 'manuals'
  if(/审批表|申请单|登记表|支持申请/.test(title))return 'forms'
  if(/制度|细则|管理办法|管理规定|管理规则|体系优化方案/.test(title))return 'rules'
  return 'other'
}

export const facetNodeId=(code:string,facet:string)=>'design-code-'+code+'~'+facet
export const facetForNode=(id:string)=>id.includes('~')?id.split('~')[1]:''
