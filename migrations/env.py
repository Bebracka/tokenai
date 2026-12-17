import asyncio

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from tokenai.config import settings
from tokenai.models import Base


def migrate(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url="postgresql+asyncpg://", target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    async def main():
        engine = create_async_engine(settings().database_url.get_secret_value(), hide_parameters=True)
        async with engine.connect() as conn:
            await conn.run_sync(migrate)
        await engine.dispose()

    asyncio.run(main())
