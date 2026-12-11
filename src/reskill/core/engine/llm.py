"""
自研引擎模块（ADR-0006）

用 openai SDK 直连实现 tool-call 循环，替代 agno / hermes 双引擎。

核心是一个 while 循环：
    chat.completions.create(messages, tools=tool_defs)
      → 有 tool_calls 就执行、append 结果 → 再调
      → 直到无工具调用

引擎内建三件基建：
  1. 记忆句柄（memory.open）注入位（循环前注入 checkpoint/尾提示词，收尾写 assistant）
  2. 流式事件发射（对齐本地 core 的事件协议，供 streaming.py 消费）
  3. 记忆事件拦截（RunCompleted 时写 assistant 消息）

对外保持 create_agent / create_local_skills / run / arun 接口不变，
上层（streaming.py / core.py / cli.py）无感迁移。
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

import structlog
from openai import OpenAI

from ..config import AgentConfig as ConfigAgentConfig
from ..config import LLMConfig
from ..context import AgentContext
from ..events import (
    ReasoningContentDeltaEvent,
    RunCompletedEvent,
    RunContentEvent,
    ToolCallCompletedEvent,
    ToolCallStartedEvent,
)
from ..ext.tools import ToolSpec

logger = structlog.get_logger(__name__)

# ═══════════════════════════════════════════════════════
# 模型解析
# ═══════════════════════════════════════════════════════

def resolve_model(llm: LLMConfig) -> tuple:
    """解析 LLM 配置并返回 (provider, model_id, api_key, base_url)"""
    provider = "openai"
    model_id = llm.model or "gpt-4o-mini"
    if model_id and ":" in model_id:
        provider, model_id = model_id.split(":", 1)

    api_key = llm.api_key
    if api_key is None:
        env_var_map = {
            "openai": "OPENAI_API_KEY",
            "qwen": "QWEN_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
        }
        env_var = env_var_map.get(provider.lower(), "OPENAI_API_KEY")
        api_key = os.environ.get(env_var)

    return provider, model_id, api_key, llm.base_url


def resolve_reasoning(model_id: str, reasoning: bool | None) -> bool:
    """解析 reasoning 配置"""
    if reasoning is not None:
        return reasoning
    model_id_lower = model_id.lower() if model_id else ""
    is_qwen = model_id_lower.startswith("qwen")
    return not is_qwen


def build_tool_schemas(
    specs: list[ToolSpec],
) -> tuple[list[dict], dict[str, Any], dict[str, bool]]:
    """把扩展提供的 ToolSpec 合并为 openai tool schemas。

    核心不内置任何工具；同名的后者被忽略（记录告警），避免两个扩展互相覆盖。
    """
    schemas: list[dict] = []
    dispatcher: dict[str, Any] = {}
    quota: dict[str, bool] = {}
    seen: set[str] = set()

    for spec in specs:
        if not spec.name or spec.handler is None:
            continue
        if spec.name in seen:
            logger.warning("tool-duplicate-name", tool=spec.name)
            continue
        seen.add(spec.name)
        schemas.append(spec.schema())
        dispatcher[spec.name] = spec.handler
        quota[spec.name] = spec.uses_quota

    logger.info(
        "build-tool-schemas",
        count=len(schemas),
        names=[s["function"]["name"] for s in schemas],
    )
    return schemas, dispatcher, quota


# ═══════════════════════════════════════════════════════
# 事件流（异步 generator，供 streaming.py async for 消费）
# ═══════════════════════════════════════════════════════

# 简单的流式响应数据结构：把 openai 增量块转成本地 core 事件
# 不依赖 agno 的任何事件类，直接 emit 本地 core 的事件类。


def _drain_tool_calls_delta(delta: Any) -> dict:
    """从 openai 增量块中提取 tool_calls 增量。

    返回 {index: {id, name, arguments}}，供累积收集。
    """
    tool_calls = getattr(delta, "tool_calls", None)
    result: dict[int, dict] = {}
    if not tool_calls:
        return result
    for tc in tool_calls:
        idx = tc.index
        entry = result.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        if tc.id:
            entry["id"] = tc.id
        if tc.function and tc.function.name:
            entry["name"] += tc.function.name
        if tc.function and tc.function.arguments:
            entry["arguments"] += tc.function.arguments
    return result


# ═══════════════════════════════════════════════════════
# Agent 包装器
# ═══════════════════════════════════════════════════════

class LLMAgent:
    """自研引擎的 Agent 包装器。

    核心不认识 skill，也不内置工具：system prompt 片段与工具定义都由扩展
    经 ``llm.system_prompt`` / ``llm.tools`` 提供。
    """

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str | None,
        name: str = "Assistant",
        description: str | None = None,
        instructions: str | None = None,
        reasoning: bool = True,
        reasoning_effort: str | None = None,
        agent_visible_calls: list[dict] | None = None,
        context: AgentContext | None = None,
        stream: bool = True,
        num_history_responses: int = 10,
        max_tool_steps: int = 20,
        callback_turn: bool = False,
        hooks: Any = None,
    ):
        # The app's hook table, bound by whoever built this agent (ADR 0008): the engine fires its
        # points on it instead of reaching for a process-wide pointer.
        self.hooks = hooks
        # The loop `arun` runs on. The tool loop itself runs on a worker thread, so the turn's
        # observers are the one thing it has to hand back (`_dispatch_blocking`).
        self._loop: asyncio.AbstractEventLoop | None = None
        self._model = model
        self._api_key = api_key
        self._base_url = base_url
        self.name = name
        self.description = description
        self.instructions = instructions
        self.reasoning = reasoning
        self.reasoning_effort = reasoning_effort
        # 本轮记忆句柄由 memory.open 扩展点给出（可为 None）。
        self._memory: Any | None = None
        self._agent_visible_calls = agent_visible_calls or []
        self.context = context
        self.stream = stream
        self.num_history_responses = num_history_responses
        self.max_tool_steps = max_tool_steps
        self._turn_id: str | None = None
        # 本轮是否由「卡片按钮回调」触发（没有真实用户消息）。回调轮不允许新开流程，
        # 否则会在用户走到第 3/4 步时多推一张第 1 步的选款卡，把询价打断。
        self._callback_turn = callback_turn

        self.user_id = context.user_id if context else None
        self.session_id = context.session_id if context else None
        self._active_session_id: str | None = self.session_id

        # 工具定义来自扩展（llm.tools），每轮 arun 时征集。
        self._tool_schemas: list[dict] = []
        self._dispatcher: dict[str, Any] = {}
        self._quota_tools: dict[str, bool] = {}

        # openai 客户端（懒建，复用连接）
        self._client: OpenAI | None = None

    # ── 暴露给扩展的只读状态 ──
    @property
    def callback_turn(self) -> bool:
        return self._callback_turn

    # ── client ──
    def _get_client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(
                api_key=self._api_key or "sk-placeholder",
                base_url=self._base_url,
                timeout=120.0,
                max_retries=2,
            )
        return self._client

    # 针对 Qwen 模型：reasoning 关闭时显式传 enable_thinking=False（对齐旧 agno 行为）
    def _api_extra_body(self) -> dict | None:
        extra_body = {}
        if "qwen" in self._model.lower() and not self.reasoning:
            extra_body["enable_thinking"] = False
        return extra_body or None

    # ── 工具执行 ──
    def _execute_tool(self, name: str, arguments: str, session_id: str | None) -> tuple[str, bool]:
        """执行一个工具调用，返回 (result_str, is_error)。"""
        try:
            args = json.loads(arguments) if arguments else {}
        except json.JSONDecodeError:
            args = {}
            try:
                args = {"_raw": arguments}
            except Exception:
                args = {}

        try:
            handler = self._dispatcher.get(name)
            if handler is not None:
                result = handler(args)
                # 工具可选返回 (content, is_error) 来标记失败语义。
                if (
                    isinstance(result, tuple)
                    and len(result) == 2
                    and isinstance(result[1], bool)
                ):
                    return str(result[0]), result[1]
                if isinstance(result, str):
                    return result, False
                return json.dumps(result, ensure_ascii=False), False

            return json.dumps({
                "error": f"Unknown tool: {name}",
                "code": -1,
                "available_tools": [s["function"]["name"] for s in self._tool_schemas],
            }), True
        except Exception as e:
            logger.warning("tool-exec-error", tool=name, error=str(e))
            return json.dumps({"error": str(e), "code": -1}), True

    # ── the app's points, fired on the bound table ──
    async def _dispatch(
        self, name: str, *args: Any, propagate: tuple[type[BaseException], ...] = ()
    ) -> list[Any]:
        if self.hooks is None:
            logger.warning("agent-no-hooks", point=name)
            return []
        return await self.hooks.dispatch(name, *args, propagate=propagate)

    async def _dispatch_first(self, name: str, *args: Any) -> Any | None:
        if self.hooks is None:
            logger.warning("agent-no-hooks", point=name)
            return None
        return await self.hooks.dispatch_first(name, *args)

    def _dispatch_blocking(self, name: str, *args: Any, timeout: float = 30.0) -> list[Any]:
        """Fire a point from the worker thread that drives the tool loop.

        reflux's blocking bridge carries one event; these points take the turn's fields as positional
        arguments, so the round is scheduled on the loop `arun` captured. Ordering, isolation and the
        log record stay in `Hooks.dispatch` — only the hop differs — and a failing handler can no
        more take the worker down than it can take the loop down.
        """
        if self.hooks is None:
            logger.warning("agent-no-hooks", point=name)
            return []
        loop = self._loop
        if loop is None or loop.is_closed():
            logger.warning("agent-no-loop", point=name)
            return []
        try:
            future = asyncio.run_coroutine_threadsafe(self.hooks.dispatch(name, *args), loop)
            return future.result(timeout)
        except FutureTimeout:
            logger.warning("agent-hook-timeout", point=name, timeout=timeout)
            return []
        except Exception as error:  # noqa: BLE001 - a hook cannot take the calling thread down
            logger.warning("agent-hook-error", point=name, error=str(error))
            return []

    async def _prepare_tools(self, message: str) -> None:
        """向扩展征集本轮工具定义（核心没有内置工具）。"""
        specs: list[ToolSpec] = []
        results = await self._dispatch("llm.tools", self.context, self, message)
        for result in results:
            for spec in result or []:
                if isinstance(spec, ToolSpec):
                    specs.append(spec)
        self._tool_schemas, self._dispatcher, self._quota_tools = build_tool_schemas(specs)
    # ── 主入口：异步 flow ──
    async def arun(self, *args, stream: bool = True, stream_events: bool = True,
                   persist_user_message: bool = True, **kwargs) -> Any:
        """异步运行 Agent（while 工具循环）。

        主路径返回一个 async generator，产出本地 core 事件，
        streaming.py 用 `async for chunk in response` 消费。
        """
        user_message = args[0] if args else ""
        self._loop = asyncio.get_running_loop()
        # 卡片回调轮：没有真实用户消息，但必须给模型一条「本轮在干什么」的输入，
        # 否则它会拿历史里上一条用户消息当新需求（曾导致回调轮重新 start、
        # 多推一张第 1 步选款卡）。这段只进本次请求，不落库、不触发 turn 钩子。
        input_hint = str(kwargs.get("input_hint") or "")
        session_id = kwargs.get("session_id") or self.session_id
        user_id = kwargs.get("user_id") or self.user_id

        # 本轮唯一标识：推送的结构化块按它归属，取消/错误兜底也用它去重。
        turn_id = uuid.uuid4().hex
        self._turn_id = turn_id
        self._active_session_id = session_id
        metadata = getattr(self.context, "metadata", None)
        if isinstance(metadata, dict):
            metadata["turn_id"] = turn_id

        messages: list[dict] = []

        # system prompt：核心只提供 agent instructions，其余片段由扩展注入
        system = self.instructions or "You are a helpful assistant."
        fragments = await self._dispatch(
            "llm.system_prompt",
            self.context,
            self,
            user_message or "",
        )
        for fragment in fragments:
            if fragment:
                system += "\n\n" + fragment
        messages.append({"role": "system", "content": system})

        # 记忆句柄由 memory.open 扩展点给出；没有记忆扩展就是纯对话。
        if session_id:
            self._memory = await self._dispatch_first(
                "memory.open",
                self.context,
                session_id,
                user_message or "",
            )

        # 会话记忆注入位：get_context 返回的列表
        user_msg_injected = False  # user_message 是否已通过记忆上下文注入（防止重复 append）
        pushed = False
        if self._memory and session_id:
            if user_message and persist_user_message:
                try:
                    self._memory.push_user_message(session_id, user_message)
                    pushed = True
                except Exception as e:  # noqa: BLE001 - 记忆不可用不能丢当前消息
                    logger.warning("memory-push-error", user_id=user_id,
                                   session_id=session_id, error=str(e))
            try:
                context_messages = self._memory.get_context(session_id)
                for m in context_messages:
                    messages.append(m)
                # 只有 get_context 成功、且消息确实进了上下文，才算“已注入”；
                # 否则（库缺列/连接失败）回退到下面直接 append，不能把用户这句话吞掉
                user_msg_injected = pushed
            except Exception as e:
                logger.warning("db-restore-context-error", user_id=user_id,
                               session_id=session_id, error=str(e))

        # agent_visible 确定性调用（temporary，注入 tool_call/tool_result）
        if self._agent_visible_calls:
            # 这些调用发生在用户发这条消息之前，必须注入到本轮用户消息之前：
            # 若追加到消息末尾，模型会把它当成本轮刚调用完的工具结果
            # （例如把上一轮「询价单已提交，为您推荐N款」当成这次提问的答案）。
            tail_users: list[dict] = []
            while messages and messages[-1].get("role") == "user":
                tail_users.insert(0, messages.pop())
            self._inject_visible_calls(messages)
            messages.extend(tail_users)

        # 用户消息：仅当未通过工作记忆 push 时追加（push 后 get_context 已含它）
        if user_message and not user_msg_injected:
            messages.append({"role": "user", "content": user_message})

        # 卡片回调轮的「本轮输入」（temporary，不落库）：放在最后，模型才有
        # 明确的当前轮次，不会把历史消息误当成新需求。
        if input_hint:
            messages.append({"role": "user", "content": input_hint})

        # 扩展可在发请求前原地增删上下文（handler 收 (ctx, messages)）。
        await self._dispatch(
            "llm.context.build",
            self.context,
            messages,
        )

        # 工具定义同样来自扩展；没有扩展就没有工具。
        await self._prepare_tools(user_message or "")

        client = self._get_client()

        def emit_events():
            """同步生成事件（实际由异步包装拉取）。"""
            # 用同步 client 流式调用，把增量块转事件（在 asyncio.to_thread 中运行）
            return self._run_loop_sync(
                client, messages, session_id, user_id, user_message or ""
            )

        # _drive_async 是 async-generator 函数，返回给上层 async for 消费
        return self._drive_async(emit_events, session_id, user_id)

    def persist_partial(self, content: str) -> None:
        """取消/异常时兜底落库本轮已产出的内容与结构化块。

        与 engine 正常收尾共用 turn_id；若正常路径已经写过，这里会自动跳过。
        """
        if not self._memory or not self._active_session_id or not self._turn_id:
            return
        try:
            self._memory.write_assistant_message(
                self._active_session_id, content, turn_id=self._turn_id
            )
        except Exception as e:  # noqa: BLE001 - 兜底失败不能覆盖原始异常
            logger.warning(
                "memory-partial-write-error",
                user_id=self.user_id,
                session_id=self._active_session_id,
                turn_id=self._turn_id,
                error=str(e),
            )

    # 异步包装：把同步循环塞进 executor，事件经队列转 async generator
    async def _drive_async(self, emit_fn, session_id, user_id) -> Any:
        import queue
        import threading

        q: queue.Queue[Any] = queue.Queue()
        sentinel = object()

        def runner():
            try:
                for event in emit_fn():
                    q.put(event)
            except Exception as e:
                logger.error("engine-loop-error", user_id=user_id, session_id=session_id, error=str(e))
                # 把异常交给 async 侧，让上层统一发 error 帧并兜底落库。
                q.put(e)
            finally:
                q.put(sentinel)

        loop = asyncio.get_running_loop()
        thread = threading.Thread(target=runner, daemon=True)
        thread.start()

        while True:
            item = await loop.run_in_executor(None, q.get)
            if item is sentinel:
                break
            if isinstance(item, BaseException):
                raise item
            yield item

    def _run_loop_sync(
        self,
        client,
        messages,
        session_id,
        user_id,
        user_message: str = "",
    ):
        """同步工具循环内核（流式）。生成本地 core 事件序列。

        这是 ADR-0006 的核心：while 循环 + 工具回填。
        流式语义与参考实现一致：
          - assistant content 按增量分片 emit RunContentEvent（流式输出）
          - 工具调用 emit ToolCallStarted/Completed（由 streaming.py 用
            render_tool_format 把描述整理为 COT，参考 step 的 COT 并非
            模型的 thinking，而是工具调用描述的格式化）
        """
        turn_id = self._turn_id
        quota_rounds = 0  # 消耗配额的工具体调用轮次（由 ToolSpec.uses_quota 声明）

        while True:
            if quota_rounds >= self.max_tool_steps:
                content = "达到最大工具轮数上限，停止。"
                if self._memory and session_id:
                    try:
                        self._memory.write_assistant_message(
                            session_id, content, turn_id=turn_id
                        )
                    except Exception as e:  # noqa: BLE001 - 落库失败不能阻止收尾
                        logger.warning("memory-write-error", user_id=user_id,
                                       session_id=session_id, error=str(e))
                self._dispatch_blocking(
                    "llm.turn.complete",
                    self.context,
                    user_message,
                    content,
                )
                yield RunContentEvent(content=content, reasoning_content="")
                yield RunCompletedEvent(content=content)
                return

            try:
                extra_body = self._api_extra_body()
                request_kwargs: dict[str, Any] = {
                    "model": self._model,
                    "messages": messages,
                    "tools": self._tool_schemas or None,
                    "stream": True,
                }
                if self.reasoning_effort:
                    request_kwargs["reasoning_effort"] = self.reasoning_effort
                if extra_body is not None:
                    request_kwargs["extra_body"] = extra_body
                stream = client.chat.completions.create(**request_kwargs)
            except Exception as e:
                # 错误透传：不区分类型，Agent/用户需要知道具体原因（如 429 限流）
                logger.error("llm-request-error", user_id=user_id,
                             session_id=session_id, model=self._model, error=str(e))
                error_content = f"[LLM 请求失败] {e}"
                # 已经推送的图表/表单不能因为本轮失败而丢失。
                if self._memory and session_id:
                    try:
                        self._memory.write_assistant_message(
                            session_id, error_content, turn_id=turn_id
                        )
                    except Exception as write_error:  # noqa: BLE001
                        logger.warning(
                            "memory-write-error",
                            user_id=user_id,
                            session_id=session_id,
                            error=str(write_error),
                        )
                self._dispatch_blocking(
                    "llm.turn.error",
                    self.context,
                    user_message,
                    str(e),
                    "request",
                )
                yield RunContentEvent(content=error_content, reasoning_content="")
                yield RunCompletedEvent(content=error_content)
                return

            # ── 累积流式增量 ──
            content_parts: list[str] = []
            # tool_calls 用 index 累积分片（openai 流式 tool_call 增量按 index 分发）
            tool_call_accum: dict[int, dict] = {}
            call_args_accum: dict[int, str] = {}

            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta

                # 内容增量（流式输出）
                if getattr(delta, "content", None):
                    content_parts.append(delta.content)
                    yield RunContentEvent(content=delta.content, reasoning_content="")

                # 模型思考增量（真实 thinking，仅极少数模型有；COT 主要靠工具调用渲染）
                if getattr(delta, "reasoning_content", None):
                    yield ReasoningContentDeltaEvent(reasoning_content=delta.reasoning_content)

                # 工具调用增量（累积，流式下 function.name/arguments 分多次到达）
                tcs = getattr(delta, "tool_calls", None)
                if tcs:
                    for tc in tcs:
                        idx = tc.index
                        entry = tool_call_accum.setdefault(idx, {"id": "", "name": ""})
                        if tc.id:
                            entry["id"] = tc.id
                        if tc.function and tc.function.name:
                            entry["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            call_args_accum[idx] = call_args_accum.get(idx, "") + tc.function.arguments

            content = "".join(content_parts)

            # 无工具调用 → 终局（reasoning 已在流式逐分片 emit，无需补发）
            if not tool_call_accum:
                # 收尾写 assistant（持久化 pending 的 user 消息 + 本次 assistant 回复）
                if self._memory and session_id:
                    logger.info("memory-write-attempt", user_id=user_id,
                                session_id=session_id, content_len=len(content))
                    try:
                        self._memory.write_assistant_message(
                            session_id, content, turn_id=turn_id
                        )
                        logger.info("memory-write-ok", user_id=user_id,
                                    session_id=session_id, content_len=len(content))
                    except Exception as e:
                        logger.warning("memory-write-error", user_id=user_id,
                                       session_id=session_id, error=str(e))

                # 回复已经落库（或写库失败但 turn 确定结束），通知扩展。
                self._dispatch_blocking(
                    "llm.turn.complete",
                    self.context,
                    user_message,
                    content,
                )
                yield RunCompletedEvent(content=content)
                return

            # 有工具调用：收起 assistant 消息
            tool_calls = []
            for idx in sorted(tool_call_accum):
                entry = tool_call_accum[idx]
                tool_calls.append({
                    "id": entry["id"],
                    "type": "function",
                    "function": {
                        "name": entry["name"],
                        "arguments": call_args_accum.get(idx, ""),
                    },
                })

            messages.append({
                "role": "assistant",
                "content": content or None,
                "tool_calls": tool_calls,
            })

            if any(self._quota_tools.get(tc["function"]["name"]) for tc in tool_calls):
                quota_rounds += 1

            # 逐个执行工具：emit started → 执行 → emit completed（COT 由 streaming.py 渲染）
            for tc in tool_calls:
                name = tc["function"]["name"]
                arguments = tc["function"]["arguments"]
                yield ToolCallStartedEvent(tool=_ToolLike(name, _try_parse_args(arguments)))
                result_str, is_error = self._execute_tool(name, arguments, session_id)
                yield ToolCallCompletedEvent(
                    tool=_ToolLike(name, _try_parse_args(arguments), result_str, is_error)
                )

                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "name": name,
                    "content": result_str,
                })

            # 回填后继续循环（再调 LLM）
            continue

    def _inject_visible_calls(self, messages: list[dict]):
        """把 agent_visible 确定性调用注入为 tool_call/tool_result 消息（temporary）。"""
        for call in self._agent_visible_calls:
            tool_call_id = call.get("tool_call_id") or f"call_{id(call)}"
            name = call.get("name", "")
            params = call.get("params") or {}
            result = call.get("result") or {}
            data = result.get("data")
            error = result.get("error", "")

            messages.append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": tool_call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(params, ensure_ascii=False)},
                }],
            })
            result_content = json.dumps(data, ensure_ascii=False) if data is not None else ""
            if error:
                result_content = f"{result_content}\n[error] {error}".strip()
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call_id,
                "name": name,
                "content": result_content,
            })


def _try_parse_args(arguments: str) -> dict:
    try:
        return json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        return {"_raw": arguments}


class _ToolLike:
    """与 agno tool 对象兼容的轻量结构，供 streaming.py 读 tool_name/tool_args/result/is_error。"""

    __slots__ = ("tool_name", "tool_args", "result", "is_error")

    def __init__(self, name: str, args: dict, result: str | None = None, is_error: bool = False):
        self.tool_name = name
        self.tool_args = args
        self.result = result
        self.is_error = is_error


# ═══════════════════════════════════════════════════════
# 工厂接口（与旧引擎一致）
# ═══════════════════════════════════════════════════════

def create_agent(
    llm: LLMConfig | None = None,
    agent_config: ConfigAgentConfig | None = None,
    debug_mode: bool | None = None,
    reasoning: bool | None = None,
    reasoning_effort: str | None = None,
    stream: bool = True,
    context: AgentContext | None = None,
    add_history_to_messages: bool = True,
    num_history_responses: int = 10,
    agent_visible_calls: list | None = None,
    engine_type: str | None = None,
    callback_turn: bool = False,
    hooks: Any = None,
) -> LLMAgent:
    """创建自研引擎 Agent 实例（skill 与工具由扩展提供）。"""
    llm_config = llm or LLMConfig()
    agent_cfg = agent_config or ConfigAgentConfig()

    provider, resolved_model_id, resolved_api_key, resolved_base_url = resolve_model(llm_config)
    resolved_reasoning = resolve_reasoning(resolved_model_id, reasoning)

    return LLMAgent(
        model=resolved_model_id,
        api_key=resolved_api_key,
        base_url=resolved_base_url,
        name=agent_cfg.name or "Assistant",
        description=agent_cfg.description,
        instructions=agent_cfg.instructions,
        reasoning=resolved_reasoning,
        reasoning_effort=reasoning_effort if reasoning_effort is not None else llm_config.reasoning_effort,
        agent_visible_calls=agent_visible_calls,
        context=context,
        stream=stream,
        num_history_responses=num_history_responses,
        max_tool_steps=agent_cfg.max_tool_steps,
        callback_turn=callback_turn,
        hooks=hooks,
    )
