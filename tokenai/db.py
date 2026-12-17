from contextlib import asynccontextmanager
from functools import lru_cache

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .config import settings


@lru_cache
def db_engine():
    return create_async_engine(
        settings().database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True
    )


@asynccontextmanager
async def transaction():
    async with async_sessionmaker(db_engine(), expire_on_commit=False).begin() as session:
        yield session
