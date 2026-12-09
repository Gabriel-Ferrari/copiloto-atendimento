"""Nós do grafo. Cada fábrica recebe o que o nó precisa (injeção de dependência) e devolve a função do nó."""

import logging
import re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import Runnable
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.store.base import BaseStore
from langgraph.types import Command, Send, interrupt

from copiloto.agentes.prompts import contexto_do_cliente, divisao_de_assuntos, foco_no_assunto, redacao
from copiloto.agentes.triagem import BOAS_VINDAS, FORA_DO_ESCOPO, SEGURANCA, Triagem
from copiloto.dominio import Banco, Contexto
from copiloto.grafo.estado import Estado, Pedido
from copiloto.guardrails import (
    acoes_faladas,
    citacoes_sem_base,
    pedidos_de_dado_sensivel,
    prazos_e_valores_sem_fonte,
    sem_markdown,
)
from copiloto.memoria.cliente import lembrancas

RESPOSTAS_FIXAS = {
    SEGURANCA: (
        "{nome}, sinto muito pelo que aconteceu. Vou acionar agora nossa equipe de segurança, que cuida desses casos. "
        "Enquanto isso, não passe senhas nem códigos para ninguém: o banco nunca pede esses dados."
    ),
    FORA_DO_ESCOPO: "{nome}, esse assunto não é atendido por este canal. Posso ajudar com cartões, Pix ou sua conta?",
    BOAS_VINDAS: "Olá, {nome}! Como posso ajudar? Por aqui eu cuido de cartões, Pix e da sua conta.",
}
# no meio da conversa ("esquece", "obrigado"), sem o "Olá" de quem acabou de chegar
NO_MEIO_DA_CONVERSA = {
    BOAS_VINDAS: "Certo, {nome}. Se precisar de mais alguma coisa, por aqui eu cuido de cartões, Pix e da sua conta.",
}
log = logging.getLogger(__name__)
SEM_SUGESTAO = "Não consegui montar uma sugestão para essa mensagem. Responda manualmente."
# fixo: só com o lembrete no prompt, o modelo ainda indicava consultor, agência ou telefone que o banco não informou
AVISO_FORA_DO_ESCOPO = "O pedido sobre {assunto} não é atendido por este canal."
JA_AVISADO = re.compile(r"não (?:é|são) atendid[oa]s? por este canal", re.I)  # o especialista já escreveu o aviso


def no_triagem(triagem: Triagem):
    async def triagem_(estado: Estado) -> Command:
        decisao = await triagem.decidir(estado["messages"])
        destinos = list(decisao.destinos)
        atualizacao = {
            "destinos": destinos,
            "espera": decisao.espera,
            "triagem_por": decisao.por,
            "motivo": decisao.motivo,
            "partes": None,
            "sugestao": None,
            "alertas": [],
            "consultas": [],
            "fora_do_escopo": decisao.fora_do_escopo,
        }
        if destinos[0] in RESPOSTAS_FIXAS:  # resposta fixa vem sempre sozinha
            return Command(goto=destinos[0], update=atualizacao)
        return Command(goto="despachar", update=atualizacao)

    return triagem_


def despachar(estado: Estado) -> Command:
    """Manda a próxima onda: todos os assuntos que ainda não responderam e não esperam mais ninguém, ao mesmo tempo.

    Roda depois da triagem e depois de cada onda. O LangGraph só passa ao passo seguinte quando todos os nós do passo
    terminam, então uma aprovação pendente na onda atrasa a próxima. Sem ninguém a mandar, segue para o `juntar`, que
    roda uma vez só, com as partes de todas as ondas.
    """
    partes, espera = estado.get("partes") or {}, estado.get("espera", {})
    faltam = [d for d in estado["destinos"] if d not in partes]
    livres = [d for d in faltam if all(e in partes for e in espera.get(d, []))]
    # ninguém livre só se escapar um ciclo da triagem: rodam todos, e nenhum assunto fica sem resposta
    if not (onda := livres or faltam):
        return Command(goto="juntar")
    return Command(
        goto=[
            Send(
                d,
                Pedido(
                    messages=estado["messages"],
                    destinos=estado["destinos"],
                    anteriores={e: partes[e]["texto"] for e in espera.get(d, []) if e in partes},
                    fora_do_escopo=estado.get("fora_do_escopo", ""),
                ),
            )
            for d in onda
        ]
    )


async def responder(
    assunto: str, agente: CompiledStateGraph, banco: Banco, store: BaseStore, pedido: Pedido, contexto: Contexto
) -> dict[str, Any]:
    """A parte de um especialista: o que ele escreveu, o que consultou e o contexto do cliente que recebeu.

    Roda dentro do nó do grafo, no mesmo processo, ou num worker que lê o pedido de uma fila. Ao retomar depois de
    uma aprovação, roda de novo desde o início: até o agente, só leitura.
    """
    cliente = banco.buscar_cliente(contexto.cliente_id)
    try:
        fatos = await lembrancas(store, cliente.id, pedido["messages"][-1].text)
    except Exception:  # memória ajuda, mas não pode derrubar o atendimento
        log.warning("Sem memória do cliente %s neste turno.", cliente.id, exc_info=True)
        fatos = []
    do_cliente = contexto_do_cliente(cliente, fatos)
    divisao = divisao_de_assuntos(assunto, pedido["destinos"], pedido.get("anteriores"))
    *antes, pergunta = pedido["messages"]
    # só na conversa deste especialista: a do atendimento guarda a mensagem como o cliente escreveu
    foco = foco_no_assunto(pergunta.text, assunto, pedido["destinos"], pedido.get("fora_do_escopo", ""))
    mensagens = [*antes, HumanMessage(foco)]
    resultado = await agente.ainvoke(
        {"messages": mensagens, "contexto_cliente": "\n\n".join(filter(None, [do_cliente, divisao]))},
        context=contexto,
    )
    consultas = [{"ferramenta": m.name, "texto": m.text} for m in resultado["messages"] if isinstance(m, ToolMessage)]
    return {"texto": resultado["messages"][-1].text.strip(), "consultas": consultas, "contexto": do_cliente}


