"""Memória longa do cliente: fatos que valem entre atendimentos (preferências, contexto de vida, combinados).

Diferente do registro de ações, aqui a busca é por significado: traz para o prompt o que tem a ver
com a pergunta de agora.
"""

from uuid import uuid4

from langchain.tools import BaseTool, ToolRuntime, tool
from langgraph.store.base import BaseStore

from copiloto.dominio import Contexto

LIMIAR_REPETIDO = 0.92  # similaridade a partir da qual o fato novo é o mesmo de antes, com outras palavras


def _ns(cliente_id: str) -> tuple[str, ...]:
    return ("clientes", cliente_id, "memorias")


async def lembrancas(store: BaseStore, cliente_id: str, pergunta: str, limite: int = 5) -> list[str]:
    itens = await store.asearch(_ns(cliente_id), query=pergunta, limit=limite)
    return [i.value["fato"] for i in itens]


async def todas_as_lembrancas(store: BaseStore, cliente_id: str) -> list[str]:
    return [i.value["fato"] for i in await store.asearch(_ns(cliente_id), limit=50)]


def ferramenta_lembrar(store: BaseStore) -> BaseTool:
    @tool
    def lembrar_do_cliente(fato: str, runtime: ToolRuntime[Contexto]) -> str:
        """Guarda um fato estável e útil sobre o cliente para os próximos atendimentos: preferência de contato,
        contexto (viagem, mudança), combinado feito. Nunca guarde senha, CPF, número de cartão, saldo ou valores."""
        ns = _ns(runtime.context.cliente_id)
        parecido = store.search(ns, query=fato, limit=1)
        if parecido and (parecido[0].score or 0) >= LIMIAR_REPETIDO:
            return "Esse fato já estava na memória do cliente."
        # shortcut: fatos que se contradizem convivem; consolidar (ou usar o LangMem) quando a memória crescer
        store.put(ns, str(uuid4()), {"fato": fato}, index=["fato"])
        return "Anotado na memória do cliente."

    return lembrar_do_cliente
