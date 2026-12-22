"""Single-attempt DeepSeek protocol adapter; hidden thinking stays in live SDK memory.

The injected meter is the durable accounting boundary, not AgentScope ChatUsage.
Neither this module nor the SDK is allowed to retry a physical request.
"""
import asyncio
from copy import deepcopy
import hashlib
import inspect
import json
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from agentscope.formatter import DeepSeekChatFormatter
from agentscope.message import TextBlock, ThinkingBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse

from app.config import Settings
from app.domain.agent_contracts import AgentStop
from app.infrastructure.react.custom_endpoint import CustomEndpointTransport
from app.infrastructure.react.meter import DEEPSEEK_CHAT_ENDPOINTS, DEEPSEEK_CHAT_MODELS, chat_provider
from app.infrastructure.react.observability import tracer


class ModelMeter(Protocol):
    async def before_call(self, payload: dict) -> Any: ...
    async def after_call(self, ref: Any, raw_response: dict | None,
                         errorcode: str | None = None) -> None: ...


def _wire_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _public(value):
    """No hidden reasoning enters either durable callback or ChatResponse metadata."""
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items()
                if key not in {'reasoning_content', 'thinking', 'reasoning'}}
    if isinstance(value, list):
        return [_public(item) for item in value]
    return value


class DeepSeekMeteredModel(ChatModelBase):
    """Real AgentScope model with HTTPX and an explicit no-retry policy.

    ``validate_payload`` sees the exact complete provider request in memory,
    including live reasoning, before reservation or network I/O. It may raise
    AgentStop. The meter sees a reasoning-free copy plus ``_oria_meter`` with
    the exact request hash and conservative UTF8-byte input bound. That field
    is never sent to DeepSeek. Unknown usage remains absent/None, never zero.
    """

    def __init__(self, settings: Settings, *, meter: ModelMeter,
                 transport: httpx.AsyncBaseTransport | None = None,
                 validate_payload=None, context_size: int | None = None, stream_api: bool = False):
        if not settings.chat_api_key or not settings.chat_model:
            raise AgentStop('MODEL_NOT_CONFIGURED')
        if settings.chat_max_retries != 0:
            raise AgentStop('MODEL_RETRIES_FORBIDDEN')
        base = urlsplit(settings.chat_base_url)
        if (base.scheme != 'https' or not base.hostname or base.username or base.password
                or base.query or base.fragment):
            raise AgentStop('MODEL_ENDPOINT_INVALID')
        if context_size is None and settings._custom_chat_window is not None:
            context_size = settings._custom_chat_window
        if context_size is None and settings.chat_base_url.rstrip('/') in DEEPSEEK_CHAT_ENDPOINTS and settings.chat_model in DEEPSEEK_CHAT_MODELS:
            context_size = 1_000_000
        if type(context_size) is not int or context_size <= 0:
            raise AgentStop('CONTEXT_PROFILE_UNVERIFIED')
        super().__init__(None, settings.chat_model, ChatModelBase.Parameters(),
                         stream=False, max_retries=0, context_size=context_size)
        self.formatter = DeepSeekChatFormatter()
        self._settings, self._meter = settings, meter
        self._validate_payload = validate_payload
        self._stream_api = stream_api or settings._custom_chat_own_key
        self._url = settings.chat_base_url.rstrip('/') + '/chat/completions'
        self._client = httpx.AsyncClient(
            transport=transport or (CustomEndpointTransport() if settings._custom_chat_own_key
                                    else httpx.AsyncHTTPTransport(retries=0)),
            trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(settings.chat_request_timeout_seconds,
                                  connect=settings.chat_connect_timeout_seconds))

    @classmethod
    def from_settings(cls, settings, **kwargs):
        return cls(settings, **kwargs)

    async def aclose(self):
        await self._client.aclose()

    async def _call_api(self, model, messages, tools=None, tool_choice=None, **kwargs):
        with tracer().start_as_current_span('oria.model.main',attributes={'gen_ai.request.model':self.model,
            'gen_ai.provider.name':chat_provider(self._settings),'langfuse.observation.type':'span'},
            record_exception=False, set_status_on_exception=False):
            return await self._perform_call(model,messages,tools,tool_choice,**kwargs)

    async def _perform_call(self, model, messages, tools=None, tool_choice=None, **kwargs):
        # Never let SDK per-call kwargs override credentials, defaults or budgets.
        if kwargs or model != self.model or tool_choice not in (None, 'auto'):
            raise AgentStop('MODEL_OVERRIDE_FORBIDDEN')
        formatted = await self.formatter.format(messages)
        payload = {'model': self.model, 'messages': formatted, 'stream': False}
        if self._stream_api:
            payload.update(stream=True, stream_options={'include_usage': True})
        if tools:
            payload['tools'] = deepcopy(tools)
        settings = self._settings
        if settings.chat_temperature != 'default':
            payload['temperature'] = settings.chat_temperature
        if settings.chat_max_output_tokens != 'default':
            payload['max_tokens'] = settings.chat_max_output_tokens
        if settings.chat_thinking != 'default':
            payload['thinking'] = {'type': settings.chat_thinking}
        if self._validate_payload:
            validated = self._validate_payload(deepcopy(payload))
            if inspect.isawaitable(validated):
                await validated
        wire = _wire_bytes(payload)
        metered_payload = _public(payload)
        metered_payload['_oria_meter'] = {
            'request_hash': hashlib.sha256(wire).hexdigest(),
            'input_upper_bound': len(wire) + 256 * (len(formatted) + len(tools or []) + 1),
            'count_kind': 'conservative_upper_bound',
        }
        ref = await self._meter.before_call(metered_payload)
        raw, errorcode = None, None
        try:
            total_timeout=ref.get('dependency_timeout_seconds',settings.chat_request_timeout_seconds) if isinstance(ref,dict) else settings.chat_request_timeout_seconds
            async with asyncio.timeout(total_timeout):
                if self._stream_api:
                    raw = await self._read_stream(wire)
                else:
                    response = await self._client.post(self._url,
                        headers={'Authorization': 'Bearer ' + settings.chat_api_key.get_secret_value(),
                                 'Content-Type': 'application/json'}, content=wire)
                    try:
                        raw = response.json()
                    except (ValueError, UnicodeError):
                        raw = None
                    if response.status_code != 200:
                        raise AgentStop(f'MODEL_HTTP_{response.status_code}')
            if not isinstance(raw, dict):
                raw = None
                raise AgentStop('MODEL_RESPONSE_INVALID')
            parsed = self._parse(raw)
        except asyncio.CancelledError:
            errorcode = 'CANCELLED'
            raise
        except httpx.TimeoutException:
            errorcode = 'MODEL_TIMEOUT'
            raise AgentStop(errorcode) from None
        except TimeoutError:
            errorcode = ('DEADLINE_EXCEEDED' if isinstance(ref,dict)
                         and ref.get('dependency_deadline_limited') else 'MODEL_TIMEOUT')
            raise AgentStop(errorcode) from None
        except httpx.RequestError:
            errorcode = 'MODEL_TRANSPORT_ERROR'
            raise AgentStop(errorcode) from None
        except AgentStop as stop:
            errorcode = stop.code
            raise
        finally:
            # Complete the one accounting record even after timeout/cancellation.
            # The provider may have charged an interrupted request; usage is unknown.
            await asyncio.shield(self._meter.after_call(ref, _public(raw), errorcode=errorcode))
        return parsed

    async def _read_stream(self, wire):
        from app.infrastructure.react.public_stream import read_provider_stream
        return await read_provider_stream(self._client,self._url,{
            'Authorization':'Bearer '+self._settings.chat_api_key.get_secret_value(),
            'Content-Type':'application/json'},wire,
            on_text=getattr(self,'public_text_callback',None),field='answer',
            on_commentary=getattr(self,'public_commentary_callback',None))

    @staticmethod
    def _parse(raw):
        try:
            choices = raw['choices']
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError()
            choice = choices[0]
            if choice.get('finish_reason') == 'length':
                raise AgentStop('MODEL_OUTPUT_LIMIT')
            if choice.get('finish_reason') not in {'stop', 'tool_calls'}:
                raise ValueError()
            message = choice['message']
            if message.get('role') != 'assistant':
                raise ValueError()
            content, reasoning = message.get('content'), message.get('reasoning_content')
            if content is not None and not isinstance(content, str):
                raise ValueError()
            if reasoning is not None and not isinstance(reasoning, str):
                raise ValueError()
            blocks = [ThinkingBlock(thinking=reasoning)] if reasoning else []
            if content:
                blocks.append(TextBlock(text=content))
            calls, ids = message.get('tool_calls', []), set()
            if not isinstance(calls, list):
                raise ValueError()
            for call in calls:
                identifier, function = call['id'], call['function']
                if (not isinstance(identifier, str) or not identifier or identifier in ids
                        or call.get('type') != 'function' or not isinstance(function['name'], str)
                        or not function['name'] or not isinstance(function['arguments'], str)):
                    raise ValueError()
                ids.add(identifier)
                blocks.append(ToolCallBlock(id=identifier, name=function['name'],
                                            input=function['arguments']))
            if bool(calls) != (choice['finish_reason'] == 'tool_calls') or (not content and not calls):
                raise ValueError()
            # ChatUsage has integer/default-zero fields, incompatible with unknown
            # raw usage. The durable meter alone owns provider usage interpretation.
            metadata = {'provider_finish_reason': choice['finish_reason'],
                        'raw_usage_present': 'usage' in raw,
                        'raw_usage': deepcopy(raw.get('usage'))}
            return ChatResponse(content=blocks, is_last=True, usage=None, metadata=metadata)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise AgentStop('MODEL_RESPONSE_INVALID') from None
