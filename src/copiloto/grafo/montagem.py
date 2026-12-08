"""Monta o grafo do atendimento:

    START → triagem → (cartoes | pix | conta) ⟲ → revisao → END
                    → (seguranca | fora_escopo | boas_vindas) → revisao

A triagem manda para o primeiro destino com Command(goto=...). Com mais de um assunto, os especialistas
respondem um de cada vez: depois de cada um, `proximo_assunto` escolhe o próximo da fila ou a revisão.
Cada especialista é um agente com as próprias ferramentas; ações sensíveis pausam dentro dele para o
atendente aprovar. Toda resposta passa pela revisão do atendente antes de chegar ao cliente.
"""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import RetryPolicy

from copiloto.agentes.especialistas import Especialista, criar_agente, especialistas_do_banco
from copiloto.agentes.triagem import Triagem
from copiloto.dominio import Banco, Contexto
from copiloto.grafo.estado import Estado
from copiloto.grafo.nos import (
    RESPOSTAS_FIXAS,
    no_especialista,
    no_resposta_fixa,
    no_triagem,
    proximo_assunto,
    revisao,
)
from copiloto.memoria.cliente import consolidador, ferramenta_lembrar
from copiloto.memoria.conhecimento import ferramenta_conhecimento
from copiloto.memoria.registro import RegistroDeAcoes

# falhas passageiras do provedor (429, 500): o nó roda de novo; as ações sensíveis não duplicam por causa do registro
RETENTATIVA = RetryPolicy(max_attempts=3, initial_interval=1.0)


def montar_grafo(
    *,
    modelo: BaseChatModel,
    reservas: Sequence[BaseChatModel] = (),
    banco: Banco,
    store: BaseStore,
    checkpointer: BaseCheckpointSaver | None = None,
    busca_web: BaseTool | None = None,
    especialistas: Sequence[Especialista] | None = None,
) -> CompiledStateGraph:
    especialistas = especialistas or especialistas_do_banco(banco, RegistroDeAcoes(store))
    comuns = [
        ferramenta_conhecimento(store),
        ferramenta_lembrar(store, consolidador(modelo, reservas)),
        *([busca_web] if busca_web else []),
    ]

    grafo = StateGraph(Estado, context_schema=Contexto)
    destinos = (*(e.nome for e in especialistas), *RESPOSTAS_FIXAS)
    grafo.add_node(
        "triagem",
        no_triagem(Triagem(modelo, especialistas, reservas=reservas)),
        destinations=destinos,
        retry_policy=RETENTATIVA,
    )
    for e in especialistas:
        grafo.add_node(
            e.nome, no_especialista(criar_agente(modelo, e, comuns, store, reservas), banco), retry_policy=RETENTATIVA
        )
    for nome, texto in RESPOSTAS_FIXAS.items():
        grafo.add_node(nome, no_resposta_fixa(texto, banco))
    grafo.add_node("revisao", revisao)

    grafo.add_edge(START, "triagem")
    nomes = [e.nome for e in especialistas]
    for nome in nomes:
        grafo.add_conditional_edges(nome, proximo_assunto, [*nomes, "revisao"])
    for nome in RESPOSTAS_FIXAS:
        grafo.add_edge(nome, "revisao")
    grafo.add_edge("revisao", END)
    return grafo.compile(checkpointer=checkpointer, store=store)
