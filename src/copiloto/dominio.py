"""Domínio do banco fictício: modelos, contrato de acesso aos dados e contexto da sessão de atendimento."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol


@dataclass(frozen=True)
class Contexto:
    """Quem está sendo atendido e por quem.

    Vem da sessão (API), nunca do modelo: as ferramentas leem o cliente daqui, então um prompt
    malicioso não consegue fazer o agente consultar os dados de outra pessoa.
    """

    cliente_id: str
    atendente_id: str


@dataclass
class Cartao:
    final: str
    tipo: Literal["credito", "debito"]
    limite: Decimal
    status: Literal["ativo", "bloqueado"] = "ativo"


@dataclass(frozen=True)
class Transacao:
    id: str
    data: date
    descricao: str
    valor: Decimal
    meio: Literal["cartao", "pix"]
    cartao_final: str | None = None
    contraparte: str | None = None


@dataclass
class Cliente:
    id: str
    nome: str
    segmento: str
    saldo: Decimal
    pacote: str
    limite_pix_diurno: Decimal
    limite_pix_noturno: Decimal
    cartoes: list[Cartao] = field(default_factory=list)
    transacoes: list[Transacao] = field(default_factory=list)

    @property
    def primeiro_nome(self) -> str:
        return self.nome.split()[0]

    def cartao(self, final: str) -> Cartao | None:
        return next((c for c in self.cartoes if c.final == final), None)

    def transacao(self, transacao_id: str) -> Transacao | None:
        return next((t for t in self.transacoes if t.id == transacao_id), None)


class ClienteNaoEncontrado(LookupError):
    pass


class SegmentoDesconhecido(LookupError):
    pass


class Banco(Protocol):
    """Acesso aos dados do banco. As ferramentas dependem só deste contrato:
    trocar a fonte (JSON, API interna, Postgres) não muda nenhuma delas.

    Cada atendente tem os próprios clientes, com ids de `no_escopo`. Os do arquivo valem para todos, mas cada um
    ganha a própria cópia deles na primeira busca."""

    def listar_clientes(self, atendente_id: str) -> list[Cliente]: ...

    def buscar_cliente(self, cliente_id: str) -> Cliente: ...

    def criar_cliente(self, nome: str, segmento: str, atendente_id: str) -> Cliente: ...

    def renomear_cliente(self, cliente_id: str, nome: str) -> Cliente: ...

    def excluir_cliente(self, cliente_id: str) -> None: ...

    def foi_criado(self, cliente_id: str) -> bool:
        """Se o atendente criou o cliente (não é a cópia de um do arquivo). A listagem recria as cópias do padrão: só
        os criados mudam de nome ou saem, e quem chama renomear ou excluir confere antes."""
        ...

    def bloquear_cartao(self, cliente_id: str, final: str) -> Cartao: ...


def no_escopo(cliente_id: str, atendente_id: str) -> str:
    """O id do cliente para um atendente (`c-001@visitante-…`). O banco, a memória e o registro de ações guardam tudo
    por ele, então o que um atendente faz com a Ana não aparece para outro."""
    return f"{cliente_id}@{atendente_id}"


def brl(valor: Decimal) -> str:
    """Decimal em reais: Decimal("1234.5") vira "R$ 1.234,50"."""
    texto = f"{valor:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return f"R$ {texto}"
