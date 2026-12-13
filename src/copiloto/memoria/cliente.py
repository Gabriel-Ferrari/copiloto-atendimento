"""Memória longa do cliente: fatos que valem entre atendimentos (preferências, contexto de vida, combinados).

Diferente do registro de ações, aqui a busca é por significado: traz para o prompt o que tem a ver
com a pergunta de agora. Antes de guardar um fato novo, o modelo compara com os guardados mais próximos e
decide se repete, atualiza ou é outro assunto. O atendente pode apagar qualquer fato (LGPD).
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal
from uuid import uuid4

from langchain.tools import BaseTool, ToolRuntime, tool
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.store.base import BaseStore
from pydantic import BaseModel, Field

from copiloto.agentes import prompts
from copiloto.agentes.fila import saida_estruturada
from copiloto.dominio import Contexto

log = logging.getLogger(__name__)

# Sem limiar de semelhança: na busca do store (consulta x documento, Titan v2), "Mudou-se para Curitiba" contra "Mora
# em São Paulo" dá só 0,23, e "Gosta de futebol", sem relação, 0,14. Um corte que pegue a mudança de cidade passa
# quase tudo (com o gemini-embedding-001, antes, eram 0,67 e 0,65), então os mais próximos vão sempre para o modelo
# decidir. Custa uma chamada por fato guardado, o que é raro.
VIZINHOS = 5


class Consolidacao(BaseModel):
    """O que fazer com um fato novo, comparado com os fatos guardados mais próximos."""

    acao: Literal["ignorar", "substituir", "novo"] = Field(
        description="ignorar: diz o mesmo que um guardado. substituir: atualiza, corrige ou contradiz um guardado. "
        "novo: é sobre outra coisa."
    )
    chave: str | None = Field(None, description="Na substituição, a chave do fato guardado que sai.")
    fato: str | None = Field(None, description="Na substituição, o texto que vale daqui para frente.")


Consolidar = Callable[[str, dict[str, str]], Awaitable[Consolidacao]]  # fato novo e os vizinhos, por chave


def consolidador(modelo: BaseChatModel, reservas: Sequence[BaseChatModel] = ()) -> Consolidar:
    estruturado = saida_estruturada(modelo, reservas, Consolidacao)

    async def consolidar(fato: str, vizinhos: dict[str, str]) -> Consolidacao:
        guardados = "\n".join(f"- {chave}: {texto}" for chave, texto in vizinhos.items())
        pedido = f"Fato novo: {fato}\nFatos já guardados (chave: fato):\n{guardados}"
        return await estruturado.ainvoke([SystemMessage(prompts.CONSOLIDAR_MEMORIA), HumanMessage(pedido)])

    return consolidar


def _ns(cliente_id: str) -> tuple[str, ...]:
    return ("clientes", cliente_id, "memorias")


async def lembrancas(store: BaseStore, cliente_id: str, pergunta: str, limite: int = 5) -> list[str]:
    # str(): o `.text` de uma mensagem também é função, e o SDK do Gemini monta o pedido errado com ele (erro 500)
    itens = await store.asearch(_ns(cliente_id), query=str(pergunta), limit=limite)
    return [i.value["fato"] for i in itens]


async def todas_as_lembrancas(store: BaseStore, cliente_id: str) -> list[dict[str, str]]:
    return [{"chave": i.key, "fato": i.value["fato"]} for i in await store.asearch(_ns(cliente_id), limit=50)]


async def apagar_lembranca(store: BaseStore, cliente_id: str, chave: str) -> bool:
    """Apaga do store. O texto ainda pode estar no histórico da conversa em que foi dito (checkpoints)."""
    if await store.aget(_ns(cliente_id), chave) is None:
        return False
    await store.adelete(_ns(cliente_id), chave)
    return True


async def lembrar(store: BaseStore, cliente_id: str, fato: str, consolidar: Consolidar) -> str:
    ns = _ns(cliente_id)
    vizinhos = {i.key: i.value["fato"] for i in await store.asearch(ns, query=fato, limit=VIZINHOS)}
    if vizinhos:
        try:
            decisao = await consolidar(fato, vizinhos)
        except Exception:  # sem a consolidação, guardar à parte é melhor que perder o fato
            log.warning("Consolidação da memória falhou; o fato fica à parte.", exc_info=True)
        else:
            if decisao.acao == "ignorar":
                return "Esse fato já estava na memória do cliente."
            # a chave tem de ser de um dos vizinhos: o modelo não apaga fato que não viu
            if decisao.acao == "substituir" and decisao.chave in vizinhos and decisao.fato:
                await store.aput(ns, decisao.chave, {"fato": decisao.fato}, index=["fato"])
                return f"Memória atualizada: {decisao.fato}"
    await store.aput(ns, str(uuid4()), {"fato": fato}, index=["fato"])
    return "Anotado na memória do cliente."


def ferramenta_lembrar(store: BaseStore, consolidar: Consolidar) -> BaseTool:
    @tool
    async def lembrar_do_cliente(fato: str, runtime: ToolRuntime[Contexto]) -> str:
        """Guarda um fato estável e útil sobre o cliente para os próximos atendimentos: preferência de contato,
        contexto (viagem, mudança), combinado feito. Se atualizar algo já guardado, o fato antigo é substituído.
        Nunca guarde senha, CPF, número de cartão, saldo ou valores."""
        return await lembrar(store, runtime.context.cliente_id, fato, consolidar)

    return lembrar_do_cliente
