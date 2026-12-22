"""Application facade over transactional, user-scoped M2 persistence."""


class UserStateService:
    def __init__(self, repository): self.repository = repository

    async def bind_identity(self, principal): return await self.repository.bind_identity(principal)
    async def create_conversation(self, uid, title=None): return await self.repository.create_conversation(uid,title)
    async def list_conversations(self, uid, *, state="active"): return await self.repository.list_conversations(uid,state=state)
    async def get_conversation(self, uid, cid): return await self.repository.get_conversation(uid,cid)
    async def add_message(self, uid, cid, data): return await self.repository.add_message(uid,cid,data)
    async def list_messages(self, uid, cid): return await self.repository.list_messages(uid,cid)
    async def put_preference(self, uid, key, data): return await self.repository.put_preference(uid,key,data)
    async def list_preferences(self, uid): return await self.repository.list_preferences(uid)
    async def create_requirement(self, uid, data, *, idempotency_key=None): return await self.repository.create_requirement(uid,data,idempotency_key=idempotency_key)
    async def revise_requirement(self, uid, rid, data, *, idempotency_key=None): return await self.repository.revise_requirement(uid,rid,data,idempotency_key=idempotency_key)
    async def get_requirement(self, uid, rid): return await self.repository.get_requirement(uid,rid)
    async def create_build(self, uid, data): return await self.repository.create_build(uid,data)
    async def get_build(self, uid, bid): return await self.repository.get_build(uid,bid)
    async def get_version(self, uid, version_id): return await self.repository.get_version(uid,version_id)
    async def compare_versions(self, uid, bid, left, right): return await self.repository.compare_versions(uid,bid,left,right)
    async def compare_task_versions(self, uid, left, right): return await self.repository.compare_versions(uid,None,left,right)
    async def set_current_version(self, uid, bid, data): return await self.repository.set_current_version(uid,bid,data)
