"""Nós do grafo. Cada fábrica recebe o que o nó precisa (injeção de dependência) e devolve a função do nó."""

import logging
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from copiloto.agentes.prompts import contexto_do_cliente
from copiloto.agentes.triagem import BOAS_VINDAS, FORA_DO_ESCOPO, SEGURANCA, Triagem
from copiloto.dominio import Banco, Contexto
from copiloto.grafo.estado import Estado
from copiloto.guardrails import citacoes_sem_base, prazos_e_valores_sem_fonte
from copiloto.memoria.cliente import lembrancas

RESPOSTAS_FIXAS = {
    SEGURANCA: (
        "{nome}, sinto muito pelo que aconteceu. Vou acionar agora nossa equipe de segurança, que cuida desses casos. "
        "Enquanto isso, não passe senhas nem códigos para ninguém: o banco nunca pede esses dados."
    ),
    FORA_DO_ESCOPO: "{nome}, esse assunto não é atendido por este canal. Posso ajudar com cartões, Pix ou sua conta?",
    BOAS_VINDAS: "Olá, {nome}! Como posso ajudar? Por aqui eu cuido de cartões, Pix e da sua conta.",
}
log = logging.getLogger(__name__)
SEM_SUGESTAO = "Não consegui montar uma sugestão para essa mensagem. Responda manualmente."


def no_triagem(triagem: Triagem):
    async def triagem_(estado: Estado) -> Command:
        decisao = await triagem.decidir(estado["messages"])
        atualizacao = {
            "destino": decisao.destino,
            "triagem_por": decisao.por,
            "motivo": decisao.motivo,
            "sugestao": None,
            "alertas": [],
        }
        return Command(goto=decisao.destino, update=atualizacao)

    return triagem_


def no_especialista(agente: CompiledStateGraph, banco: Banco):
    async def especialista(estado: Estado, runtime: Runtime[Contexto]) -> dict:
        # ao retomar depois de uma aprovação, o nó roda de novo desde o início: até o agente, só leitura
        cliente = banco.buscar_cliente(runtime.context.cliente_id)
        try:
            fatos = await lembrancas(runtime.store, cliente.id, estado["messages"][-1].text)
        except Exception:  # memória ajuda, mas não pode derrubar o atendimento
            log.warning("Sem memória do cliente %s neste turno.", cliente.id, exc_info=True)
            fatos = []
        contexto = contexto_do_cliente(cliente, fatos)
        resultado = await agente.ainvoke(
            {"messages": estado["messages"], "contexto_cliente": contexto}, context=runtime.context
        )
        sugestao = resultado["messages"][-1].text or SEM_SUGESTAO
        ferramentas = [m for m in resultado["messages"] if isinstance(m, ToolMessage)]
        base = [m.text for m in ferramentas if m.name == "buscar_conhecimento"]
        alertas = [f"Fonte citada que não veio da base: [{c}]" for c in citacoes_sem_base(sugestao, base)]
        # prazo ou valor vale se veio de qualquer consulta (base, extrato, limites) ou do contexto do cliente
        consultado = [contexto, *(m.text for m in ferramentas)]
        alertas += [
            f"Prazo ou valor que não veio das consultas: {t}" for t in prazos_e_valores_sem_fonte(sugestao, consultado)
        ]
        return {"sugestao": sugestao, "alertas": alertas}

    return especialista


def no_resposta_fixa(modelo_de_texto: str, banco: Banco):
    def resposta_fixa(estado: Estado, runtime: Runtime[Contexto]) -> dict:
        nome = banco.buscar_cliente(runtime.context.cliente_id).primeiro_nome
        return {"sugestao": modelo_de_texto.format(nome=nome)}

    return resposta_fixa


async def revisao(estado: Estado, runtime: Runtime[Contexto]) -> dict:
    """O atendente aprova, edita ou descarta a sugestão. A decisão vira dado de avaliação (feedback)."""
    decisao = interrupt(
        {
            "tipo": "revisao",
            "sugestao": estado["sugestao"],
            "destino": estado["destino"],
            "triagem_por": estado["triagem_por"],
            "motivo": estado["motivo"],
            "alertas": estado.get("alertas", []),
        }
    )
    # daqui para baixo só roda depois da decisão do atendente
    acao = decisao["acao"]
    enviado = None if acao == "descartar" else ((decisao.get("texto") or "").strip() or estado["sugestao"])
    await runtime.store.aput(
        ("atendentes", runtime.context.atendente_id, "feedback"),
        str(uuid4()),
        {
            "acao": acao,
            "destino": estado["destino"],
            "pergunta": estado["messages"][-1].text,
            "sugestao": estado["sugestao"],
            "enviado": enviado,
        },
        index=False,
    )
    atualizacao: dict = {"sugestao": None}
    if enviado:
        atualizacao["messages"] = [AIMessage(enviado)]
    return atualizacao
