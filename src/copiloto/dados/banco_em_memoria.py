"""Banco fictício em memória, carregado de um JSON."""

import json
import random
from copy import deepcopy
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from copiloto.dominio import Cartao, Cliente, ClienteNaoEncontrado, SegmentoDesconhecido, Transacao, no_escopo

ARQUIVO_PADRAO = Path(__file__).with_name("clientes.json")


class BancoEmMemoria:
    """Implementa o contrato `Banco` com dados fictícios. Os clientes do arquivo ficam com o id do arquivo; um id no
    escopo de um atendente (`c-001@visitante-…`) ganha, na primeira busca, uma cópia intocada do cliente do arquivo.

    shortcut: as mudanças (bloqueio de cartão, cliente criado) somem ao reiniciar; trocar por um repositório real
    quando houver.
    """

    def __init__(self, clientes: list[Cliente]) -> None:
        self._padrao = {c.id: deepcopy(c) for c in clientes}  # nunca mudam: as cópias dos atendentes saem daqui
        self._clientes = {c.id: c for c in clientes}

    @classmethod
    def do_arquivo(cls, caminho: Path = ARQUIVO_PADRAO) -> "BancoEmMemoria":
        brutos = json.loads(caminho.read_text(encoding="utf-8"), parse_float=Decimal)
        return cls([_cliente(b) for b in brutos])

    def listar_clientes(self, atendente_id: str) -> list[Cliente]:
        criados_ou_copias = [c for c in self._clientes.values() if c.id.partition("@")[2] == atendente_id]
        return self.com_os_padrao(atendente_id, criados_ou_copias)

    def buscar_cliente(self, cliente_id: str) -> Cliente:
        if cliente_id not in self._clientes and (copia := self.copia_do_padrao(cliente_id)):
            self._clientes[cliente_id] = copia
        try:
            return self._clientes[cliente_id]
        except KeyError:
            raise ClienteNaoEncontrado(cliente_id) from None

    def criar_cliente(self, nome: str, segmento: str, atendente_id: str) -> Cliente:
        cliente = self.novo_cliente(nome, segmento, atendente_id)
        self._clientes[cliente.id] = cliente
        return cliente

    def renomear_cliente(self, cliente_id: str, nome: str) -> Cliente:
        cliente = self.buscar_cliente(cliente_id)
        cliente.nome = nome
        return cliente

    def excluir_cliente(self, cliente_id: str) -> None:
        self._clientes.pop(cliente_id, None)

    def foi_criado(self, cliente_id: str) -> bool:
        return cliente_id.partition("@")[0] not in self._padrao

    def novo_cliente(self, nome: str, segmento: str, atendente_id: str) -> Cliente:
        """Conta nova do atendente, sem saldo nem movimento, ainda não guardada. Pacote, limites do Pix e cartões
        seguem um cliente do arquivo do mesmo segmento."""
        modelo = next((c for c in self._padrao.values() if c.segmento == segmento), None)
        if modelo is None:
            raise SegmentoDesconhecido(segmento)
        finais = random.sample(range(10_000), len(modelo.cartoes))  # sem repetir dentro do mesmo cliente
        return Cliente(
            id=no_escopo(f"c-{uuid4().hex[:8]}", atendente_id),  # nunca reaproveita o id de um que sumiu num reinício
            nome=nome,
            segmento=segmento,
            saldo=Decimal(0),
            pacote=modelo.pacote,
            limite_pix_diurno=modelo.limite_pix_diurno,
            limite_pix_noturno=modelo.limite_pix_noturno,
            cartoes=[Cartao(f"{f:04d}", c.tipo, c.limite) for f, c in zip(finais, modelo.cartoes, strict=True)],
        )

    def copia_do_padrao(self, cliente_id: str) -> Cliente | None:
        """O cliente do arquivo como está no arquivo, com o id no escopo do atendente. None se o id não for de um
        deles: `rpartition` não deixa `c-001@outro@eu` virar uma cópia."""
        modelo = self._padrao.get(cliente_id.rpartition("@")[0])
        return replace(deepcopy(modelo), id=cliente_id) if modelo else None

    def com_os_padrao(self, atendente_id: str, guardados: list[Cliente]) -> list[Cliente]:
        """Os do arquivo, na ordem dele, e depois os que o atendente criou. Do arquivo, vale a cópia do atendente se
        ela já existe."""
        padrao = [self.copia_do_padrao(no_escopo(i, atendente_id)) for i in self._padrao]
        return list(({c.id: c for c in padrao} | {c.id: c for c in guardados}).values())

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
