"""Durable cancellation of an input before or during synchronous routing."""
import asyncio
import sqlalchemy as sa
from app.domain.state_contracts import canonical_hash


def cancellation_key(conversation_id, client_message_id):
    return canonical_hash([str(conversation_id), client_message_id])


async def cancelled_on(connection, user_id, conversation_id, client_message_id):
    # The operation remains authoritative even after the seven-day retry cache
    # expires. A cancelled message must never become executable after cache GC.
    return bool(await connection.scalar(sa.text('''SELECT 1 FROM operations
        WHERE user_id=:uid AND conversation_id=:cid AND operation_type='turn.cancel'
        AND state='completed' AND input_payload->>'client_message_id'=:message LIMIT 1'''),
        {'uid':user_id,'cid':conversation_id,'message':client_message_id}))


async def until_cancelled(work, is_cancelled, interval=.25):
    """Cancel the provider coroutine too; a fetch abort alone is insufficient."""
    task=asyncio.create_task(work)
    try:
        while not task.done():
            if await is_cancelled():
                return None
            await asyncio.wait({task},timeout=interval)
        return await task
    finally:
        if not task.done():task.cancel()
        await asyncio.gather(task,return_exceptions=True)
