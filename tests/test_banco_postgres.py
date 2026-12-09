"""O banco fictício no Postgres, visto por dois processos. Roda só com DATABASE_URL (o Postgres do docker compose)."""

import os
from uuid import uuid4

import pytest
from psycopg_pool import ConnectionPool

from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dados.banco_postgres import BancoPostgres
from copiloto.dominio import ClienteNaoEncontrado, no_escopo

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


def test_cada_atendente_ganha_a_sua_copia_e_api_e_worker_veem_o_mesmo_estado(pool, tabela):
    api = BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela)
    worker = BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela)  # outro processo, mesma tabela
    ana_a, ana_b = no_escopo("c-001", "visitante-a"), no_escopo("c-001", "visitante-b")
    assert [c.id for c in api.listar_clientes("visitante-a")] == [ana_a, "c-002@visitante-a", "c-003@visitante-a"]

    assert api.buscar_cliente(ana_a).nome == "Ana Souza"  # a API cria a cópia ao abrir o atendimento
    worker.bloquear_cartao(ana_a, "1937")  # e a ferramenta, no worker, muda a mesma cópia
    assert api.buscar_cliente(ana_a).cartao("1937").status == "bloqueado"
    assert api.listar_clientes("visitante-a")[0].cartao("1937").status == "bloqueado"
    assert worker.buscar_cliente(ana_b).cartao("1937").status == "ativo"  # a Ana de outro atendente é outra
    with pytest.raises(ClienteNaoEncontrado):
        api.buscar_cliente(no_escopo(ana_a, "visitante-b"))  # o id de A, no escopo de B, não vira cópia

    novo = api.criar_cliente("Diego Teste", "Varejo", "visitante-a")
    assert worker.buscar_cliente(novo.id).nome == "Diego Teste"
    assert [c.id for c in worker.listar_clientes("visitante-a")][-1] == novo.id
    assert novo.id not in [c.id for c in worker.listar_clientes("visitante-b")]
    assert (api.foi_criado(ana_a), api.foi_criado(novo.id)) == (False, True)

    worker.bloquear_cartao(novo.id, novo.cartoes[0].final)
    assert api.renomear_cliente(novo.id, "Diego Souza").nome == "Diego Souza"
    renomeado = worker.buscar_cliente(novo.id)
    assert (renomeado.nome, renomeado.cartoes[0].status) == ("Diego Souza", "bloqueado")  # o resto não volta atrás
    api.excluir_cliente(novo.id)
    assert novo.id not in [c.id for c in worker.listar_clientes("visitante-a")]
    with pytest.raises(ClienteNaoEncontrado):
        worker.renomear_cliente(novo.id, "Diego Souza")

    # subir de novo não volta a cópia ao que está no arquivo
    assert BancoPostgres(pool, BancoEmMemoria.do_arquivo(), tabela).buscar_cliente(ana_a).cartao("1937").status == (
        "bloqueado"
    )
