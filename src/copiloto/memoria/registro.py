"""Registro de ações: o que o copiloto já fez por cliente (bloqueios, contestações, devoluções).

Serve para não repetir uma ação, mesmo que o pedido chegue de novo em outro atendimento.
A decisão usa filtro exato: a busca por significado sempre devolve algo parecido, e isso
não serve para responder "já fiz ou não fiz?".
"""

from typing import Any
from uuid import uuid4

from langgraph.store.base import BaseStore


def _ns(cliente_id: str) -> tuple[str, ...]:
    return ("clientes", cliente_id, "acoes")


class RegistroDeAcoes:
    def __init__(self, store: BaseStore) -> None:
        self._store = store

    def buscar(self, cliente_id: str, tipo: str, referencia: str) -> dict[str, Any] | None:
        itens = self._store.search(_ns(cliente_id), filter={"tipo": tipo, "referencia": referencia}, limit=1)
        return itens[0].value if itens else None

    def registrar(self, cliente_id: str, tipo: str, referencia: str, **dados: Any) -> dict[str, Any]:
        # shortcut: buscar + registrar não é atômico; com concorrência real, usar restrição única no banco
        acao = {
            "tipo": tipo,
            "referencia": referencia,
            "protocolo": f"{tipo[:3].upper()}-{uuid4().hex[:8].upper()}",
            **dados,
        }
        self._store.put(_ns(cliente_id), acao["protocolo"], acao, index=False)
        return acao

    async def listar(self, cliente_id: str) -> list[dict[str, Any]]:
        return [i.value for i in await self._store.asearch(_ns(cliente_id), limit=50)]
