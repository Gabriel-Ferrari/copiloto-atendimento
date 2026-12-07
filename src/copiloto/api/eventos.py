"""Traduz a execução do grafo em eventos SSE para o front.

Eventos: `mensagem` (entrou na conversa), `passo` (o que o copiloto está fazendo), `pendente`
(espera decisão do atendente), `erro` e `fim`.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import StateSnapshot

from copiloto.dominio import Contexto

log = logging.getLogger(__name__)


def config_do(atendimento_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": atendimento_id}}


def pendencia(estado: StateSnapshot) -> dict[str, Any] | None:
    """A decisão que o grafo espera, num formato só: `revisao` (resposta) ou `acoes` (ferramentas sensíveis)."""
    if not estado.interrupts:
        return None
    valor = estado.interrupts[0].value
    if "action_requests" in valor:  # pausa do HumanInTheLoopMiddleware
        acoes = [
            {"nome": a["name"], "args": a["args"], "descricao": a.get("description", "")}
            for a in valor["action_requests"]
        ]
        return {"tipo": "acoes", "acoes": acoes}
    return valor


async def executar(
    grafo: CompiledStateGraph, entrada: Any, contexto: Contexto, atendimento_id: str
) -> AsyncIterator[ServerSentEvent]:
    config = config_do(atendimento_id)
    try:
        async for caminho, atualizacao in grafo.astream(
            entrada, config, context=contexto, stream_mode="updates", subgraphs=True
        ):
            for no, dados in atualizacao.items():
                for evento in _traduzir(caminho, no, dados):
                    yield evento
        if pendente := pendencia(await grafo.aget_state(config)):
            yield ServerSentEvent(data=pendente, event="pendente")
    except Exception:
        log.exception("Falha no atendimento %s", atendimento_id)
        yield ServerSentEvent(
            data={"mensagem": "O copiloto falhou nesta etapa. Tente de novo em instantes."}, event="erro"
        )
    yield ServerSentEvent(data={}, event="fim")


def _traduzir(caminho: tuple[str, ...], no: str, dados: Any) -> Iterator[ServerSentEvent]:
    if not isinstance(dados, dict):
        return
    if caminho:  # dentro do agente de um especialista
        for m in dados.get("messages", []):
            # ao retomar, o HumanInTheLoopMiddleware regrava o pedido de ferramenta que já foi mostrado
            if isinstance(m, AIMessage) and not no.startswith("HumanInTheLoopMiddleware"):
                for c in m.tool_calls:
                    yield _passo(etapa="ferramenta", nome=c["name"], args=c["args"])
            elif isinstance(m, ToolMessage):
                yield _passo(etapa="resultado", nome=m.name, texto=m.text[:500])
        return
    if no == "triagem":
        yield _passo(etapa="triagem", destino=dados["destino"], por=dados["triagem_por"], motivo=dados["motivo"])
    elif no == "revisao":
        if dados.get("messages"):
            yield ServerSentEvent(data={"autor": "banco", "texto": dados["messages"][-1].text}, event="mensagem")
        else:
            yield _passo(etapa="descartada")
    elif dados.get("sugestao"):
        yield _passo(etapa="sugestao", especialista=no)


def _passo(**dados: Any) -> ServerSentEvent:
    return ServerSentEvent(data=dados, event="passo")
