"""Traduz a execução do grafo em eventos SSE para o front.

Eventos: `mensagem` (entrou na conversa), `passo` (o que o copiloto está fazendo), `texto` (pedaço do rascunho
enquanto o modelo escreve), `pendente` (espera decisão do atendente), `consumo` (tokens e custo do atendimento até
aqui), `erro` e `fim`.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi.sse import ServerSentEvent
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import StateSnapshot

from copiloto.consumo import somar_consumo
from copiloto.dominio import Contexto

log = logging.getLogger(__name__)


def config_do(atendimento_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": atendimento_id}}


def pendencia(estado: StateSnapshot) -> dict[str, Any] | None:
    """A decisão que o grafo espera, num formato só: `revisao` (resposta) ou `acoes` (ferramentas sensíveis).

    Os especialistas rodam em paralelo, então mais de um pode pausar ao mesmo tempo (contestar um Pix e bloquear um
    cartão): as ações de todos vêm numa lista só, na ordem da triagem. `pausa` diz de qual pausa cada uma é, para a
    decisão voltar ao especialista certo.
    """
    destinos = estado.values.get("destinos", [])
    pausas = sorted(
        ((t.name, i) for t in estado.tasks for i in t.interrupts),
        key=lambda p: destinos.index(p[0]) if p[0] in destinos else len(destinos),
    )
    if not pausas:
        return None
    if "action_requests" not in pausas[0][1].value:  # a revisão: só uma, depois de juntar as partes
        return pausas[0][1].value
    acoes = [
        {
            "nome": a["name"],
            "args": a["args"],
            "descricao": a.get("description", ""),
            "especialista": nome,
            "pausa": i.id,
        }
        for nome, i in pausas
        for a in i.value["action_requests"]  # pausa do HumanInTheLoopMiddleware
    ]
    return {"tipo": "acoes", "acoes": acoes}


def retomada(decisoes: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """As decisões do atendente (ação pendente, decisão), agrupadas pela pausa de cada especialista, na ordem."""
    por_pausa: dict[str, list[dict[str, Any]]] = {}
    for acao, decisao in decisoes:
        por_pausa.setdefault(acao["pausa"], []).append(decisao)
    return {pausa: {"decisions": d} for pausa, d in por_pausa.items()}


async def executar(
    grafo: CompiledStateGraph, entrada: Any, contexto: Contexto, atendimento_id: str
) -> AsyncIterator[ServerSentEvent]:
    uso = UsageMetadataCallbackHandler()  # herdado por todas as chamadas ao modelo, inclusive nos subgrafos
    remoto: dict[str, UsageMetadata] = {}  # o dos workers no modo com filas, que os callbacks daqui não veem
    config = {
        **config_do(atendimento_id),
        "callbacks": [uso],
        "run_name": "atendimento",
        # o thread_id já vai para os metadados: o LangSmith junta as execuções do mesmo atendimento numa thread
        "metadata": {"cliente_id": contexto.cliente_id, "atendente_id": contexto.atendente_id},
    }
    try:
        async for caminho, modo, dados in grafo.astream(
            entrada, config, context=contexto, stream_mode=["updates", "messages", "custom"], subgraphs=True
        ):
            if modo == "custom":  # do worker de um especialista remoto (fila/no.py), já no formato destes eventos
                for evento, d in dados.items():
                    if evento == "consumo":
                        remoto = _juntar_uso(remoto, d)
                    else:
                        yield ServerSentEvent(data=d, event=evento)
                continue
            if modo == "messages":
                if pedaco := pedaco_do_rascunho(caminho, *dados):
                    yield pedaco
                continue
            for no, atualizacao in dados.items():
                for evento in traduzir(caminho, no, atualizacao):
                    yield evento
        if pendente := pendencia(await grafo.aget_state(config)):
            yield ServerSentEvent(data=pendente, event="pendente")
    except Exception:
        log.exception("Falha no atendimento %s", atendimento_id)
        yield ServerSentEvent(
            data={"mensagem": "O copiloto falhou nesta etapa. Tente de novo em instantes."}, event="erro"
        )
    if gasto := _juntar_uso(uso.usage_metadata, remoto):  # também quando falhou: o que foi gasto conta
        try:
            consumo = await somar_consumo(grafo.store, atendimento_id, gasto)
            log.info("Consumo do atendimento %s: %s", atendimento_id, consumo)
            yield ServerSentEvent(data=consumo, event="consumo")
        except Exception:
            log.exception("Falha ao somar o consumo do atendimento %s", atendimento_id)
    yield ServerSentEvent(data={}, event="fim")


def _juntar_uso(a: dict[str, UsageMetadata], b: dict[str, UsageMetadata]) -> dict[str, UsageMetadata]:
    return {modelo: add_usage(a.get(modelo), b.get(modelo)) for modelo in a | b}


def pedaco_do_rascunho(caminho: tuple[str, ...], mensagem: BaseMessage, meta: dict[str, Any]) -> ServerSentEvent | None:
    """Texto que o agente de um especialista (ou a redação, no `juntar`) está escrevendo. A triagem e a consolidação
    da memória também chamam o modelo, mas fora desses nós. Texto antes de uma chamada de ferramenta também chega
    aqui; o front o descarta quando chega o passo `ferramenta`."""
    if not (texto := mensagem.text):
        return None
    if not caminho and meta.get("langgraph_node") == "juntar":
        return ServerSentEvent(data={"especialista": "juntar", "texto": texto}, event="texto")
    if not caminho or meta.get("langgraph_node") != "model":
        return None
    return ServerSentEvent(data={"especialista": caminho[0].split(":")[0], "texto": texto}, event="texto")


def traduzir(caminho: tuple[str, ...], no: str, dados: Any) -> Iterator[ServerSentEvent]:
    if not isinstance(dados, dict):
        return
    if caminho:  # dentro do agente de um especialista; em paralelo, cada passo diz de qual
        especialista = caminho[0].split(":")[0]
        for m in dados.get("messages", []):
            # ao retomar, o HumanInTheLoopMiddleware regrava o pedido de ferramenta que já foi mostrado
            if isinstance(m, AIMessage) and not no.startswith("HumanInTheLoopMiddleware"):
                for c in m.tool_calls:
                    yield _passo(etapa="ferramenta", especialista=especialista, nome=c["name"], args=c["args"])
            elif isinstance(m, ToolMessage):
                yield _passo(etapa="resultado", especialista=especialista, nome=m.name, texto=m.text[:500])
        return
    if no == "triagem":
        yield _passo(
            etapa="triagem",
            destinos=dados["destinos"],
            espera=dados["espera"],
            por=dados["triagem_por"],
            motivo=dados["motivo"],
        )
    elif no == "revisao":
        if dados.get("messages"):
            yield ServerSentEvent(data={"autor": "banco", "texto": dados["messages"][-1].text}, event="mensagem")
        else:
            yield _passo(etapa="descartada")
    elif no != "juntar" and (dados.get("partes") or dados.get("sugestao")):
        # um especialista (ou a resposta fixa) terminou a sua parte; em paralelo, os outros podem estar escrevendo
        yield _passo(etapa="sugestao", especialista=no)


def _passo(**dados: Any) -> ServerSentEvent:
    return ServerSentEvent(data=dados, event="passo")
