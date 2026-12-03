"""Require the requested project's actual planning document, not a report mentioning it."""
import re,unicodedata

def normalized(value):return re.sub(r'\s+','',unicodedata.normalize('NFKC',value))

def planning_request(question):
    from .query_planner_v1 import plan_query
    plan=plan_query(question)
    projects=plan.scope_constraints.get('project',[])
    if plan.source_purpose!='DESIGN_PLANNING' or len(projects)!=1:return None
    return {'project':projects[0],'document_kind':plan.source_purpose,'document_label':'设计策划书'}

def planning_source_matches(request,filename):
    name=normalized(filename)
    return request['project'] in name and bool(re.search(r'设计(?:管理)?策划',name)) and not re.search(r'通报|检查|汇总|评价|调研|总结|复盘',name)

def planning_document_route(question,documents):
    request=planning_request(question)
    if not request:return None
    from .named_source_scope import named_titles,resolve_named_scope
    titles=named_titles(question) or []
    if titles:return None  # Explicit filenames remain explicit; the final purpose gate still checks them.
    names=sorted({d.get('file_name','') for d in documents.values() if planning_source_matches(request,d.get('file_name',''))})
    if len(names)!=1:
        message=(f'本次试用索引尚未取得“{request["project"]}”设计策划书的可用同版正文，无法核实所问事项；未用检查通报、其他项目或一般风险知识代替。原资料可能已在目录中，需核对并接入相应正文。' if not names else
                 f'“{request["project"]}”匹配到多份设计策划文件，请限定文件及版本；本次未擅自选一份代答。')
        return {'status':'SOURCE_SCOPE_MISSING' if not names else 'AMBIGUOUS_PROJECT_SELECTOR','question':question,'allowed_paths':[],
                'requested_project_document':request,'scope_mismatch_message':message}
    scope=resolve_named_scope('《'+names[0]+'》',documents)
    if scope['status']!='NAMED_SOURCE_VERSION_MATCHED':return {**scope,'question':question}
    return {'status':'PROJECT_DOCUMENT_PURPOSE_VERSION_MATCHED','question':'《'+names[0]+'》中，'+question,
            'original_question':question,'requested_project_document':request,'source_scope':scope,
            'basis':'EXACT_PROJECT_FILENAME_DOCUMENT_KIND_AND_CURRENT_VERSION'}
