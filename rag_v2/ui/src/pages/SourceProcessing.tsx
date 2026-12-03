import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { LOCAL_PLATFORM } from '../localPlatform'
import { platformApi as api } from './platformApi'
import './LocalPlatformPages.css'

export type Processing = { version: string; body_status: string; indexed: boolean; screened: boolean; screening_status: string; structured_units: number; excluded_units: number; processing_tags: string[]; screening_counts: Record<string,number>; confirmed_answers: number; whole_source_business_approved: boolean; notice: string }
export type ProcessingSource = { source_id: string; file_name: string; display_name?:string; source_path: string; original_source_path?:string; current_hash: string; chunk_count: number; body_status: string; version_note: string; linked_source_id?:string; processing:Processing }
type Progress = { available:boolean; as_of?:string; items:ProcessingSource[]; total:number; summary:Record<string,number>; notice:string }

export function useSourceProcessing() {
  const [data,setData] = useState<Progress|null>(null)
  const [error,setError] = useState('')
  useEffect(() => {
    if (!LOCAL_PLATFORM) return
    let active=true
    api<Progress>('library-progress?limit=1000').then(v=>{if(active)setData(v)}).catch(e=>{if(active)setError(e instanceof Error?e.message:'处理记录暂时无法读取')})
    return ()=>{active=false}
  },[])
  return {data,error}
}

export function ProcessingBadges({value}:{value?:Processing}) {
  if(!value)return <small>处理记录未关联，不能据此判断需要重新上传。</small>
  return <span className="processing-badges"><span>{value.body_status}</span><span>{value.screening_status}</span>{value.structured_units>0&&<span>已核结构入索引 {value.structured_units} 单元</span>}{value.confirmed_answers>0&&<span>本轮已确认问答 {value.confirmed_answers} 题</span>}</span>
}

export function ProcessingDetails({value}:{value?:Processing}) {
  if(!value)return <p>此来源暂未关联本轮处理记录。请核对来源版本，不表示需要重新上传原件。</p>
  const labels:Record<string,string>={sections:'章节',paragraphs:'段落',tables:'表格',pages:'页',slides:'幻灯片',native_nodes:'原生组件',chunks:'筛查片段',structure_candidates:'结构候选',quarantined:'隔离候选',text_chars:'文字字符',regions:'表区'}
  return <section className="processing-detail"><h3>实际处理情况</h3><ProcessingBadges value={value}/><p>{value.screening_status} · 处理版本 {value.version.slice(0,12)}</p>{Object.keys(value.screening_counts).length>0&&<p>首轮筛查记录：{Object.entries(value.screening_counts).map(([k,v])=>`${labels[k]||k} ${v}`).join('；')}。以上是筛查记录，结构候选不等于已进入检索。</p>}{value.processing_tags.length>0&&<p>本期索引中的处理类型：{value.processing_tags.join('、')}。</p>}{value.excluded_units>0&&<p>已隔离旧片段 {value.excluded_units} 条，未计入已核结构单元。</p>}<p>整份资料业务验收：{value.whole_source_business_approved?'已有同版确认记录':'未通过整份资料验收；单题确认范围另计'}。</p><small>{value.notice}</small></section>
}

export function ProcessingOverview() {
  const {data,error}=useSourceProcessing()
  if(!LOCAL_PLATFORM)return null
  if(error)return <p className="panel" role="alert">处理记录暂时无法读取：{error}。未将来源误记为待上传。</p>
  if(!data)return <p className="panel" role="status">正在读取已处理资料的实际状态……</p>
  if(!data.available)return <p className="panel">{data.notice}</p>
  const s=data.summary
  return <section className="panel processing-overview"><h2>已有资料处理情况</h2><p>处理记录截至 {data.as_of}，与当前加载的来源版本逐项对应。</p><div className="processing-metrics"><span><b>{s.registered_screening_sources}</b>项已登记首轮筛查</span><span><b>{s.body_sources}</b>份正文在本期检索</span><span><b>{s.structured_sources}</b>份含已核结构单元</span><span><b>{s.structured_units}</b>个已核结构单元</span><span><b>{s.confirmed_answers}</b>题本轮业务确认</span></div><p>另有 {s.reference_cards} 张链接/导航登记卡；同版筛查回执匹配 {s.matched_screening_sources} 项。结构修复、候选筛查与业务确认分别统计。</p><div className="processing-links"><Link to="/materials?progress=structured">查看已核结构资料</Link><Link to="/materials?progress=screened">查看同版筛查记录</Link><Link to="/materials?progress=confirmed">查看本轮问答已确认资料</Link><Link to="/materials?progress=reference">查看仅链接/导航资料</Link></div><small>{data.notice} 整份资料业务验收 {s.whole_source_business_approved} 份，不据此承诺任意问题均可回答。</small></section>
}
