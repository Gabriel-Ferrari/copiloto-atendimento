"""Banco fictício em memória, carregado de um JSON."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from copiloto.dominio import Cartao, Cliente, ClienteNaoEncontrado, Transacao

ARQUIVO_PADRAO = Path(__file__).with_name("clientes.json")


class BancoEmMemoria:
    """Implementa o contrato `Banco` com dados fictícios.

    shortcut: as mudanças (bloqueio de cartão) somem ao reiniciar; trocar por um repositório real quando houver.
    """

    def __init__(self, clientes: list[Cliente]) -> None:
        self._clientes = {c.id: c for c in clientes}

    @classmethod
    def do_arquivo(cls, caminho: Path = ARQUIVO_PADRAO) -> "BancoEmMemoria":
        brutos = json.loads(caminho.read_text(encoding="utf-8"), parse_float=Decimal)
        return cls([_cliente(b) for b in brutos])

    def listar_clientes(self) -> list[Cliente]:
        return list(self._clientes.values())

    def buscar_cliente(self, cliente_id: str) -> Cliente:
        try:
            return self._clientes[cliente_id]
        except KeyError:
            raise ClienteNaoEncontrado(cliente_id) from None

    def bloquear_cartao(self, cliente_id: str, final: str) -> Cartao:
        cartao = self.buscar_cliente(cliente_id).cartao(final)
        if cartao is None:
            raise LookupError(f"O cartão final {final} não é do cliente {cliente_id}.")
        cartao.status = "bloqueado"
        return cartao


def _cliente(b: dict[str, Any]) -> Cliente:
    return Cliente(
        id=b["id"],
        nome=b["nome"],
        segmento=b["segmento"],
        saldo=Decimal(b["saldo"]),
        pacote=b["pacote"],
        limite_pix_diurno=Decimal(b["limite_pix_diurno"]),
        limite_pix_noturno=Decimal(b["limite_pix_noturno"]),
        cartoes=[Cartao(c["final"], c["tipo"], Decimal(c["limite"]), c.get("status", "ativo")) for c in b["cartoes"]],
        transacoes=[
            Transacao(
                t["id"],
                date.fromisoformat(t["data"]),
                t["descricao"],
                Decimal(t["valor"]),
                t["meio"],
                t.get("cartao_final"),
                t.get("contraparte"),
            )
            for t in b["transacoes"]
        ],
    )