def no_especialista(assunto: str, agente: CompiledStateGraph, banco: Banco):
    async def especialista(pedido: Pedido, runtime: Runtime[Contexto]) -> dict:
        parte = await responder(assunto, agente, banco, runtime.store, pedido, runtime.context)
        return {"partes": {assunto: parte}}

    return especialista


def no_juntar(redator: Runnable, banco: Banco, acoes: frozenset[str] = frozenset()):
    async def juntar(estado: Estado, runtime: Runtime[Contexto]) -> dict:
        """Espera todos os especialistas e redige uma resposta só, na ordem da triagem: o cliente lê uma voz, sem
        saber que a mensagem foi dividida. Os alertas olham o texto final contra tudo o que foi consultado, então um
        valor que a redação inventar vira alerta como qualquer outro."""
        partes = [(d, estado["partes"][d]) for d in estado["destinos"] if d in estado.get("partes", {})]
        respostas = [(d, p["texto"]) for d, p in partes if p["texto"]]
        # vazio: ninguém escreveu nada (limite de chamadas, falha do modelo)
        sugestao = "\n\n".join(t for _, t in respostas) or SEM_SUGESTAO
        if len(respostas) > 1:
            try:
                # sem o nome, a redação escreve um marcador ("[primeiro nome do cliente]") na saudação
                nome = banco.buscar_cliente(runtime.context.cliente_id).primeiro_nome
                redigida = await redator.ainvoke(redacao(estado["messages"][-1].text, respostas, nome))
                sugestao = redigida.text.strip() or sugestao
            except Exception:  # as respostas coladas soam pior, mas o atendente revisa antes de enviar
                log.warning("Falha na redação da resposta; seguem as respostas de cada assunto.", exc_info=True)
        sugestao = sem_markdown(sugestao)
        if (fora := estado.get("fora_do_escopo")) and sugestao != SEM_SUGESTAO and not JA_AVISADO.search(sugestao):
            sugestao = f"{sugestao}\n\n{AVISO_FORA_DO_ESCOPO.format(assunto=fora)}"
        consultas = [c for _, p in partes for c in p["consultas"]]
        base = [c["texto"] for c in consultas if c["ferramenta"] == "buscar_conhecimento"]
        alertas = [f"Fonte citada que não veio da base: [{c}]" for c in citacoes_sem_base(sugestao, base)]
        # prazo ou valor vale se veio de qualquer consulta (base, extrato, limites), do contexto ou da mensagem do cliente
        consultado = [*(p["contexto"] for _, p in partes), *(c["texto"] for c in consultas)]
        # o valor pode ter sido dito numa mensagem anterior ("me roubaram 179", depois "o id é ...")
        ditos_pelo_cliente = "\n".join(m.text for m in estado["messages"] if m.type == "human")
        alertas += [
            f"Prazo ou valor que não veio das consultas: {t}"
            for t in prazos_e_valores_sem_fonte(sugestao, consultado, ditos_pelo_cliente)
        ]
        alertas += [f"Pede ao cliente o que o banco nunca pede: {d}" for d in pedidos_de_dado_sensivel(sugestao)]
        # por assunto: o bloqueio que rodou em cartões não sustenta o "vou pedir a devolução" do Pix. Aprovada ou
        # recusada, a ação vira consulta
        for _, p in partes:
            if not any(c["ferramenta"] in acoes for c in p["consultas"]):
                alertas += [f"Fala de uma ação que não rodou: {t}" for t in acoes_faladas(sem_markdown(p["texto"]))]
        return {"sugestao": sugestao, "alertas": alertas, "consultas": consultas}

    return juntar


def no_resposta_fixa(modelo_de_texto: str, banco: Banco, no_meio: str | None = None):
    def resposta_fixa(estado: Estado, runtime: Runtime[Contexto]) -> dict:
        nome = banco.buscar_cliente(runtime.context.cliente_id).primeiro_nome
        texto = no_meio if no_meio and len(estado["messages"]) > 1 else modelo_de_texto
        return {"sugestao": texto.format(nome=nome)}

    return resposta_fixa


def registro_da_revisao(estado: Mapping[str, Any], decisao: Mapping[str, Any]) -> dict[str, Any]:
    """O que fica da revisão: a decisão do atendente e o que o juiz precisa para avaliar a sugestão. Guardado no store
    (o eval) e publicado na trilha de auditoria (o juiz assíncrono), pela API."""
    acao = decisao["acao"]
    return {
        "acao": acao,
        "destinos": estado["destinos"],
        "pergunta": estado["messages"][-1].text,
        "sugestao": estado["sugestao"],
        "enviado": None if acao == "descartar" else ((decisao.get("texto") or "").strip() or estado["sugestao"]),
        # o que os especialistas leram: a base do LLM-as-judge para dizer se a sugestão tinha fundamento
        "consultas": estado.get("consultas", []),
        "alertas": estado.get("alertas", []),
    }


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
    registro = registro_da_revisao(estado, decisao)
    await runtime.store.aput(
        ("atendentes", runtime.context.atendente_id, "feedback"), str(uuid4()), registro, index=False
    )
    atualizacao: dict = {"sugestao": None}
    if enviado := registro["enviado"]:
        atualizacao["messages"] = [AIMessage(enviado)]
    return atualizacao
