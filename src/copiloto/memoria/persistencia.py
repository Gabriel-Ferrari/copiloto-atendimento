"""Onde ficam a memória curta (checkpointer, por atendimento) e a longa (store, entre atendimentos)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres.aio import AsyncPostgresStore


@asynccontextmanager
async def abrir_persistencia(
    database_url: str | None, embeddings: Embeddings, dimensoes: int
) -> AsyncIterator[tuple[BaseCheckpointSaver, BaseStore]]:
    """Sem `database_url`, tudo em memória (bom para testar). Com ela, Postgres com pgvector."""
    indice = {"embed": embeddings, "dims": dimensoes}
    if not database_url:
        yield InMemorySaver(), InMemoryStore(index=indice)
        return
    # shortcut: uma conexão para cada um; com várias réplicas ou muita concorrência, usar AsyncConnectionPool
    async with (
        AsyncPostgresSaver.from_conn_string(database_url) as checkpointer,
        AsyncPostgresStore.from_conn_string(database_url, index=indice) as store,
    ):
        await checkpointer.setup()
        await store.setup()
        yield checkpointer, store
