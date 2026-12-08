"""Teto diário de mensagens: o link público não gasta os créditos da conta sem limite."""

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from langgraph.store.base import BaseStore

from copiloto.api.login import Atendente

NS_TETO = ("teto",)
VISITANTES = "visitantes"  # um contador só para todos os que não entraram com o Google
BRASILIA = ZoneInfo("America/Sao_Paulo")


@dataclass(frozen=True)
class TetoDiario:
    """None: sem teto (o padrão, para o uso local). O dia vira à meia-noite de Brasília."""

    visitantes: int | None = None  # todos os visitantes juntos: trocar de ID não escapa deste
    por_atendente: int | None = None  # cada visitante ou conta Google

    async def consumir(self, store: BaseStore, atendente: Atendente) -> str | None:
        """Conta uma mensagem. Com um teto já atingido, não conta e devolve o motivo da recusa.

        shortcut: ler e somar não é atômico; dois pedidos ao mesmo tempo podem passar um do teto. Para um limite
        exato, um UPDATE ... RETURNING no Postgres.
        """
        tetos = {
            atendente.id: (self.por_atendente, f"Você chegou ao limite de {self.por_atendente} mensagens por dia."),
        }
        if atendente.anonimo:
            tetos[VISITANTES] = (self.visitantes, "A demonstração chegou ao limite de mensagens de hoje.")
        ns = (*NS_TETO, datetime.now(BRASILIA).date().isoformat())
        usadas = {}
        for chave, (limite, motivo) in tetos.items():
            if limite is None:
                continue
            item = await store.aget(ns, chave)
            usadas[chave] = item.value["usadas"] if item else 0
            if usadas[chave] >= limite:
                return f"{motivo} Volte amanhã."
        for chave, total in usadas.items():
            await store.aput(ns, chave, {"usadas": total + 1}, index=False)
        return None


SEM_TETO = TetoDiario()
