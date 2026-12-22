"""Only a selected root JSON string is eligible for tentative display."""
import json
from contextvars import ContextVar
from time import monotonic

routing_text_sink=ContextVar("routing_text_sink",default=None)
from app.domain.agent_contracts import AgentStop


def string_field_prefix(raw,field):
    decoder=json.JSONDecoder();pos=0
    def space(i):
        while i<len(raw) and raw[i].isspace():i+=1
        return i
    pos=space(pos)
    if pos>=len(raw) or raw[pos]!='{':return ''
    pos+=1
    while True:
        pos=space(pos)
        try:key,end=decoder.raw_decode(raw,pos)
        except ValueError:return ''
        if not isinstance(key,str):return ''
        pos=space(end)
        if pos>=len(raw) or raw[pos]!=':':return ''
        pos=space(pos+1)
        if key==field:
            if pos>=len(raw) or raw[pos]!='"':return ''
            start=pos;pos+=1;last=pos
            while pos<len(raw):
                char=raw[pos]
                if char=='"':last=pos;break
                if char=='\\':
                    if pos+1>=len(raw):break
                    if raw[pos+1]=='u':
                        if pos+6>len(raw):break
                        pos+=6
                    else:pos+=2
                else:pos+=1
                last=pos
            try:value=json.loads(raw[start:last]+'"')
            except ValueError:return ''
            # A high surrogate may arrive before its low surrogate.
            if value and 0xD800<=ord(value[-1])<=0xDBFF:value=value[:-1]
            if any(0xD800<=ord(c)<=0xDFFF for c in value):return ''
            return value
        try:_,pos=decoder.raw_decode(raw,pos)
        except ValueError:return ''
        pos=space(pos)
        if pos>=len(raw) or raw[pos]!=',':return ''
        pos+=1


async def read_provider_stream(client,url,headers,wire,*,on_text=None,field=None,on_commentary=None,max_response_chars=None):
    message = {'role': 'assistant', 'content': '', 'reasoning_content': ''}
    calls, result, finish, done = {}, {}, None, False
    emitted='';last_emit=monotonic();commentary_emitted='' 
    async with client.stream('POST', url, content=wire, headers=headers) as response:
        if response.status_code != 200:
            raise AgentStop(f'MODEL_HTTP_{response.status_code}')
        received_chars=0
        async for line in response.aiter_lines():
            received_chars+=len(line)+1
            if max_response_chars is not None and received_chars>max_response_chars:
                raise AgentStop('MODEL_RESPONSE_INVALID')
            if not line.startswith('data:'):continue
            data = line[5:].strip()
            if data == '[DONE]':
                done = True
                break
            try:
                chunk = json.loads(data)
                if not isinstance(chunk, dict) or 'error' in chunk:raise ValueError()
                if chunk.get('usage') is not None:result['usage'] = chunk['usage']
                for key in ('id', 'model'):
                    if key in chunk:result[key] = chunk[key]
                choices = chunk.get('choices', [])
                if not choices:continue
                if len(choices) != 1 or choices[0].get('index', 0) != 0:raise ValueError()
                choice = choices[0]
                delta = choice.get('delta', {})
                for key in ('content', 'reasoning_content'):
                    value = delta.get(key)
                    if value is not None:
                        if not isinstance(value, str):raise ValueError()
                        message[key] += value
                for call in delta.get('tool_calls', []):
                    index = call['index']
                    if type(index) is not int or not 0 <= index < 40:raise ValueError()
                    target = calls.setdefault(index, {'id': '', 'type': 'function',
                        'function': {'name': '', 'arguments': ''}})
                    if 'id' in call:target['id'] += call['id']
                    if call.get('type', 'function') != 'function':raise ValueError()
                    for key in ('name', 'arguments'):
                        value = call.get('function', {}).get(key, '')
                        if not isinstance(value, str):raise ValueError()
                        target['function'][key] += value
                if choice.get('finish_reason') is not None:finish = choice['finish_reason']
                if on_commentary:
                    note=message['content'].strip()
                    if (note and len(note)<=500 and not note.startswith(('{','[','```'))
                        and not any(word in note for word in ('政策假设','政策参考','条件性参考','Harness','fencing'))
                        and note!=commentary_emitted and (len(note)-len(commentary_emitted)>=24 or choice.get('finish_reason'))):
                        await on_commentary(note)
                        commentary_emitted=note
                if on_text and not calls:
                    prefix=string_field_prefix(message['content'],field)[:(6000 if field=='answer' else 32000)]
                    if prefix.startswith(emitted) and len(prefix)>len(emitted) and (len(prefix)-len(emitted)>=24 or monotonic()-last_emit>=.08 or finish):
                        await on_text(prefix[len(emitted):])
                        emitted=prefix;last_emit=monotonic()
            except (ValueError, TypeError, KeyError, AttributeError):
                raise AgentStop('MODEL_RESPONSE_INVALID') from None
    if not done or finish is None:raise AgentStop('MODEL_RESPONSE_INVALID')
    if on_text and not calls:
        prefix=string_field_prefix(message['content'],field)[:(6000 if field=='answer' else 32000)]
        if prefix.startswith(emitted) and len(prefix)>len(emitted):await on_text(prefix[len(emitted):])
    if calls:message['tool_calls'] = [calls[index] for index in sorted(calls)]
    result['choices'] = [{'index': 0, 'finish_reason': finish, 'message': message}]
    return result

