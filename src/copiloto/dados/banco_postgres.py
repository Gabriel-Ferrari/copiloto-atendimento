"""O banco fictício numa tabela do Postgres, para a API e os workers das filas verem os mesmos clientes e cartões."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any

from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from copiloto.dados.banco_em_memoria import BancoEmMemoria, _cliente
from copiloto.dominio import Banco, Cartao, Cliente, ClienteNaoEncontrado


class BancoPostgres:
    """Implementa o contrato `Banco` com os dados fictícios guardados no Postgres. Os clientes do arquivo entram na
    primeira vez; o que muda depois (cliente criado, cartão bloqueado) vale para todos os processos e sobrevive a
    reinícios. Sem isso, o cartão bloqueado num worker continuaria ativo na API.

    shortcut: chamadas síncronas, que seguram o event loop por alguns milissegundos (as ferramentas do agente já rodam
    numa thread); trocar por psycopg assíncrono se a latência aparecer.
    """

    def __init__(self, pool: ConnectionPool, semente: BancoEmMemoria, tabela: str = "banco_clientes") -> None:
        self._pool = pool
        self._semente = semente  # um cliente novo copia pacote, limites e cartões de um do mesmo segmento
        self._tabela = sql.Identifier(tabela)
        with pool.connection() as conexao:
            conexao.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {} (id text PRIMARY KEY, ordem bigserial, dados jsonb NOT NULL)"
                ).format(self._tabela)
            )
            for cliente in semente.listar_clientes():
                self._inserir(conexao, cliente, se_existir=sql.SQL("DO NOTHING"))

    def listar_clientes(self) -> list[Cliente]:
        with self._pool.connection() as conexao:
            linhas = conexao.execute(sql.SQL("SELECT dados FROM {} ORDER BY ordem").format(self._tabela)).fetchall()
        return [_cliente(dados) for (dados,) in linhas]

    def buscar_cliente(self, cliente_id: str) -> Cliente:
        with self._pool.connection() as conexao:
            linha = conexao.execute(
                sql.SQL("SELECT dados FROM {} WHERE id = %s").format(self._tabela), (cliente_id,)
            ).fetchone()
        if linha is None:
            raise ClienteNaoEncontrado(cliente_id)
        return _cliente(linha[0])

    def criar_cliente(self, nome: str, segmento: str) -> Cliente:
        cliente = self._semente.criar_cliente(nome, segmento)
        with self._pool.connection() as conexao:
            self._inserir(conexao, cliente, se_existir=sql.SQL("DO NOTHING"))
        return cliente

    def bloquear_cartao(self, cliente_id: str, final: str) -> Cartao:
        with self._pool.connection() as conexao, conexao.transaction():
            # FOR UPDATE: dois workers bloqueando cartões do mesmo cliente não sobrescrevem um ao outro
            linha = conexao.execute(
                sql.SQL("SELECT dados FROM {} WHERE id = %s FOR UPDATE").format(self._tabela), (cliente_id,)
            ).fetchone()
            if linha is None:
                raise ClienteNaoEncontrado(cliente_id)
            cliente = _cliente(linha[0])
            cartao = cliente.cartao(final)
            if cartao is None:
                raise LookupError(f"O cartão final {final} não é do cliente {cliente_id}.")
            cartao.status = "bloqueado"
            self._inserir(conexao, cliente, se_existir=sql.SQL("DO UPDATE SET dados = EXCLUDED.dados"))
        return cartao

    def _inserir(self, conexao: Any, cliente: Cliente, se_existir: sql.SQL) -> None:
        conexao.execute(
            sql.SQL("INSERT INTO {} (id, dados) VALUES (%s, %s) ON CONFLICT (id) {}").format(self._tabela, se_existir),
            (cliente.id, Jsonb(_bruto(cliente))),
        )


def _bruto(cliente: Cliente) -> dict[str, Any]:
    """O cliente no mesmo formato do arquivo de dados: Decimal e data viram texto, e `_cliente` lê de volta."""
    return json.loads(json.dumps(asdict(cliente), default=str))


@contextmanager
def abrir_banco(database_url: str | None) -> Iterator[Banco]:
    """Com Postgres, o banco fica numa tabela que a API e os workers dividem. Sem ele, em memória (bom para testar)."""
    semente = BancoEmMemoria.do_arquivo()
    if not database_url:
        yield semente
        return
    with ConnectionPool(database_url, min_size=1, max_size=4, kwargs={"autocommit": True}) as pool:
        yield BancoPostgres(pool, semente)
