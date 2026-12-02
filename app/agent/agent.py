"""Agent loop: system prompt, LLM, tool calling and handoff."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm import LLMClient, LLMResponse, TokenUsage
from app.agent.prompt import build_owner_system_prompt, build_system_prompt
from app.agent.tools import (
    OWNER_TOOL_DEFINITIONS,
    TOOL_DEFINITIONS,
    ToolContext,
    execute_tool,
)
from app.core.config import Settings
from app.db.models import Conversation
from app.domain.business import BusinessConfig
from app.domain.calendar import CalendarGateway
from app.services.budget import ensure_budget, record_usage
from app.services.messages import load_history
from app.services.summary import maybe_update_summary

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class AgentResult:
    reply: str | None
    handoff_reason: str | None = None


class Agent:
    def __init__(self, *, llm: LLMClient, settings: Settings) -> None:
        self._llm = llm
        self._settings = settings

    async def run(
        self,
        *,
        session: AsyncSession,
        calendar: CalendarGateway | None,
        business: BusinessConfig,
        conversation: Conversation,
        wa_id: str,
        user_text: str,
        now: datetime | None = None,
        role: str = "customer",
    ) -> AgentResult:
        current_time = now or datetime.now(UTC)
        is_owner = role == "owner"
        if not is_owner:
            await maybe_update_summary(
                session,
                self._llm,
                self._settings,
                business,
                conversation,
                current_time,
            )
        history = await load_history(
            session,
            business_slug=business.slug,
            conversation_id=conversation.id,
            limit=self._settings.llm_history_messages,
        )
        system_prompt = (
            build_owner_system_prompt(business, current_time)
            if is_owner
            else build_system_prompt(business, conversation, current_time)
        )
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": system_prompt,
            }
        ]
        for item in history:
            messages.append({"role": item.role, "content": item.content})
        if not history or history[-1].content != user_text:
            messages.append({"role": "user", "content": user_text})

        context = ToolContext(
            session=session,
            calendar=calendar,
            business=business,
            conversation=conversation,
            wa_id=wa_id,
            now=current_time,
            role=role,
        )
        tools = OWNER_TOOL_DEFINITIONS if is_owner else TOOL_DEFINITIONS
        usage = TokenUsage()

        for _ in range(self._settings.llm_max_tool_rounds):
            await ensure_budget(
                session,
                self._settings,
                business_slug=business.slug,
                now=current_time,
            )
            response = await self._llm.complete(
                messages=messages,
                tools=tools,
            )
            usage = _add_usage(usage, response.usage)
            await record_usage(
                session,
                self._settings,
                business,
                conversation_id=conversation.id,
                usage=response.usage,
                now=current_time,
            )

            if not response.tool_calls:
                reply = (response.content or "").strip()
                _log_finished(business, usage)
                return AgentResult(reply=reply or None)

            messages.append(_assistant_tool_message(response))
            handoff_reason: str | None = None

            for call in response.tool_calls:
                result = await execute_tool(call.name, call.arguments, context)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
                if result.get("status") == "handoff_requested":
                    handoff_reason = str(result.get("reason") or "pedido do cliente")
                    break

            if handoff_reason is not None:
                _log_finished(business, usage, handoff=True)
                return AgentResult(reply=None, handoff_reason=handoff_reason)

        logger.warning(
            "agent_tool_round_limit",
            business_slug=business.slug,
            rounds=self._settings.llm_max_tool_rounds,
        )
        _log_finished(business, usage, handoff=True)
        return AgentResult(reply=None, handoff_reason="limite de ferramentas atingido")


def _assistant_tool_message(response: LLMResponse) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": response.content,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in response.tool_calls
        ],
    }


def _add_usage(total: TokenUsage, extra: TokenUsage) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=total.prompt_tokens + extra.prompt_tokens,
        completion_tokens=total.completion_tokens + extra.completion_tokens,
        total_tokens=total.total_tokens + extra.total_tokens,
    )


def _log_finished(business: BusinessConfig, usage: TokenUsage, *, handoff: bool = False) -> None:
    logger.info(
        "agent_finished",
        business_slug=business.slug,
        handoff=handoff,
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        total_tokens=usage.total_tokens,
    )
