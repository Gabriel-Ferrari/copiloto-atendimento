"""Nós do grafo. Cada fábrica recebe o que o nó precisa (injeção de dependência) e devolve a função do nó."""

import logging
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from copiloto.agentes.prompts import contexto_do_cliente, divisao_de_assuntos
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
        destinos = list(decisao.destinos)
        atualizacao = {
            "destinos": destinos,
            "fila": destinos,
            "triagem_por": decisao.por,
            "motivo": decisao.motivo,
            "sugestao": None,
            "alertas": [],
            "consultas": [],
        }
        return Command(goto=destinos[0], update=atualizacao)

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
        assunto, *depois = estado["fila"]
        divisao = divisao_de_assuntos(assunto, estado["destinos"], estado.get("sugestao"))
        resultado = await agente.ainvoke(
            {"messages": estado["messages"], "contexto_cliente": "\n\n".join(filter(None, [contexto, divisao]))},
            context=runtime.context,
        )
        # cada especialista escreve só a sua parte, que entra depois das anteriores; assim o texto que o front
        # mostrou enquanto o modelo escrevia continua valendo
        sugestao = "\n\n".join(filter(None, [estado.get("sugestao"), resultado["messages"][-1].text.strip()]))
        if not sugestao and not depois:  # ninguém escreveu nada (limite de chamadas, falha do modelo)
            sugestao = SEM_SUGESTAO
        consultas = [
            *estado.get("consultas", []),
            *({"ferramenta": m.name, "texto": m.text} for m in resultado["messages"] if isinstance(m, ToolMessage)),
        ]
        # o rascunho pode trazer a parte de outro especialista: vale tudo o que foi consultado nesta mensagem
        base = [c["texto"] for c in consultas if c["ferramenta"] == "buscar_conhecimento"]
        alertas = [f"Fonte citada que não veio da base: [{c}]" for c in citacoes_sem_base(sugestao, base)]
        # prazo ou valor vale se veio de qualquer consulta (base, extrato, limites) ou do contexto do cliente
        consultado = [contexto, *(c["texto"] for c in consultas)]
        alertas += [
            f"Prazo ou valor que não veio das consultas: {t}" for t in prazos_e_valores_sem_fonte(sugestao, consultado)
        ]
        return {"sugestao": sugestao, "alertas": alertas, "consultas": consultas, "fila": depois}

    return especialista


def proximo_assunto(estado: Estado) -> str:
    """Depois de cada especialista: o próximo assunto da fila, um de cada vez, ou a revisão quando não falta nenhum."""
    return estado["fila"][0] if estado.get("fila") else "revisao"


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
            "destinos": estado["destinos"],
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
            "destinos": estado["destinos"],
            "pergunta": estado["messages"][-1].text,
            "sugestao": estado["sugestao"],
            "enviado": enviado,
            # o que os especialistas leram: a base do LLM-as-judge para dizer se a sugestão tinha fundamento
            "consultas": estado.get("consultas", []),
            "alertas": estado.get("alertas", []),
        },
        index=False,
    )
    atualizacao: dict = {"sugestao": None}
    if enviado:
        atualizacao["messages"] = [AIMessage(enviado)]
    return atualizacao
