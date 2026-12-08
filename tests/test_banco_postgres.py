"""O banco fictício no Postgres, visto por dois processos. Roda só com DATABASE_URL (o Postgres do docker compose)."""

import os
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool

from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dados.banco_postgres import BancoPostgres

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="sem DATABASE_URL")


@pytest.fixture
def pool():
    with ConnectionPool(os.environ["DATABASE_URL"], min_size=1, max_size=2, kwargs={"autocommit": True}) as p:
        yield p


@pytest.fixture
def tabela(pool):
    nome = f"banco_clientes_teste_{uuid4().hex[:8]}"
    yield nome
    with pool.connection() as conexao:
        conexao.execute(f"DROP TABLE IF EXISTS {nome}")


def test_api_e_worker_veem_o_mesmo_cliente_e_o_mesmo_bloqueio(pool, tabela):
    api = BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela)
    worker = BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela)  # outro processo, mesma tabela
    assert [c.id for c in api.listar_clientes()] == [c.id for c in BancoEmMemoria.do_arquivo().listar_clientes()]

    novo = api.criar_cliente("Diego Teste", "Varejo")
    assert worker.buscar_cliente(novo.id).nome == "Diego Teste"

    worker.bloquear_cartao("c-001", "1937")
    assert api.buscar_cliente("c-001").cartao("1937").status == "bloqueado"
    # subir de novo não volta os clientes do arquivo por cima do que mudou
    assert BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela).buscar_cliente("c-001").cartao("1937").status == (
        "bloqueado"
    )
