"""Onde ficam a memória curta (checkpointer, por atendimento) e a longa (store, entre atendimentos)."""

import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg import AsyncConnection

log = logging.getLogger(__name__)

# a API e o worker sobem juntos: só um troca a tabela de vetores e reindexa, o outro espera
TRAVA_DO_INDICE = 4_127_301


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
        async with await AsyncConnection.connect(database_url, autocommit=True) as conexao:
            await conexao.execute("SELECT pg_advisory_lock(%s)", (TRAVA_DO_INDICE,))
            pendentes = await soltar_vetores_de_outra_dimensao(conexao, dimensoes)
            await store.setup()
            await reindexar(store, pendentes)
            # a trava sai com a conexão
        yield checkpointer, store


async def soltar_vetores_de_outra_dimensao(conexao: AsyncConnection, dimensoes: int) -> list[tuple[str, str, str]]:
    """Trocar o modelo de embeddings muda a dimensão dos vetores, e a tabela do store não converte a coluna sozinha.

    Se a coluna tem outra dimensão, apaga a tabela de vetores e o registro das migrações dela, para o `setup` do store
    recriá-la. Devolve o que estava indexado (namespace, chave e campo), para indexar de novo; vazio se nada mudou.
    """
    coluna = await (
        await conexao.execute(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = to_regclass('store_vectors') AND attname = 'embedding'"
        )
    ).fetchone()
    if coluna is None or coluna[0].endswith(f"({dimensoes})"):
        return []
    indexados = await (await conexao.execute("SELECT DISTINCT prefix, key, field_name FROM store_vectors")).fetchall()
    async with conexao.transaction():
        await conexao.execute("DROP TABLE store_vectors")
        await conexao.execute("DELETE FROM vector_migrations")
    log.warning(
        "Embeddings mudaram de %s para %d dimensões: reindexando %d campos.", coluna[0], dimensoes, len(indexados)
    )
    return indexados


async def reindexar(store: BaseStore, indexados: list[tuple[str, str, str]]) -> None:
    """Grava de novo cada item com os mesmos campos indexados: o store gera os vetores com o modelo atual."""
    campos: dict[tuple[str, str], list[str]] = defaultdict(list)
    for prefixo, chave, campo in indexados:
        campos[(prefixo, chave)].append(campo)
    for (prefixo, chave), nomes in campos.items():
        namespace = tuple(prefixo.split("."))
        if item := await store.aget(namespace, chave):
            # "$" é o item inteiro, o padrão do store; passado como campo, ele não gera vetor
            await store.aput(namespace, chave, item.value, index=None if "$" in nomes else nomes)
