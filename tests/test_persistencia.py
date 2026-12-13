"""A troca do modelo de embeddings no Postgres: a tabela de vetores muda de dimensão e o store reindexa o que estava
indexado. Roda só com DATABASE_URL (o Postgres do docker compose), num banco temporário."""

import os
import uuid

import pytest
from langchain_core.embeddings import Embeddings
from psycopg import connect
from psycopg.conninfo import make_conninfo

from copiloto.memoria.persistencia import abrir_persistencia

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="sem DATABASE_URL")

COLUNA = (
    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
    "WHERE attrelid = 'store_vectors'::regclass AND attname = 'embedding'"
)


class Letras(Embeddings):
    """Conta as primeiras letras do alfabeto: o mesmo texto vira vetores de tamanhos diferentes, como numa troca de
    modelo."""

    def __init__(self, dimensoes: int) -> None:
        self.dimensoes = dimensoes

    def embed_query(self, text: str) -> list[float]:
        return [float(text.lower().count(chr(ord("a") + i))) + 0.01 for i in range(self.dimensoes)]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


@pytest.fixture
def banco():
    url = os.environ["DATABASE_URL"]
    nome = f"copiloto_teste_{uuid.uuid4().hex[:8]}"
    with connect(url, autocommit=True) as conexao:
        conexao.execute(f'CREATE DATABASE "{nome}"')
    yield make_conninfo(url, dbname=nome)
    with connect(url, autocommit=True) as conexao:
        conexao.execute(f'DROP DATABASE "{nome}" WITH (FORCE)')


async def test_outra_dimensao_reindexa_so_o_que_estava_indexado(banco):
    async with abrir_persistencia(banco, Letras(4), 4) as (_, store):
        await store.aput(("conhecimento",), "pix", {"texto": "Pix agendado pode ser cancelado"}, index=["texto"])
        await store.aput(("clientes", "c-001", "memorias"), "f1", {"fato": "Mora em Curitiba"}, index=["fato"])
        await store.aput(("atendentes", "a-1", "feedback"), "r-1", {"acao": "aprovar"}, index=False)

    async with abrir_persistencia(banco, Letras(8), 8) as (_, store):
        [achado] = await store.asearch(("conhecimento",), query="cancelar o pix agendado")
        assert achado.key == "pix" and achado.score is not None
        assert (await store.aget(("atendentes", "a-1", "feedback"), "r-1")).value == {"acao": "aprovar"}

    with connect(banco) as conexao:
        assert conexao.execute(COLUNA).fetchone()[0] == "vector(8)"
        vetores = conexao.execute("SELECT prefix, field_name FROM store_vectors ORDER BY prefix").fetchall()
    assert vetores == [("clientes.c-001.memorias", "fato"), ("conhecimento", "texto")]


async def test_reindexacao_que_parou_no_meio_termina_na_proxima_partida(banco):
    """Na AWS, o modelo novo respondeu erro depois de a tabela ser refeita: a base ficou sem vetores e a busca, vazia."""

    class ForaDoAr(Letras):
        def embed_documents(self, texts):
            raise RuntimeError("Error 002")

    async with abrir_persistencia(banco, Letras(4), 4) as (_, store):
        await store.aput(("conhecimento",), "pix", {"texto": "Pix agendado"}, index=["texto"])
    with pytest.raises(RuntimeError):
        async with abrir_persistencia(banco, ForaDoAr(8), 8):
            pass

    async with abrir_persistencia(banco, Letras(8), 8) as (_, store):
        [achado] = await store.asearch(("conhecimento",), query="pix")
        assert achado.key == "pix"


async def test_mesma_dimensao_nao_mexe_nos_vetores(banco):
    async with abrir_persistencia(banco, Letras(4), 4) as (_, store):
        await store.aput(("conhecimento",), "pix", {"texto": "Pix agendado"}, index=["texto"])
    with connect(banco) as conexao:
        antes = conexao.execute("SELECT updated_at FROM store").fetchone()

    async with abrir_persistencia(banco, Letras(4), 4):
        pass

    with connect(banco) as conexao:
        assert conexao.execute("SELECT updated_at FROM store").fetchone() == antes
        assert conexao.execute(COLUNA).fetchone()[0] == "vector(4)"
