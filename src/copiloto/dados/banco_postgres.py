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
    """Implementa o contrato `Banco` com os dados fictícios guardados no Postgres. Cada atendente ganha a própria cópia
    de um cliente do arquivo na primeira busca; o que muda depois (cliente criado, cartão bloqueado) vale para todos os
    processos e sobrevive a reinícios. Sem isso, o cartão bloqueado num worker continuaria ativo na API.

    shortcut: chamadas síncronas, que seguram o event loop por alguns milissegundos (as ferramentas do agente já rodam
    numa thread); trocar por psycopg assíncrono se a latência aparecer.
    """

    def __init__(self, pool: ConnectionPool, semente: BancoEmMemoria, tabela: str = "banco_clientes") -> None:
        self._pool = pool
        self._semente = semente  # os clientes do arquivo: as cópias dos atendentes e o perfil de um cliente novo
        self._tabela = sql.Identifier(tabela)
        with pool.connection() as conexao:
            conexao.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {} (id text PRIMARY KEY, ordem bigserial, dados jsonb NOT NULL)"
                ).format(self._tabela)
            )

    def listar_clientes(self, atendente_id: str) -> list[Cliente]:
        # shortcut: varre a tabela; com muitos atendentes, criar um índice em split_part(id, '@', 2)
        with self._pool.connection() as conexao:
            linhas = conexao.execute(
                sql.SQL("SELECT dados FROM {} WHERE split_part(id, '@', 2) = %s ORDER BY ordem").format(self._tabela),
                (atendente_id,),
            ).fetchall()
        return self._semente.com_os_padrao(atendente_id, [_cliente(dados) for (dados,) in linhas])

    def buscar_cliente(self, cliente_id: str) -> Cliente:
        consulta = sql.SQL("SELECT dados FROM {} WHERE id = %s").format(self._tabela)
        with self._pool.connection() as conexao:
            linha = conexao.execute(consulta, (cliente_id,)).fetchone()
            if linha is None and (copia := self._semente.copia_do_padrao(cliente_id)):
                # API e worker podem criar a mesma cópia juntos: fica a primeira, e os dois leem ela
                self._inserir(conexao, copia, se_existir=sql.SQL("DO NOTHING"))
                linha = conexao.execute(consulta, (cliente_id,)).fetchone()
        if linha is None:
            raise ClienteNaoEncontrado(cliente_id)
        return _cliente(linha[0])

    def criar_cliente(self, nome: str, segmento: str, atendente_id: str) -> Cliente:
        cliente = self._semente.novo_cliente(nome, segmento, atendente_id)
        with self._pool.connection() as conexao:
            self._inserir(conexao, cliente, se_existir=sql.SQL("DO NOTHING"))
        return cliente

    def renomear_cliente(self, cliente_id: str, nome: str) -> Cliente:
        # só o nome muda, num UPDATE: um cartão bloqueado ao mesmo tempo num worker não volta atrás
        consulta = sql.SQL(
            "UPDATE {} SET dados = dados || jsonb_build_object('nome', %s::text) WHERE id = %s RETURNING dados"
        )
        with self._pool.connection() as conexao:
            linha = conexao.execute(consulta.format(self._tabela), (nome, cliente_id)).fetchone()
        if linha is None:
            raise ClienteNaoEncontrado(cliente_id)
        return _cliente(linha[0])

    def excluir_cliente(self, cliente_id: str) -> None:
        with self._pool.connection() as conexao:
            conexao.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(self._tabela), (cliente_id,))

    def foi_criado(self, cliente_id: str) -> bool:
        return self._semente.foi_criado(cliente_id)

    def bloquear_cartao(self, cliente_id: str, final: str) -> Cartao:
        self.buscar_cliente(cliente_id)  # cria a cópia do atendente, se for o primeiro uso dela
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
