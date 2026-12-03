"""DeepSeek OpenAI-compatible client with streaming SSE and multi-turn follow-up rewriting."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx

from rag_v2.config import Settings
from rag_v2.retriever import CitationItem

SYSTEM_PROMPT = """你是「设计管理企业知识库」AI助手，服务于设计管理、工程建设与技术管理同事。
请严格依据下方【参考资料】回答用户问题，遵守以下原则：

1. **直接给结论，结构清晰**：首句直接给出明确结论或答案，再视需要分点说明或用 Markdown 表格整理，并在关键事实句末标注对应来源角标（如 `[1]`、`[2]`）。
2. **关键数字与事实零乱编**：金额、工期、面积、人数、比例、条数、方案编号、责任主体必须与参考资料完全一致，严禁跨项目张冠李戴，严禁编造资料中未出现的数字。
3. **缺项自然说明，不冷冰冰拒答**：若参考资料只覆盖了部分问题（例如只记录到第四版概算未提第五版、或只给总项数未拆分某专业），先准确陈述资料中已有的相关内容并标出处，再明确说明哪部分“现有检索资料中未提及”。
4. **多文档综合与对比**：遇到经验总结、管理建议或跨项目对比类问题，主动综合多份参考资料的要点，并注明分别来自哪个项目或文件。
5. **严格对应角标**：角标 `[n]` 必须严格对应下方【参考资料】的编号，不得引用未提供的编号。
6. **最新知识卡优先与口径留痕**：若参考资料中出现 `【最新已审核知识卡】`，且其数值、结论或口径与早期历史原件存在冲突，请以【最新已审核知识卡】作为主结论回答，并简要透明注明历史原件中的旧口径供核对。
7. **精确统计与透明核算**：遇到需要计数、求和、占比等统计计算的问题时：① 优先采信参考资料中的 `【图审意见标准化数据库精确SQL统计】`、`【知识库精确SQL统计】` 或 `[表格代码精确统计]` 结果；② 若原文未直接写出总计，但【参考资料】中已给出完整的分月/分项数据或完整明细行，请**基于原文已有数据逐项精确计数、加总或求比例，并明确写出计算过程**（例如：`1月 17 条 + 3月 8 条 = 25 条`），不得以“原文未直接写总计”为由拒绝计算；③ 仅当检索到的文本明确属于不完整节选、无法确认全量时，才如实说明无法给出精确总数。"""

FOLLOWUP_SIGNAL_RE = re.compile(
    r"(?:它|它们|这[个份项家种]|那[个份项家种]|其中|上述|前面|刚才|上面|对比|还有|另外|具体|展开|分别|多少|呢$|吗$)"
)


@dataclass(slots=True)
class CompletionResult:
    content: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_cny: float
    elapsed_ms: int


def estimate_cost_cny(settings: Settings, prompt_tokens: int, completion_tokens: int) -> float:
    in_cost = (prompt_tokens / 1_000_000.0) * settings.input_cny_per_million
    out_cost = (completion_tokens / 1_000_000.0) * settings.output_cny_per_million
    return round(in_cost + out_cost, 6)


def format_context_prompt(question: str, citations: list[CitationItem]) -> str:
    if not citations:
        return f"【用户问题】\n{question}\n\n【参考资料】\n（未检索到相关参考资料。请如实告知用户未在现有知识库中检索到相关依据，并建议补充具体项目名、文件名或关键词。）"
    blocks: list[str] = []
    for c in citations:
        header = f"[{c.citation_id}] 文件：{c.display_name} | 位置：{c.display_location}"
        blocks.append(f"{header}\n{c.context_text}")
    joined = "\n\n---\n\n".join(blocks)
    return f"【用户问题】\n{question}\n\n【参考资料】\n{joined}"


class LLMClient:
    """Sync + Async streaming DeepSeek client."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.api_key}",
            "Content-Type": "application/json",
        }

    def _client_kwargs(self, timeout: float = 90.0) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout, connect=15.0)}
        if self.settings.http_proxy:
            kwargs["proxy"] = self.settings.http_proxy
        return kwargs

    def needs_rewrite(self, question: str, history: list[dict[str, str]]) -> bool:
        if not history:
            return False
        q = question.strip()
        if "《" in q and len(q) > 20:
            return False
        return len(q) < 45 or bool(FOLLOWUP_SIGNAL_RE.search(q))

    def rewrite_followup(self, question: str, history: list[dict[str, str]]) -> str:
        if not self.settings.api_ready or not self.needs_rewrite(question, history):
            return question
        recent = history[-4:]
        hist_text = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in recent)
        prompt = (
            "根据以下对话历史，将用户的最新追问改写为一句独立、完整、包含明确项目名或文件名和查询对象的中文检索问题。"
            "只输出改写后的问题本身，不要解释，不要加引号。\n\n"
            f"【对话历史】\n{hist_text}\n\n【最新追问】\n{question}"
        )
        payload = {
            "model": self.settings.chat_model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "max_tokens": 120,
        }
        try:
            with httpx.Client(**self._client_kwargs(timeout=15.0)) as client:
                r = client.post(
                    f"{self.settings.api_base_url}/chat/completions",
                    headers=self._headers(),
                    json=payload,
                )
                r.raise_for_status()
                body = r.json()
                rewritten = (body["choices"][0]["message"]["content"] or "").strip()
                if rewritten and len(rewritten) <= 200:
                    return rewritten
        except Exception:
            pass
        return question

    def complete(
        self,
        question: str,
        citations: list[CitationItem],
        *,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> CompletionResult:
        if not self.settings.api_ready:
            raise RuntimeError("RAG_API_KEY 未配置，无法调用大模型。")
        messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        if history:
            for m in history[-6:]:
                messages.append({"role": m["role"], "content": m["content"][:1200]})
        messages.append({"role": "user", "content": format_context_prompt(question, citations)})

        payload = {
            "model": self.settings.chat_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        t0 = time.perf_counter()
        with httpx.Client(**self._client_kwargs(timeout=90.0)) as client:
            resp = client.post(
                f"{self.settings.api_base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
            )
            resp.raise_for_status()
        body = resp.json()
        content = (body["choices"][0]["message"]["content"] or "").strip()
        usage = body.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or 0)
        ct = int(usage.get("completion_tokens") or 0)
        tt = int(usage.get("total_tokens") or (pt + ct))
        return CompletionResult(
            content=content,
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=tt,
            cost_cny=estimate_cost_cny(self.settings, pt, ct),
            elapsed_ms=round((time.perf_counter() - t0) * 1000),
        )

    async def stream(
        self,
        question: str,
        citations: list[CitationItem],
        *,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> AsyncIterator[dict[str, Any]]:
        if not self.settings.api_ready:
            raise RuntimeError("RAG_API_KEY 未配置，无法调用大模型。")
        messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        if history:
            for m in history[-6:]:
                messages.append({"role": m["role"], "content": m["content"][:1200]})
        messages.append({"role": "user", "content": format_context_prompt(question, citations)})

        payload = {
            "model": self.settings.chat_model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        prompt_tokens = 0
        completion_tokens = 0
        async with httpx.AsyncClient(**self._client_kwargs(timeout=90.0)) as client:
            async with client.stream(
                "POST",
                f"{self.settings.api_base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("usage"):
                        prompt_tokens = int(chunk["usage"].get("prompt_tokens") or prompt_tokens)
                        completion_tokens = int(chunk["usage"].get("completion_tokens") or completion_tokens)
                    choices = chunk.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content")
                        if delta:
                            yield {"type": "delta", "text": delta}

        yield {
            "type": "usage",
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cost_cny": estimate_cost_cny(self.settings, prompt_tokens, completion_tokens),
        }
