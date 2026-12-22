"""Validate and connect to user-configured public HTTPS model endpoints."""
import asyncio
import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

import httpx

from app.domain.agent_contracts import AgentStop
from app.infrastructure.react.public_stream import read_provider_stream


def canonical_chat_endpoint(value: str) -> str:
    try:
        parts = urlsplit(value)
        url = httpx.URL(value)
        host = url.raw_host.decode('ascii').lower()
        if (parts.scheme != 'https' or not parts.netloc or '@' in parts.netloc or
                parts.port not in (None, 443) or '?' in value or '#' in value or
                any(character.isspace() or ord(character) < 32 for character in value) or
                '\\' in value or len(host) > 253 or not re.fullmatch(
                    r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?',
                    host)):
            raise ValueError()
        return str(url.copy_with(host=host, port=None)).rstrip('/')
    except (ValueError, UnicodeError, httpx.InvalidURL):
        raise AgentStop('MODEL_ENDPOINT_INVALID') from None


class CustomEndpointTransport(httpx.AsyncBaseTransport):
    """Pin DNS results for each request and preserve the origin for HTTPS verification."""

    def __init__(self, transport=None):
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0, trust_env=False)

    async def handle_async_request(self, request):
        canonical_chat_endpoint(str(request.url))
        host = request.url.raw_host.decode('ascii')
        try:
            results = await asyncio.get_running_loop().getaddrinfo(
                host + '.', 443, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(ipaddress.ip_address(result[4][0]) for result in results))
        except (OSError, ValueError):
            raise httpx.ConnectError('Model address could not be resolved', request=request) from None
        if not addresses or any(
            not address.is_global or address.is_multicast or address.is_reserved
            or (address.version == 6 and (address not in ipaddress.IPv6Network('2000::/3')
                or address.sixtofour is not None or address.teredo is not None))
            for address in addresses
        ):
            raise AgentStop('MODEL_ENDPOINT_INVALID')
        pinned = httpx.Request(request.method, request.url.copy_with(host=str(addresses[0])),
            headers=request.headers, stream=request.stream,
            extensions={**request.extensions, 'sni_hostname':host})
        return await self.transport.handle_async_request(pinned)

    async def aclose(self):
        await self.transport.aclose()


async def list_gateway_models(base_url: str, api_key: str) -> list[str]:
    """Read the OpenAI-compatible catalog using the same endpoint checks as chat."""
    headers = {'Authorization': 'Bearer ' + api_key, 'Accept': 'application/json',
        'Accept-Encoding': 'identity'}
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(transport=CustomEndpointTransport(),
                trust_env=False, follow_redirects=False, timeout=httpx.Timeout(10, connect=5)) as client:
            async with client.stream('GET', base_url + '/models', headers=headers) as response:
                if response.status_code in (401, 403):
                    raise AgentStop('MODEL_CATALOG_AUTH_FAILED')
                if response.status_code in (404, 405, 501):
                    raise AgentStop('MODEL_CATALOG_UNSUPPORTED')
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > 1024 * 1024:
                        raise ValueError('catalog too large')
                    body.extend(chunk)
        payload = json.loads(body)
        if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
            raise ValueError('invalid catalog')
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise AgentStop('MODEL_CATALOG_FAILED') from None

    model_ids = set()
    for item in payload['data']:
        model_id = item.get('id') if isinstance(item, dict) else None
        if (isinstance(model_id, str) and 1 <= len(model_id) <= 150 and
                model_id == model_id.strip() and model_id.isprintable()):
            model_ids.add(model_id)
    return sorted(model_ids)


async def verify_custom_chat(base_url, api_key, model_id, thinking):
    """Probe the same streaming JSON and function-call protocol with synthetic input."""
    headers = {'Authorization':'Bearer ' + api_key, 'Content-Type':'application/json'}
    url = base_url + '/chat/completions'
    payload = {'model':model_id, 'stream':True, 'stream_options':{'include_usage':True},
        'max_tokens':128}
    if thinking == 'disabled':
        payload['thinking'] = {'type':'disabled'}
    function = {'name':'oria_connection_test','description':'Return the connectivity test marker',
        'parameters':{'type':'object','properties':{},'additionalProperties':False}}
    try:
        async with asyncio.timeout(30), httpx.AsyncClient(transport=CustomEndpointTransport(),
                trust_env=False, follow_redirects=False, timeout=httpx.Timeout(15, connect=5)) as client:
            async def probe(extra):
                return await read_provider_stream(client, url, headers,
                    json.dumps(payload | extra).encode(), max_response_chars=32768)
            result = await probe({'response_format':{'type':'json_object'}, 'messages':[
                {'role':'user','content':'Return exactly this JSON object: {"ok": true}'}]})
            choice = result['choices'][0]
            if choice['finish_reason'] != 'stop' or json.loads(choice['message']['content']) != {'ok':True}:
                raise ValueError()
            result = await probe({'tools':[{'type':'function','function':function}], 'messages':[
                {'role':'user','content':'Call the oria_connection_test function with empty arguments.'}]})
            choice = result['choices'][0]
            calls = choice['message']['tool_calls']
            if (choice['finish_reason'] != 'tool_calls' or len(calls) != 1 or
                    not calls[0]['id'] or calls[0]['function']['name'] != function['name'] or
                    json.loads(calls[0]['function']['arguments']) != {}):
                raise ValueError()
    except AgentStop as error:
        if error.code == 'MODEL_ENDPOINT_INVALID':
            raise
        raise AgentStop('MODEL_CONNECTION_FAILED') from None
    except (httpx.HTTPError, TimeoutError, IndexError, KeyError, TypeError, ValueError):
        raise AgentStop('MODEL_CONNECTION_FAILED') from None
