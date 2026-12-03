"""Local platform workbench. Run with one worker, loopback only. No vault imports."""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import os
import base64
import re
import zipfile
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict, field_validator
import httpx

from .platform_store import PlatformConflict, PlatformStore

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = ROOT / "evaluation" / "platform_workbench_20261021"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    actor: str = Field(default="本机负责人", min_length=1, max_length=80)
    revision: int = Field(default=0, ge=0)


class SourceInput(Input):
    name: str = Field(min_length=1, max_length=300)
    reference: str = Field(default="", max_length=2000)
    version_label: str = Field(min_length=1, max_length=120)
    product_line: str = Field(default="通用", min_length=1, max_length=80)


class CandidateInput(Input):
    action_id: str = Field(default="", max_length=30)
    project_id: str = Field(default="", max_length=100)
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=20000)
    source_id: str = Field(min_length=1, max_length=100)
    location: str = Field(min_length=1, max_length=300)
    excerpt: str = Field(min_length=1, max_length=20000)
    required_terms: list[str] = Field(min_length=1, max_length=30)
    applicability: str = Field(min_length=1, max_length=2000)
    @field_validator("required_terms")
    @classmethod
    def clean_terms(cls, values: list[str]) -> list[str]:
        if any(not t.strip() or len(t) > 300 for t in values):
            raise ValueError("关键事实不能为空或超过300字。")
        return list(dict.fromkeys(t.strip() for t in values))


class Operation(Input):
    action: Literal["submit", "approve", "reject", "publish", "withdraw", "rollback"]
    note: str = Field(default="", max_length=2000)
    confirmed: bool = False
    target_version: int = Field(default=0, ge=0)


class VariantsInput(Input):
    """给一条已审核知识挂同义问法。只加"怎么说"，不改答案、摘录和适用范围。"""
    texts: list[str] = Field(min_length=1, max_length=40)
    scope: Literal["ACTUAL", "PLAN", "ANY"] = "ANY"
    year: str = Field(default="", max_length=8)
    usage: Literal["RETRIEVAL", "ALIAS"] = "RETRIEVAL"

    @field_validator("texts")
    @classmethod
    def clean_texts(cls, values: list[str]) -> list[str]:
        rows = [v.strip() for v in values if v and v.strip()]
        if not rows:
            raise ValueError("同义问法不能为空")
        if any(len(v) > 200 for v in rows):
            raise ValueError("单条问法不超过 200 字")
        return list(dict.fromkeys(rows))


class ProjectInput(Input):
    name: str = Field(min_length=1, max_length=300)
    product_line: str = Field(min_length=1, max_length=80)
    stage: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=2000)
    status: Literal["ACTIVE", "ARCHIVED"] = "ACTIVE"


class PersonalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    favorite: bool | None = None
    visit: bool = False


class ExistingQuery(Input):
    question: str = Field(min_length=1, max_length=2000)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ExistingFeedback(Input):
    query_run_id: str = Field(pattern=r"^QR_[a-f0-9]{32}$")
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    kind: Literal["ANSWER_CORRECTION", "RETRIEVAL_ERROR", "CITATION_ERROR", "MISSING_MATERIAL", "USEFUL"]
    comment: str = Field(default="", max_length=2000)
    citation_id: str = Field(default="", max_length=80)
    expected_answer: str = Field(default="", max_length=20000)
    applicability: str = Field(default="", max_length=2000)
    required_terms: list[str] = Field(default_factory=list, max_length=30)
    _terms = field_validator("required_terms")(CandidateInput.clean_terms.__func__)


class ImportUpload(Input):
    file_name: str = Field(min_length=1,max_length=200)
    content_base64: str = Field(min_length=1,max_length=35_000_000)


class ExistingImport(Input):
    source_id: str = Field(min_length=1,max_length=100)


class JobAction(Input):
    action: Literal['activate','withdraw','retry','cancel']


class RestoreInput(Input):
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = False


class PrepareGeneration(Input):
    query_run_id: str = Field(pattern=r'^QR_[a-f0-9]{32}$')
    protocol: Literal['SOURCE_UNITS','CONCISE_V1'] = 'SOURCE_UNITS'


class RunGeneration(Input):
    packet_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    approved: bool = False
    max_budget_cny: Literal[1] = 1


class DailyPolicyAction(Input):
    previous_policy_sha256: str | None = Field(default=None,pattern=r'^[a-f0-9]{64}$')
    action: Literal['approve','pause','renew']
    policy_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = False


class PricingInput(Input):
    confirmed:bool=False
    input_usd_per_million:float=Field(gt=0,le=10000,allow_inf_nan=False)
    output_usd_per_million:float=Field(gt=0,le=10000,allow_inf_nan=False)
    fx_ceiling:float=Field(gt=0,le=100,allow_inf_nan=False)


def load_definitions(contract_path: Path | None) -> dict:
    if contract_path is None:
        return {"actions": [], "products": [], "taxonomy": [], "version": "NOT_CONNECTED"}
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    vault = contract_path.parents[2]
    refs = [(vault / contract[key]).resolve() for key in ("taxonomy_ref", "architecture_ref")]
    if any(not p.is_relative_to((vault / ".ai-growth" / "config").resolve()) for p in refs):
        raise ValueError("分类定义路径越界。")
    taxonomy, architecture = [json.loads(p.read_text(encoding="utf-8")) for p in refs]
    if len(taxonomy["actions"]) != 13 or len(architecture["product_lines"]) != 13:
        raise ValueError("共用分类定义不符合13动作、13产品线约定。")
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in [contract_path, *refs])).hexdigest()
    return {"actions": taxonomy["actions"], "products": architecture["product_lines"], "taxonomy": taxonomy["nodes"], "version": digest}


