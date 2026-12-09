"""Monta o grafo do atendimento:

    START → triagem → despachar ⇄ (cartoes ‖ pix ‖ conta) ; despachar → juntar → revisao → END
                    → (seguranca | fora_escopo | boas_vindas) → revisao

O `despachar` chama os especialistas em ondas, com Command(goto=[Send(...)]): na mesma onda, todos ao mesmo tempo;
quem espera o resultado de outro assunto vai na onda seguinte, com esse resultado no pedido. Depois da última onda,
o `juntar` redige uma resposta só, na ordem da triagem e numa voz só.
Cada especialista é um agente com as próprias ferramentas; ações sensíveis pausam dentro dele para o
atendente aprovar. Toda resposta passa pela revisão do atendente antes de chegar ao cliente.
"""

from collections.abc import Mapping, Sequence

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
from copiloto.ferramentas.conexao import ferramentas_diretas
from copiloto.fila.no import no_especialista_remoto
from copiloto.fila.transporte import Transporte
from copiloto.grafo.estado import Estado
from copiloto.grafo.nos import (
    NO_MEIO_DA_CONVERSA,
    RESPOSTAS_FIXAS,
    despachar,
    no_especialista,
    no_juntar,
    no_resposta_fixa,
    no_triagem,
    revisao,
)
from copiloto.memoria.cliente import consolidador, ferramenta_lembrar
from copiloto.memoria.conhecimento import ferramenta_conhecimento
from copiloto.memoria.registro import RegistroNoStore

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
    # as do servidor MCP (API e worker); sem elas, as mesmas funções sem o protocolo, para testes
    ferramentas: Mapping[str, BaseTool] | None = None,
    transporte: Transporte | None = None,
) -> CompiledStateGraph:
    ferramentas = ferramentas or ferramentas_diretas(banco, RegistroNoStore(store))
    especialistas = especialistas or especialistas_do_banco(ferramentas, banco)
    comuns = [
        ferramenta_conhecimento(store),
        ferramenta_lembrar(store, consolidador(modelo, reservas)),
        *([busca_web] if busca_web else []),
    ]

    grafo = StateGraph(Estado, context_schema=Contexto)
    nomes = tuple(e.nome for e in especialistas)
    grafo.add_node(
        "triagem",
        no_triagem(Triagem(modelo, especialistas, reservas=reservas)),
        destinations=("despachar", *RESPOSTAS_FIXAS),
        retry_policy=RETENTATIVA,
    )
    grafo.add_node("despachar", despachar, destinations=(*nomes, "juntar"))
    for e in especialistas:
        grafo.add_node(
            e.nome,
            # com transporte, o especialista roda num worker atrás da fila do assunto (docs/filas.md)
            no_especialista_remoto(e.nome, transporte)
            if transporte
            else no_especialista(e.nome, criar_agente(modelo, e, comuns, store, reservas), banco),
            retry_policy=RETENTATIVA,
        )
    for nome, texto in RESPOSTAS_FIXAS.items():
        grafo.add_node(nome, no_resposta_fixa(texto, banco, NO_MEIO_DA_CONVERSA.get(nome)))
    # a redação usa a mesma fila de modelos; se todos falharem, seguem as respostas de cada assunto coladas
    acoes = frozenset(n for e in especialistas for n in e.sensiveis)
    grafo.add_node("juntar", no_juntar(modelo.with_fallbacks(reservas) if reservas else modelo, banco, acoes))
    grafo.add_node("revisao", revisao)

    grafo.add_edge(START, "triagem")
    for e in especialistas:  # cada onda volta ao despacho, que manda a próxima ou segue para o `juntar`
        grafo.add_edge(e.nome, "despachar")
    grafo.add_edge("juntar", "revisao")
    for nome in RESPOSTAS_FIXAS:
        grafo.add_edge(nome, "revisao")
    grafo.add_edge("revisao", END)
    return grafo.compile(checkpointer=checkpointer, store=store)
