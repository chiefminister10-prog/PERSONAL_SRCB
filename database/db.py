import motor.motor_asyncio
from config import DB_NAME, DB_URI

class Database:
    
    def __init__(self, uri, database_name):
        self._client = motor.motor_asyncio.AsyncIOMotorClient(uri)
        self.db = self._client[database_name]
        self.col = self.db.users
        self.af_col = self.db.autoforward

    def new_user(self, id, name):
        return dict(
            id = id,
            name = name,
            session = None,
        )
    
    async def add_user(self, id, name):
        user = self.new_user(id, name)
        await self.col.insert_one(user)
    
    async def is_user_exist(self, id):
        user = await self.col.find_one({'id':int(id)})
        return bool(user)
    
    async def total_users_count(self):
        count = await self.col.count_documents({})
        return count

    async def get_all_users(self):
        return self.col.find({})

    async def delete_user(self, user_id):
        await self.col.delete_many({'id': int(user_id)})

    async def set_session(self, id, session):
        await self.col.update_one({'id': int(id)}, {'$set': {'session': session}})

    async def get_session(self, id):
        user = await self.col.find_one({'id': int(id)})
        if not user:
            return None
        return user.get('session')

    # ---- auto-forward (ek config per user) ----

    async def set_autoforward(self, user_id, config):
        await self.af_col.update_one(
            {'user_id': int(user_id)},
            {'$set': config},
            upsert=True,
        )

    async def get_autoforward(self, user_id):
        return await self.af_col.find_one({'user_id': int(user_id)})

    async def delete_autoforward(self, user_id):
        await self.af_col.delete_many({'user_id': int(user_id)})

    async def get_all_autoforwards(self):
        return await self.af_col.find({}).to_list(length=None)

    async def update_autoforward_last(self, user_id, last_id):
        await self.af_col.update_one(
            {'user_id': int(user_id)},
            {'$set': {'last_id': int(last_id)}},
        )

    async def update_autoforward_fields(self, user_id, fields):
        await self.af_col.update_one(
            {'user_id': int(user_id)},
            {'$set': fields},
        )

    async def set_autoforward_enabled(self, user_id, enabled):
        await self.af_col.update_one(
            {'user_id': int(user_id)},
            {'$set': {'enabled': bool(enabled)}},
        )

db = Database(DB_URI, DB_NAME)