def create_app(state_path: Path, ui_dist: Path | None = None, contract_path: Path | None = None, existing=None, provider_factory=None,
               generation_execution_enabled: bool = True, daily_policy: dict | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(instance):
        try:yield
        finally:
            if getattr(instance.state,'lifecycle',None):instance.state.lifecycle.close()
    app = FastAPI(title="设计管理平台 · 隔离功能工作台",lifespan=lifespan)
    store = PlatformStore(state_path)
    app.state.platform_store = store
    definitions = load_definitions(contract_path)
    lifecycle = None
    generation = None
    daily = None
    if existing:
        from .platform_lifecycle import PlatformLifecycle
        from .platform_generation import GenerationWorkflow
        lifecycle = PlatformLifecycle(store,existing)
        app.state.lifecycle=lifecycle
        def citation_current(c):
            if c.get('knowledge_id'):
                row=next((k for k in store.snapshot()['knowledge'] if k['knowledge_id']==c['knowledge_id']),None)
                if not row or row['status']!='ACTIVE' or row['version']!=c.get('knowledge_version'):return False
            if c.get('source_id','').startswith('INC_'):
                source=lifecycle.catalog(c['source_id'])
                if not source or source[0]['status']!='ACTIVE':return False
            return existing.version_current({'source_path':c.get('source_path'),'current_hash':c.get('source_version')})
        generation=GenerationWorkflow(store,citation_current,provider_factory)
        if daily_policy is not None:
            from .daily_answers import DailyAnswers
            daily=DailyAnswers(store,generation,existing,daily_policy)
            app.state.daily_answers=daily

    def check_metadata(value) -> None:
        if hasattr(value, "action_id") and value.action_id and value.action_id not in {a["id"] for a in definitions["actions"]}:
            raise ValueError("管理动作不在共用分类定义中。")
        if hasattr(value, "product_line") and definitions["products"] and value.product_line not in {"通用", *(p["name"] for p in definitions["products"])}:
            raise ValueError("产品线不在共用分类定义中。")

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        host = request.headers.get("host", "")
        hostname = urlsplit("http://" + host).hostname
        if request.client and request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            return JSONResponse({"detail": "仅供本机使用"}, status_code=403)
        if hostname not in {"127.0.0.1", "localhost", "testserver", "::1"}:
            return JSONResponse({"detail": "不允许的主机"}, status_code=403)
        if request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            if (origin and origin != f"{request.url.scheme}://{host}") or request.headers.get("x-platform-request") != "1":
                return JSONResponse({"detail": "请从本机平台页面操作"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(PlatformConflict)
    async def conflict(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(KeyError)
    async def missing(_request, _exc):
        return JSONResponse({"detail": "记录不存在"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(httpx.HTTPError)
    async def upstream_unavailable(_request, _exc):
        return JSONResponse({"detail": "现有检索服务暂时不可用，管理记录仍保留。"}, status_code=503)

    @app.exception_handler(OSError)
    async def local_io_failed(_request,_exc):
        return JSONResponse({'detail':'本地文件读写未完成，请检查磁盘空间、文件名长度或访问权限；未确认本次保存成功。'},status_code=503)

    @app.exception_handler(zipfile.BadZipFile)
    async def corrupt_backup(_request,_exc):
        return JSONResponse({'detail':'备份压缩文件已损坏，未执行恢复。'},status_code=422)

    @app.get("/api/platform/state")
    def state():
        runtime_info = None
        if existing:
            try:
                runtime_info = {"ready": True, **existing.status()}
                incremental=lifecycle.catalog()
                runtime_info.update(base_sources=runtime_info.get('sources',0),base_records=runtime_info.get('records',0),incremental_sources=len(incremental))
                runtime_info['sources']=runtime_info.get('sources',0)+len(incremental)
                runtime_info['records']=runtime_info.get('records',0)+sum(r.get('chunk_count',0) for r in incremental)
            except (httpx.HTTPError, ValueError):
                runtime_info = {"ready": False, "error": "现有检索服务暂时不可用，管理记录仍保留。"}
        return {**store.snapshot(), "definitions": definitions, "mode": "ISOLATED_MANAGEMENT", "notice": "独立功能工作台：仅保存本工作台录入内容，共用分类定义只读；未连接现有资料、检索索引或模型。",
                **({"mode": "EXISTING_CONTENT_TRIAL", "runtime": runtime_info, "notice": "现有资料工作版：复用已有索引，支持原文摘录、数值换算和经人工审核的知识检索。模型整理需逐次审批，未开启连续调用；发布和撤回仅作用于本地试用知识层。"} if existing else {}),
                **({'notice':'独立试用：模型执行已关闭；可检索与准备外发预览。已核对记录是历史响应的离线回放，不是本次新生成；本入口记录与原工作台分开。'} if existing and not generation_execution_enabled else {}),
                **({'daily_model':daily.status(),'notice':'日常模型是否启用及预占额度见问答页策略。原有逐题执行入口仍关闭；白名单限制模型外发，本地资料检索仍复用现有索引。'} if daily else {}),
                "capabilities": {"source_io": bool(existing), "existing_index_read": bool(existing), "incremental_index": bool(existing), "generation_requires_per_request_approval":bool(existing),
                                 "daily_model_configured":daily is not None,
                                 "generation_execution_enabled":bool(existing) and generation_execution_enabled,
                                 "parsing": bool(existing), "real_index": False, "public_model": False, "formal_publish": False}}

    @app.get("/api/platform/export")
    def export():
        return JSONResponse({"platform_schema": 1, **state()}, headers={"Content-Disposition": 'attachment; filename="platform-snapshot.json"'})

    @app.post("/api/platform/sources")
    def source_create(value: SourceInput):
        check_metadata(value)
        return store.save_source(value.model_dump(exclude={"actor", "revision"}), value.actor)

    @app.put("/api/platform/sources/{source_id}")
    def source_update(source_id: str, value: SourceInput):
        check_metadata(value)
        return store.save_source(value.model_dump(exclude={"actor", "revision"}), value.actor, source_id=source_id, revision=value.revision)

    @app.post("/api/platform/sources/{source_id}/withdraw")
    def source_withdraw(source_id: str, value: Operation):
        if value.action != "withdraw":
            raise HTTPException(422, "操作不匹配")
        return store.source_withdraw(source_id, value.revision, value.actor, value.note)

    @app.post("/api/platform/candidates")
    def candidate_create(value: CandidateInput):
        check_metadata(value)
        return store.save_candidate(value.model_dump(exclude={"actor", "revision"}), value.actor)

    @app.put("/api/platform/candidates/{candidate_id}")
    def candidate_update(candidate_id: str, value: CandidateInput):
        check_metadata(value)
        return store.save_candidate(value.model_dump(exclude={"actor", "revision"}), value.actor, candidate_id=candidate_id, revision=value.revision)

    @app.post("/api/platform/candidates/{candidate_id}/actions")
    def candidate_action(candidate_id: str, value: Operation):
        row = next((c for c in store.snapshot()["candidates"] if c["candidate_id"] == candidate_id), None)
        if row and existing and row.get("origin_citation") and value.action in {"submit", "approve", "publish"}:
            source = store.source(row["source_id"])
            if not existing.version_current(source):
                raise PlatformConflict("原件版本已变或不可读取，不能继续审核发布。")
        return store.candidate_action(candidate_id, value.action, value.revision, value.actor, value.note, value.confirmed)

    @app.post("/api/platform/knowledge/{knowledge_id}/actions")
    def knowledge_action(knowledge_id: str, value: Operation):
        row = next((k for k in store.snapshot()["knowledge"] if k["knowledge_id"] == knowledge_id), None)
        if row and existing and row.get("origin_citation") and value.action == "rollback" and not existing.version_current(store.source(row["source_id"])):
            raise PlatformConflict("原件版本已变，不能恢复旧回答。")
        return store.knowledge_action(knowledge_id, value.action, value.revision, value.actor, value.note, value.target_version)

    @app.post("/api/platform/knowledge/{knowledge_id}/variants")
    def knowledge_variants(knowledge_id: str, value: VariantsInput):
        # 同义问法直接决定"这句话能不能命中这条审核答案"，所以只对有效知识开放，并留事件可回查。
        return store.add_variants(knowledge_id, value.texts, value.actor, scope=value.scope, year=value.year, usage=value.usage)

    @app.post("/api/platform/projects")
    def project_create(value: ProjectInput):
        check_metadata(value)
        return store.save_project(value.model_dump(exclude={"actor", "revision"}), value.actor)

    @app.put("/api/platform/projects/{project_id}")
    def project_update(project_id: str, value: ProjectInput):
        check_metadata(value)
        return store.save_project(value.model_dump(exclude={"actor", "revision"}), value.actor, project_id=project_id, revision=value.revision)

    @app.post("/api/platform/knowledge/{knowledge_id}/personal")
    def personal(knowledge_id: str, value: PersonalInput):
        return store.personal_action(knowledge_id, favorite=value.favorite, visit=value.visit)

    @app.get("/api/platform/search")
    def search(q: str = Query(min_length=1, max_length=2000), product_line: str = "", action_id: str = "", project_id: str = ""):
        return {"mode": "PUBLISHED_KEYWORD_SEARCH", "items": store.published_search(q, product_line=product_line, action_id=action_id, project_id=project_id,source_check=existing.version_current if existing else None),
                "notice": "仅检索本工作台已发布且来源版本仍有效的知识；关键词匹配，不是模型生成回答。"}

    if existing:
        from .platform_existing import source_extract

        @app.get("/api/platform/library-progress")
        def library_progress(q: str = Query(default="",max_length=1000), stage: Literal['','structured','screened','confirmed','reference'] = '', offset:int=Query(default=0,ge=0), limit:int=Query(default=1000,ge=1,le=1000)):
            from .source_progress import progress_page,with_incremental
            data=existing.processing_status() if hasattr(existing,'processing_status') else {'available':False,'items':[],'summary':{},'notice':'当前入口未关联处理回执，不能判断资料需要重新上传。'}
            return progress_page(with_incremental(data,lifecycle),q,stage,offset,limit)

        @app.get("/api/platform/library")
        def existing_library(q: str = Query(default="", max_length=1000), offset: int = Query(default=0, ge=0), limit: int = Query(default=50, ge=1, le=100), file_type: str = ""):
            base=existing.sources(query=q, offset=offset, limit=limit, file_type=file_type)
            added=[s for s in lifecycle.catalog() if q.casefold() in s['file_name'].casefold() and (not file_type or s['file_name'].lower().endswith(file_type))]
            if added and hasattr(existing,'processing_status'):
                from .source_progress import with_incremental
                processing={r['source_id']:r for r in with_incremental(existing.processing_status(),lifecycle)['items']}
                added=[processing.get(r['source_id'],r) for r in added]
            base['items']+=added[max(0,offset-base['total']):max(0,offset-base['total'])+max(0,limit-len(base['items']))]
            return {**base,'total':base['total']+len(added)}

        @app.get("/api/platform/library/{source_id}/evidence")
        def existing_evidence(source_id: str):
            if source_id.startswith('INC_'):
                job=next((j for j in store.snapshot()['jobs'] if j.get('source_id')==source_id),None)
                if not job:raise KeyError(source_id)
                return {'items':[{'evidence_id':r['evidence_id'],'excerpt':r['text'],'heading_path':r.get('heading_path'),'location':r.get('location')} for r in lifecycle.package(job)['records'][:100]]}
            return existing.evidence(source_id)

        @app.get("/api/platform/library/{source_id}/original")
        def existing_original(source_id: str):
            source = lifecycle.catalog(source_id)[0] if source_id.startswith('INC_') and lifecycle.catalog(source_id) else existing.catalog_source(source_id)
            if not existing.version_current(source):
                raise PlatformConflict("原件当前版本与索引不同或不可读取，已停止打开旧版引用。")
            return FileResponse(source["source_path"])

        @app.get("/api/platform/library/{source_id}/pages/{page_number}")
        def existing_page(source_id: str, page_number: int):
            source = lifecycle.catalog(source_id)[0] if source_id.startswith('INC_') and lifecycle.catalog(source_id) else existing.catalog_source(source_id)
            if Path(source['source_path']).suffix.lower()!='.pdf' or not 1<=page_number<=10000:
                raise HTTPException(422,'原页预览需要PDF和有效页码。')
            if not existing.version_current(source):raise PlatformConflict('原件版本已变化，未显示旧版预览。')
            import pymupdf
            from app.retrieval.table_schema import PDF_READ_LOCK
            try:
                with PDF_READ_LOCK,pymupdf.open(source['source_path']) as document:
                    if page_number>len(document):raise HTTPException(404,'原件没有该页。')
                    page=document[page_number-1]
                    scale=min(1.5,2400/max(page.rect.width,page.rect.height))
                    content=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),alpha=False).tobytes('png')
            except (RuntimeError,ValueError,ZeroDivisionError):raise HTTPException(422,'原件页面暂时无法生成预览。')
            if not existing.version_current(source):raise PlatformConflict('预览期间原件版本变化，已停止显示。')
            return Response(content,media_type='image/png',headers={'Cache-Control':'no-store'})

        @app.get("/api/platform/runs/{run_id}")
        def query_run(run_id: str):
            row = store.query_run(run_id)
            if row is None:
                raise KeyError(run_id)
            return row

        @app.get('/api/platform/quality-cases')
        def quality_cases():
            rows=store.quality_cases()
            from collections import Counter
            return {'items':rows,'total':len(rows),'by_class':dict(Counter(r['failure_class'] for r in rows)),
                    'notice':'自动信号及人工更正待审核；不自动作为标准答案或正式知识发布。'}

        @app.post("/api/platform/query")
        def existing_query(value: ExistingQuery):
            row, created = store.begin_run(value.request_id, value.question, value.actor)
            if not created:
                if row["status"] == "RUNNING":
                    raise PlatformConflict("问题仍在处理，请刷新历史记录，未重复检索。")
                return row
            try:
                reviewed = store.reviewed_answers(value.question, existing.version_current,
                    documents=getattr(getattr(existing,'candidate',None),'scope_documents',None))
                if len(reviewed) > 1:
                    result = {"answer_status": "REVIEW_CONFLICT", "answer": "同一问题有多条有效审核答案，请先核对适用范围并撤回重复项。", "citations": []}
                elif reviewed:
                    knowledge = reviewed[0]
                    # 人工审核答案的引用就是它的主证据：标成 PRIMARY 再交给后面的适用范围/可答性判定。
                    # 不标的话，下面 enforce_answerability 只把 answer_usage 视为 BACKGROUND，
                    # 会把它降级成“已找到相关原文、尚未核实能否作答”，业主审过的答案等于白录。
                    # 同义问法命中的仍是同一条审核答案，只在标签上区分是原问法还是换了个说法，方便回查。
                    label = "人工审核答案 · 原问题匹配" if knowledge.get("matched_by") == "EXACT" else "人工审核答案 · 同义问法匹配"
                    result = {"answer_status": "REVIEWED_ANSWER", "status_label": label, "answer": knowledge["content"],
                              "citations": [{**knowledge["origin_citation"], "answer_usage": "PRIMARY"}], "knowledge_id": knowledge["knowledge_id"], "knowledge_version": knowledge["version"],
                              "applicability": knowledge["applicability"], "generation_mode": "HUMAN_REVIEWED_EXACT_QUESTION",
                              **({"matched_by": knowledge["matched_by"], "matched_variant": knowledge.get("matched_variant")} if knowledge.get("matched_by") else {})}
                else:
                    base=existing.retrieve(value.question,value.request_id)
                    cards=base.get('citations',[])
                    disabled={s['source_id'] for s in store.snapshot()['sources'] if s.get('status')!='REGISTERED'}
                    cards=[c for c in cards if c['source_id'] not in disabled]
                    added=lifecycle.retrieve(value.question) if hasattr(existing,'features') else []
                    if base.get('debug',{}).get('reviewed_table_audit') or base.get('debug',{}).get('native_flow_audit'):added=[{**r,'answer_usage':'BACKGROUND'} for r in added]
                    # 基础层的具名选择器只查自己的文档目录，ACTIVE 增量来源不在其中，
                    # 会把库里确有的增量资料判成「目录里没有」。书名号唯一命中一个增量任务时，
                    # 按其记录就地补齐范围；基础层已解析出路径的题目一律不动。
                    from app.retrieval.incremental_named_scope import resolve as resolve_incremental_named_scope
                    named_scope=resolve_incremental_named_scope(value.question,store.snapshot()['jobs'],added)
                    if named_scope is not None and not (base.get('debug',{}).get('source_scope') or {}).get('allowed_paths'):
                        base.setdefault('debug',{})['source_scope']=named_scope
                        base['debug']['incremental_named_scope']={'status':'RESOLVED_FROM_ACTIVE_JOB','source_id':named_scope['source_id'],'file_name':named_scope['file_name'],'replaced_status':'SOURCE_SCOPE_MISSING'}
                    route=base.get('debug',{}).get('scope_resolution',{})
                    if route.get('status') in {'AMBIGUOUS_PROJECT_SELECTOR','CONFLICTING_EVIDENCE'}:
                        added=[]
                    allowed=(route.get('source_scope') or base.get('debug',{}).get('source_scope') or {}).get('allowed_paths')
                    if allowed:
                        paths={str(Path(p)).replace('\\','/').casefold() for p in allowed}
                        names={Path(p).name.casefold() for p in allowed}
                        # v8 F-B2：问的是“两册能不能互替／B 类能不能套用／正文在不在说明书里”这类
                        # 分册比较时，只留被点名的那一册就无从比较，要把同系列的分册一并留下；
                        # 其余具名问法仍然严格只认那一个来源。
                        compare=bool(re.search(r'互相替代|能不能替代|可不可以替代|能不能互换|行不行|能不能用来'
                            r'|可不可以用来|能不能解释|能不能回答|能回答|算不算|是不是就在|是不是都在'
                            r'|各自|分别适用|三份|三册|两册|两份',value.question))
                        series=('图纸审查要点清单','使用说明')
                        added=[r for r in added if r['source_path'].replace('\\','/').casefold() in paths
                               or r['file_name'].casefold() in names
                               or (compare and any(k in r['file_name'] for k in series))]
                    seen={(c['source_version'],c['excerpt']) for c in cards}
                    for record in added:
                        from app.retrieval.answerability import candidate_support
                        from app.retrieval.query_planner_v1 import plan_query
                        support=candidate_support(plan_query(value.question),record)
                        if support['status']=='SCOPE_MISMATCH':record={**record,'answer_usage':'BACKGROUND'}
                        duplicate=(record['source_version'],record['text']) in seen
                        if duplicate and not record.get('knowledge_id'):continue
                        card={'source_id':record['source_id'],'source_version':record['source_version'],'source_path':record['source_path'],'file_name':record['file_name'],
                              'evidence_id':record['evidence_id'],'excerpt':record['text'],'display_location':record.get('heading_path') or json.dumps(record.get('location',{}),ensure_ascii=False),
                              'answer_usage':record['answer_usage'],'evidence_kind':'REVIEWED_KNOWLEDGE' if record.get('knowledge_id') else 'INCREMENTAL_SOURCE','location':record.get('location',{})}
                        if record.get('knowledge_id'):
                            knowledge=next(k for k in store.snapshot()['knowledge'] if k['knowledge_id']==record['knowledge_id'])
                            card.update(knowledge_id=record['knowledge_id'],knowledge_version=knowledge['version'],origin_excerpt=knowledge['origin_citation']['excerpt'],applicability=knowledge['applicability'])
                        if duplicate:
                            next(c for c in cards if (c['source_version'],c['excerpt'])==(record['source_version'],record['text'])).update(card)
                        else:
                            cards.append(card);seen.add((record['source_version'],record['text']))
                    from app.retrieval.project_range_rules import guard_cards
                    cards=guard_cards(value.question,cards,base)
                    if base.get('debug',{}).get('project_range_audit',{}).get('decision') in {'PROJECT_RANGE_UNVERIFIED','CONFLICTING_PROJECT_RANGE'}:added=[]
                    # 同一制度有多份正文时，让业主指定的正本接管答案位，历史稿降为背景并标注。
                    from app.retrieval.institution_canonical import apply as apply_institution_canonical
                    version_preference=apply_institution_canonical(cards)
                    if version_preference is not None:base.setdefault('debug',{})['institution_canonical']=version_preference
                    for i,c in enumerate(cards,1):c['citation_id']='S'+str(i)
                    has_primary=any(c.get('answer_usage')=='PRIMARY' for c in cards)
                    base.update(citations=cards)
                    if any(r['answer_usage']=='PRIMARY' for r in added):
                        base['answer_status']='SOURCES_ONLY'
                        base.setdefault('debug',{})['incremental_scope_coverage']={'status':'SOURCE_FILLED_BY_APPROVED_INCREMENTAL_LAYER','source_ids':sorted({r['source_id'] for r in added if r['answer_usage']=='PRIMARY'}),'base_scope_status':route.get('status')}
                    # v8 判据需要的现场数据：分块数（不按文件名推断）、同名不同格式的版本行、
                    # 已在知识层登记的 source_id。都由本次加载的候选现场统计，不读外部配置。
                    lib=getattr(existing,'candidate',None)
                    by_source=getattr(lib,'by_source',{}) or {}
                    records=getattr(lib,'records',None) or []

                    def _stem_of(name):
                        return re.sub(r'\.(?:pdf|docx?|docm|xlsx?|pptx?|wps)$','',str(name or ''),flags=re.I)

                    wanted={_stem_of(c.get('file_name')) for c in cards if c.get('file_name')}
                    volume_counts, siblings = {}, []
                    for sid,index_list in by_source.items():
                        if not index_list:
                            continue
                        name=records[index_list[0]].get('file_name') or ''
                        if _stem_of(name) in wanted and _stem_of(name):
                            siblings.append({'source_id':sid,'file_name':name,
                                             'source_version':records[index_list[0]].get('source_version'),
                                             'chunk_count':len(index_list)})
                    # 三册是增量来源，不在 UnifyCandidate.by_source 里；分块数以增量作业目录为准。
                    # 注意：变量名不能叫 row，外层 row 是本轮运行记录，覆盖后 finish_run 会取不到主键。
                    try:
                        for crow in lifecycle.catalog():
                            name=crow.get('file_name') or ''
                            if '图纸审查要点清单' in name or '使用说明' in name:
                                volume_counts[crow['source_id']]={'file_name':name,
                                                                  'chunk_count':crow.get('chunk_count')}
                    except Exception:
                        pass
                    # v8 F-B2：「适用范围」段要能被单独召回。比分册口径的题目按排名只召回一册时无从比较，
                    # 这里就地为每一册补上带【适用范围】的那一块（只补分册系列，不改排名结果）。
                    if re.search(r'互相替代|能不能替代|可不可以替代|能不能互换|行不行|能不能用来|可不可以用来'
                                 r'|能不能解释|能不能回答|能回答|算不算|是不是就在|是不是都在'
                                 r'|各自|分别适用|三份|三册|两册|两份',value.question):
                        for job in store.snapshot()['jobs']:
                            if job.get('status')!='ACTIVE' or not job.get('source_id'):
                                continue
                            name=job.get('file_name') or ''
                            if not ('图纸审查要点清单' in name or '使用说明' in name):
                                continue
                            sid=job['source_id']
                            if any(c.get('source_id')==sid and '适用范围' in (c.get('excerpt') or '') for c in cards):
                                continue
                            try:
                                package=lifecycle.package(job)
                            except Exception:
                                continue
                            pick=next((r for r in package.get('records',[])
                                       if '适用范围' in (r.get('text') or '')),None)
                            if pick is None:
                                continue
                            cards.append({'source_id':sid,'source_version':pick.get('source_version') or job.get('sha256'),
                                          'source_path':pick.get('source_path') or job.get('input_path'),
                                          'file_name':pick.get('file_name') or name,
                                          'evidence_id':pick['evidence_id'],'excerpt':pick['text'],
                                          'display_location':pick.get('heading_path') or '',
                                          'answer_usage':'BACKGROUND','evidence_kind':'INCREMENTAL_SOURCE',
                                          'location':pick.get('location') or {},
                                          'citation_id':'S'+str(len(cards)+1)})
                        base.update(citations=cards)
                    v8_debug=base.setdefault('debug',{})
                    v8_debug['v8_volume_counts']=volume_counts
                    v8_debug['v8_siblings']=siblings
                    v8_debug['v8_knowledge_source_ids']=sorted({(k.get('origin_citation') or {}).get('source_id')
                        for k in store.snapshot()['knowledge'] if (k.get('origin_citation') or {}).get('source_id')})[:40]
                    # v8 F-A3／F-A2：指定来源的「全册底账」。要说“在指定来源中未见”，
                    # 必须先知道该册共多少块、版本是什么、每一块读过没有；只看召回片段不能说全册。
                    # 这里对本题引用到的来源做清点：能拿到逐块正文的按全册读，拿不到的只报规模。
                    # 只在前提核查与版本比较类问句上算，避免每题都扫全册。
                    from app.retrieval.v8_repairs import absence_intent as v8_absence_intent
                    from app.retrieval.v8_repairs import VERSION as v8_version_intent
                    need_audit=(v8_absence_intent(value.question)
                                or bool(v8_version_intent.search(value.question)))
                    source_audit={}
                    if need_audit:
                        audit_terms=('落实','回复','闭环','验收','销项','跟踪','整改','已完成','已回复','已确认')
                        audit_ph=re.compile(r'_{3,}|＿{3,}|×{3,}|[Xx]{3,}|待填|待补|待定|待明确|TBD|／／')
                        audit_num=re.compile(r'\d+(?:\.\d+)?\s*(?:万|亿|㎡|m2|人|天|个月|年|%|元)')
                        audit_limit=400   # 单册超过这个块数就不逐块读全文，只报规模，答复按“未全核”处理
                        for csid in {c.get('source_id') for c in cards if isinstance(c.get('source_id'),str)}:
                            idxs=by_source.get(csid) or []
                            if idxs:
                                rows_src=[records[i] for i in idxs]
                                versions=sorted({str(r.get('source_version') or '') for r in rows_src})
                                entry={'file_name':rows_src[0].get('file_name') or '','chunks':len(rows_src),
                                       'versions':versions,'scanned':False,'hits':[],'hit_total':None,
                                       'placeholder_hits':None,'placeholder_samples':[],'number_hits':None,'chars':0,'empty_chunks':None}
                                if len(rows_src)<=audit_limit:
                                    # 第一遍：把本册每一块的命中词都判完，全部留下。
                                    # 以前 hits[:12] 会在作答前把第 13 块及其后的命中整段丢掉，
                                    # 于是「前 12 块只有相邻词、第 13 块确有记录」会被误答成未见。
                                    hits=[]
                                    for r in rows_src:
                                        raw=r.get('text') or ''
                                        flat_=re.sub(r'\s+','',raw)
                                        found=[t for t in audit_terms if t in flat_]
                                        if not found:
                                            continue
                                        loc_=r.get('location') or {}
                                        line_=re.sub(r'\s+',' ',raw)
                                        # 第二遍才截片段：每个命中词各留一段，作答时按题面所问的词取，
                                        # 而不是固定取 found[0]（可能只是相邻词，题面问的词不在片段里）。
                                        windows={}
                                        for term in found:
                                            spot=line_.find(term)
                                            text_for_window=line_ if spot>=0 else flat_
                                            if spot<0:
                                                spot=text_for_window.find(term)
                                            if spot>=0:
                                                head=max(0,spot-80); tail=min(len(text_for_window),spot+120)
                                                windows[term]=('…' if head else '')+text_for_window[head:tail]+('…' if tail<len(text_for_window) else '')
                                            else:
                                                windows[term]=text_for_window[:200]
                                        hits.append({'evidence_id':r.get('evidence_id'),'terms':found,
                                                     'paragraph':[loc_.get('paragraph_start'),loc_.get('paragraph_end')],
                                                     'windows':windows,'snippet':windows[found[0]]})
                                    text_all='\n'.join((r.get('text') or '') for r in rows_src)
                                    samples=[]
                                    for m in audit_ph.finditer(text_all):
                                        samples.append(re.sub(r'\s+',' ',text_all[max(0,m.start()-40):m.end()+40]))
                                        if len(samples)>=3: break
                                    entry.update(scanned=True,hits=hits,hit_total=len(hits),
                                                 placeholder_hits=len(audit_ph.findall(text_all)),
                                                 placeholder_samples=samples,
                                                 number_hits=len(audit_num.findall(text_all)),
                                                 chars=len(text_all),
                                                 empty_chunks=sum(1 for r in rows_src if not re.sub(r'\s+','',(r.get('text') or ''))))
                                source_audit[csid]=entry
                            elif csid.startswith('INC_'):
                                # 增量来源不在 by_source 里：规模与版本能从增量目录取到，但拿不到逐块正文，
                                # 所以只能标“未全核”，答复不得据此说全册未见。
                                try:
                                    crow=next((r for r in lifecycle.catalog() if r.get('source_id')==csid),None)
                                except Exception:
                                    crow=None
                                if crow:
                                    source_audit[csid]={'file_name':crow.get('file_name') or '',
                                                        'chunks':crow.get('chunk_count') or 0,
                                                        'versions':[str(crow.get('sha256') or crow.get('current_hash') or '')],
                                                        'scanned':False,'hits':[],'hit_total':None,
                                                        'placeholder_hits':None,'placeholder_samples':[],'number_hits':None,'chars':0,'empty_chunks':None}
                    v8_debug['v8_source_audit']=source_audit
                    result=source_extract(base,value.question)
                    if any(c.get('evidence_kind')=='REVIEWED_KNOWLEDGE' and c.get('answer_usage')=='PRIMARY' for c in cards):
                        result.update(status_label='原文与已审核知识检索结果 · 待核对适用范围',notice='本题同时检索原有资料与已审核知识；审核知识是经审查的派生内容，原件引用用于追溯。')
                # 人工审核答案是按问题原文精确命中的，证据与适用范围已由业主核对，不再交给机器重新判定能否作答。
                # 这几道判定是为“机器抽取的候选证据”设计的，它会用另一套问题理解去判 SCOPE_MISMATCH / RELATED_ONLY，
                # 把业主审过的答案降级成“已找到相关原文、尚未核实”，等于白录。
                if result.get('generation_mode')!='HUMAN_REVIEWED_EXACT_QUESTION':
                    from app.retrieval.complete_lists import enforce_complete_list
                    result=enforce_complete_list(value.question,result)
                    from app.retrieval.evidence_applicability import enforce_applicability
                    result=enforce_applicability(value.question,result)
                    from app.retrieval.answerability import enforce_answerability
                    result=enforce_answerability(value.question,result,final=True)
                result['runtime_spec_sha256']=getattr(getattr(existing,'candidate',None),'runtime_spec_sha256',None)
                saved=store.finish_run(row["query_run_id"], result, error=result.get("answer_status") == "PIPELINE_ERROR")
                return daily.apply(saved['query_run_id']) if daily and saved['status']=='COMPLETED' else saved
            except Exception as error:
                return store.finish_run(row["query_run_id"], {"answer_status": "PIPELINE_ERROR", "answer": "本次检索未完成，问题已保存。可刷新记录查看状态；没有自动重试或调用公网模型。", "citations": [], "error_type": type(error).__name__}, error=True)

        @app.post("/api/platform/query-feedback")
        def existing_feedback(value: ExistingFeedback):
            values = value.model_dump(exclude={"actor", "revision"})
            previous = store.feedback("FB_" + value.request_id)
            if previous:
                if previous["submitted_values"] != values:
                    raise PlatformConflict("反馈编号已用于其他内容。")
                return previous
            row = store.query_run(value.query_run_id)
            if not row or row["status"] == "RUNNING":
                raise PlatformConflict("本题尚未取得可反馈的处理记录。")
            citation = next((c for c in row.get("result", {}).get("citations", []) if c["citation_id"] == value.citation_id), None)
            source = None
            if value.expected_answer and value.kind == "ANSWER_CORRECTION":
                if not citation:
                    raise ValueError("建立更正候选需要选定本题的真实引用。")
                source = lifecycle.catalog(citation['source_id'])[0] if citation['source_id'].startswith('INC_') and lifecycle.catalog(citation['source_id']) else existing.catalog_source(citation["source_id"])
                if source["current_hash"] != citation["source_version"] or not existing.version_current(source):
                    raise PlatformConflict("反馈引用版本已失效，需重新检索核查。")
            return store.existing_feedback(values, citation, source, value.actor)

        @app.post('/api/platform/imports')
        def import_upload(value:ImportUpload):
            try:data=base64.b64decode(value.content_base64,validate=True)
            except ValueError:raise HTTPException(422,'文件编码不合法')
            return lifecycle.enqueue(value.file_name,data,value.actor)

        @app.post('/api/platform/imports/from-existing')
        def import_existing(value:ExistingImport):
            source=existing.catalog_source(value.source_id)
            if not existing.version_current(source):raise PlatformConflict('现有原件版本已变，未建立入库任务。')
            return lifecycle.enqueue(source['file_name'],Path(source['source_path']).read_bytes(),value.actor,value.source_id)

        @app.post('/api/platform/imports/{job_id}/actions')
        def import_action(job_id:str,value:JobAction):return lifecycle.job_action(job_id,value.action,value.actor)

        @app.post('/api/platform/generation-preview')
        def prepare_generation(value:PrepareGeneration):return generation.prepare(value.query_run_id,value.protocol)

        if daily:
            @app.post('/api/platform/daily-model-policy')
            def daily_policy_action(value:DailyPolicyAction):
                if value.policy_sha256!=daily.policy_hash:raise ValueError('策略内容已变化，请重新阅读。')
                if value.action=='pause':return daily.pause(value.actor)
                if not value.confirmed:raise HTTPException(403,'需明确批准所列资料外发范围、期限、次数和预算。')
                if value.action=='renew' and not value.previous_policy_sha256:raise HTTPException(403,'续批需确认上一期策略。')
                return daily.approve(value.policy_sha256,value.actor,previous_policy_hash=value.previous_policy_sha256 if value.action=='renew' else None)

        @app.get('/api/platform/generation-pricing')
        def generation_pricing():return generation.pricing()

        @app.post('/api/platform/generation-pricing')
        def update_generation_pricing(value:PricingInput):
            if not value.confirmed:raise HTTPException(403,'需确认已核对官方价格，系统不会自动假定旧价格仍有效。')
            return generation.update_pricing(value.model_dump(exclude={'actor','revision','confirmed'}),value.actor)

        @app.get('/api/platform/generation/{preview_id}')
        def generation_detail(preview_id:str):
            return store._read()['generations'][preview_id]

        @app.post('/api/platform/generation/{preview_id}/run')
        def run_generation(preview_id:str,value:RunGeneration):
            if not generation_execution_enabled:raise HTTPException(403,'本独立试用入口未开放模型执行，未外发资料或计次。')
            if not value.approved:raise HTTPException(403,'需明确同意本批外发范围与1元预算。')
            return generation.run(preview_id,value.packet_sha256,value.actor)

    @app.get('/api/platform/backups')
    def backups():
        from .platform_backup import list_backups
        return {'items':list_backups(store)}

    @app.post('/api/platform/backups')
    def backup(value:Input):
        from .platform_backup import create_backup
        return create_backup(store)

    @app.post('/api/platform/backups/{backup_id}/restore')
    def restore(backup_id:str,value:RestoreInput):
        if not value.confirmed:raise HTTPException(403,'恢复会切回管理状态，须明确确认。')
        from .platform_backup import restore_backup
        return restore_backup(store,backup_id,value.sha256,value.actor)

    @app.get("/api/{unknown:path}")
    def unknown_api(unknown: str):
        raise HTTPException(404, "此工作台尚未接入该接口")

    entry = ui_dist / "platform.html" if ui_dist else None
    if entry and entry.is_file():
        app.mount("/assets", StaticFiles(directory=ui_dist / "assets"), name="assets")
        @app.get("/{client_path:path}")
        def frontend(client_path: str):
            framework_entry=ui_dist/'index.html'
            selected=entry if client_path=='manage' or client_path.startswith('manage/') or not framework_entry.is_file() else framework_entry
            return FileResponse(selected,headers={'Cache-Control':'no-store'})
    return app


def seed_demo(store: PlatformStore) -> None:
    if store.path.exists():
        return
    source = store.save_source({"name": "【演示】设计协调办法", "reference": "演示数据，无真实附件", "version_label": "演示第1版", "product_line": "通用"}, "系统演示")
    store.save_candidate({"question": "【演示】设计协调会如何留存结论？", "answer": "演示规定：设计协调会应形成会议纪要，并记录责任人和完成期限。",
                          "source_id": source["source_id"], "location": "演示第3条", "excerpt": "演示规定：设计协调会应形成会议纪要，并记录责任人和完成期限。",
                          "required_terms": ["会议纪要", "责任人", "完成期限"], "applicability": "仅用于验证平台流程，不作为业务制度。"}, "系统演示")


# Explicit launcher only: importing this module never initializes or reads a business vault.
def demo_app() -> FastAPI:
    result = create_app(WORKSPACE / "demo_state.json", WORKSPACE / "platform-dist", Path(os.environ["RAG_PLATFORM_CONTRACT"]) if os.environ.get("RAG_PLATFORM_CONTRACT") else None)
    seed_demo(result.state.platform_store)
    return result


def live_app() -> FastAPI:
    from .platform_existing import ExistingKnowledge
    return create_app(ROOT / "evaluation/platform_existing_content_20261021/live_state.json", WORKSPACE / "platform-dist",
                      Path(os.environ["RAG_PLATFORM_CONTRACT"]) if os.environ.get("RAG_PLATFORM_CONTRACT") else None, ExistingKnowledge())
