"""Especialistas: um agente por assunto, cada um com as suas ferramentas.

Para criar um especialista novo, acrescente um item em `especialistas_do_banco`: a triagem passa a
conhecer a categoria e o grafo ganha o nó, sem mudar mais nada. As ferramentas vêm do servidor MCP do banco
(`copiloto.ferramentas`), pelo nome.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, NotRequired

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
from langchain_core.messages import ToolCall
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore

from copiloto.agentes import prompts
from copiloto.dominio import Banco, Contexto, brl


@dataclass(frozen=True)
class Especialista:
    nome: str  # vira a categoria da triagem e o nome do nó no grafo
    descricao: str  # é o que a triagem lê para escolher
    instrucoes: str
    ferramentas: tuple[BaseTool, ...]
    sensiveis: tuple[str, ...] = ()  # ferramentas que pausam para o atendente aprovar
    # o que o atendente lê no cartão de aprovação, com os dados reais do que a ação vai mexer
    descrever: Callable[..., str] | None = None

    def __post_init__(self) -> None:
        desconhecidas = set(self.sensiveis) - {f.name for f in self.ferramentas}
        if desconhecidas:
            raise ValueError(f"{self.nome}: ferramentas sensíveis que não existem: {desconhecidas}")


def descricao_da_acao(banco: Banco) -> Callable[..., str]:
    """Descreve a ação pendente com o que o sistema do banco tem: valor, data e destinatário do Pix ou tipo do cartão.

    O modelo pode pôr na ação um id que o cliente ditou e que não existe (conversa real da demo): o atendente vê o
    aviso antes de aprovar, em vez de aprovar um número que não consegue conferir.
    """

    def descrever(chamada: ToolCall, _estado: Any, runtime: Runtime[Contexto]) -> str:
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        args = chamada["args"]
        if transacao_id := args.get("transacao_id"):
            t = cliente.transacao(str(transacao_id))
            if t is None:
                return f"Atenção: a transação {transacao_id} não está no extrato do cliente."
            quem = f"para {t.contraparte}" if t.meio == "pix" else t.descricao
            return f"{'Pix' if t.meio == 'pix' else 'Compra'} de {brl(t.valor)} {quem}, em {t.data:%d/%m}."
        if final := args.get("final_cartao"):
            c = cliente.cartao(str(final))
            if c is None:
                return f"Atenção: o cliente não tem cartão final {final}."
            return f"Cartão de {'crédito' if c.tipo == 'credito' else 'débito'} final {c.final}, hoje {c.status}."
        return ""

    return descrever


def especialistas_do_banco(ferramentas: Mapping[str, BaseTool], banco: Banco) -> list[Especialista]:
    descrever = descricao_da_acao(banco)

    def do_servidor(*nomes: str) -> tuple[BaseTool, ...]:
        return tuple(ferramentas[n] for n in nomes)  # KeyError: o servidor MCP não tem a ferramenta

    return [
        Especialista(
            nome="cartoes",
            descricao="Cartão de crédito ou débito: compras, fatura, limite, bloqueio, perda, roubo, compra não reconhecida.",
            instrucoes=(
                "Você cuida de cartões. Antes de bloquear, veja os cartões com listar_cartoes. O cartão está identificado "
                "quando o cliente diz o final ou o tipo ('de crédito', 'de débito') e só um cartão dele é desse tipo, ou "
                "quando ele tem um cartão só: nesses casos, bloqueie esse cartão sem perguntar de novo. Se não estiver "
                "identificado, não bloqueie e pergunte qual é. Só bloqueie mais de um cartão se o cliente pedir. Para "
                "compra não reconhecida, veja as últimas compras com ultimas_compras e compare valor, data e loja com o "
                "que o cliente disse: se uma compra só bater, conteste essa sem perguntar de novo; se nenhuma ou mais de "
                "uma bater, mostre as últimas compras e pergunte qual é."
            ),
            ferramentas=do_servidor("listar_cartoes", "ultimas_compras", "bloquear_cartao", "abrir_contestacao"),
            sensiveis=("bloquear_cartao", "abrir_contestacao"),
            descrever=descrever,
        ),
        Especialista(
            nome="pix",
            descricao="Pix: envio, limites, Pix agendado, Pix por engano, golpe ou fraude com Pix e pedido de devolução.",
            instrucoes=(
                "Você cuida de Pix. Para achar o Pix de que o cliente fala, use ultimos_pix e compare valor, data e "
                "destinatário. O cliente não vê o id: nunca peça o id a ele, e numa ação use só um id que veio de "
                "ultimos_pix. Se um Pix só bater, é esse. Se nenhum ou mais de um bater, diga isso e mostre os últimos "
                "Pix pela data, pelo valor e pelo destinatário, para o cliente apontar qual. Se ele pediu a devolução e o "
                "Pix está identificado, chame a ação sem pedir confirmação: o atendente aprova antes. Golpe, fraude ou coação: "
                "cabe o MED (solicitar_devolucao_med). Engano, como pessoa, chave ou valor errado, sem golpe: o MED não "
                "se aplica; use pedir_devolucao_por_engano. Desacordo comercial: nenhuma das duas."
            ),
            ferramentas=do_servidor(
                "ultimos_pix", "consultar_limites_pix", "solicitar_devolucao_med", "pedir_devolucao_por_engano"
            ),
            sensiveis=("solicitar_devolucao_med", "pedir_devolucao_por_engano"),
            descrever=descrever,
        ),
        Especialista(
            nome="conta",
            descricao="Conta corrente: saldo, extrato, pacote de serviços, tarifas, saque, TED e dúvidas gerais.",
            instrucoes="Você cuida da conta corrente, do pacote de serviços e das tarifas.",
            ferramentas=do_servidor("consultar_saldo", "consultar_pacote"),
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

    aprovacao: dict[str, Any] = {
        nome: {
            "allowed_decisions": ["approve", "edit", "reject"],
            **({"description": especialista.descrever} if especialista.descrever else {}),
        }
        for nome in especialista.sensiveis
    }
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
