"""Especialistas: um agente por assunto, cada um com as suas ferramentas.

Para criar um especialista novo, acrescente um item em `especialistas_do_banco`: a triagem passa a
conhecer a categoria e o grafo ganha o nó, sem mudar mais nada.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import NotRequired

from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    ModelCallLimitMiddleware,
    ModelFallbackMiddleware,
    ModelRequest,
    ModelRetryMiddleware,
    dynamic_prompt,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from copiloto.agentes import prompts
from copiloto.dominio import Banco, Contexto
from copiloto.ferramentas.cartoes import ferramentas_de_cartoes
from copiloto.ferramentas.conta import ferramentas_de_conta
from copiloto.ferramentas.pix import ferramentas_de_pix
from copiloto.memoria.registro import RegistroDeAcoes


@dataclass(frozen=True)
class Especialista:
    nome: str  # vira a categoria da triagem e o nome do nó no grafo
    descricao: str  # é o que a triagem lê para escolher
    instrucoes: str
    ferramentas: tuple[BaseTool, ...]
    sensiveis: tuple[str, ...] = ()  # ferramentas que pausam para o atendente aprovar

    def __post_init__(self) -> None:
        desconhecidas = set(self.sensiveis) - {f.name for f in self.ferramentas}
        if desconhecidas:
            raise ValueError(f"{self.nome}: ferramentas sensíveis que não existem: {desconhecidas}")


def especialistas_do_banco(banco: Banco, registro: RegistroDeAcoes) -> list[Especialista]:
    return [
        Especialista(
            nome="cartoes",
            descricao="Cartão de crédito ou débito: compras, fatura, limite, bloqueio, perda, roubo, compra não reconhecida.",
            instrucoes=(
                "Você cuida de cartões. Antes de bloquear, veja os cartões com listar_cartoes. O cartão está identificado "
                "quando o cliente diz o final ou o tipo ('de crédito', 'de débito') e só um cartão dele é desse tipo, ou "
                "quando ele tem um cartão só: nesses casos, bloqueie esse cartão sem perguntar de novo. Se não estiver "
                "identificado, não bloqueie e pergunte qual é. Só bloqueie mais de um cartão se o cliente pedir. Para "
                "compra não reconhecida, mostre as últimas compras e confirme qual é antes de contestar."
            ),
            ferramentas=tuple(ferramentas_de_cartoes(banco, registro)),
            sensiveis=("bloquear_cartao", "abrir_contestacao"),
        ),
        Especialista(
            nome="pix",
            descricao="Pix: envio, limites, Pix agendado, Pix por engano, golpe ou fraude com Pix e pedido de devolução.",
            instrucoes="Você cuida de Pix. Diferencie golpe (cabe MED) de engano ou desacordo comercial (não cabe).",
            ferramentas=tuple(ferramentas_de_pix(banco, registro)),
            sensiveis=("solicitar_devolucao_med",),
        ),
        Especialista(
            nome="conta",
            descricao="Conta corrente: saldo, extrato, pacote de serviços, tarifas, saque, TED e dúvidas gerais.",
            instrucoes="Você cuida da conta corrente, do pacote de serviços e das tarifas.",
            ferramentas=tuple(ferramentas_de_conta(banco)),
        ),
    ]


class EstadoDoEspecialista(AgentState):
    contexto_cliente: NotRequired[str]  # preenchido pelo nó do grafo a cada atendimento


def criar_agente(
    modelo: BaseChatModel,
    especialista: Especialista,
    comuns: Sequence[BaseTool],
    store: BaseStore,
    reservas: Sequence[BaseChatModel] = (),
    # None: o agente usa o checkpointer do grafo que o chama. O worker passa o seu, para a pausa durar entre processos
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    @dynamic_prompt
    def prompt_com_cliente(request: ModelRequest) -> str:
        return f"{prompts.BASE}\n\n{especialista.instrucoes}\n\n{request.state.get('contexto_cliente', '')}"

    aprovacao = {nome: {"allowed_decisions": ["approve", "edit", "reject"]} for nome in especialista.sensiveis}
    return create_agent(
        modelo,
        [*especialista.ferramentas, *comuns],
        middleware=[
            prompt_com_cliente,
            HumanInTheLoopMiddleware(interrupt_on=aprovacao, description_prefix="Ação pede aprovação do atendente"),
            # antes da fila, então por fora dela: se todos os modelos falharem (429 por minuto), tenta a fila de novo
            ModelRetryMiddleware(max_retries=2, on_failure="error"),
            *([ModelFallbackMiddleware(*reservas)] if reservas else []),  # um modelo falhou: o próximo responde
            ModelCallLimitMiddleware(run_limit=8, exit_behavior="end"),  # trava de custo contra laço de ferramentas
        ],
        state_schema=EstadoDoEspecialista,
        context_schema=Contexto,
        store=store,
        checkpointer=checkpointer,
        name=especialista.nome,
    )
