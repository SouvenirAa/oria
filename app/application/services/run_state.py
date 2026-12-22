"""Application entry point; the trusted caller supplies the authenticated user ID."""
class RunStateService:
    """Explicit application facade over a trusted transactional repository port."""

    def __init__(self, store):
        self.store = store

    async def accept(self,user_id,conversation_id,revision_id,operation_type,idempotency_key,payload,base_build_version_id=None):
        return await self.store.accept(user_id,conversation_id,revision_id,operation_type,idempotency_key,payload,base_build_version_id)

    async def get_run(self,user_id,run_id):
        return await self.store.get_run(user_id,run_id)

    async def events(self,user_id,run_id,after=0,limit=200):
        return await self.store.events(user_id,run_id,after,limit)

    async def snapshot(self,user_id,run_id):
        return await self.store.snapshot(user_id,run_id)

    async def cancel(self,user_id,run_id):
        return await self.store.cancel(user_id,run_id)

    async def answer_clarification(self,user_id,run_id,clarification_id,expected_revision_id,source_message_id,idempotency_key,answer):
        return await self.store.answer_clarification(user_id,run_id,clarification_id,expected_revision_id,source_message_id,idempotency_key,answer)

    async def usage_summary(self,user_id,run_id):
        return await self.store.usage_summary(user_id,run_id)
