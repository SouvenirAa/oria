from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import load_settings


def create_engine(database_url: str | None = None) -> AsyncEngine:
    url = database_url if database_url is not None else load_settings().database_url.get_secret_value()
    return create_async_engine(url, pool_pre_ping=True, connect_args={"timeout": 5})
