"""Especialistas em workers atrás de filas: SNS com filtro por assunto, SQS com DLQ e as respostas pelo Redis.

Sem rede: o moto faz o papel da AWS, o fakeredis o do Redis, e o modelo é o falso dos outros testes.
"""

import asyncio
import json
from contextlib import asynccontextmanager, suppress

import boto3
import pytest
from fakeredis import FakeAsyncRedis
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from moto import mock_aws
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from copiloto.agentes.especialistas import criar_agente, especialistas_do_banco
from copiloto.api.eventos import executar, pendencia, retomada
from copiloto.consumo import consumo_do_atendimento
from copiloto.ferramentas.conexao import ferramentas_diretas
from copiloto.fila.no import no_especialista_remoto
from copiloto.fila.transporte import Transporte, criar_filas, pedido_para_json
from copiloto.fila.worker import RESPOSTAS, Worker
from copiloto.grafo import montagem
from copiloto.memoria.registro import RegistroNoStore
from copiloto.rastreio import tracer

from .conftest import chamada, modelo

ASSUNTOS = ["pix", "cartoes", "conta"]


@pytest.fixture
async def transporte():
    with mock_aws():
        sns, sqs = boto3.client("sns", region_name="us-east-1"), boto3.client("sqs", region_name="us-east-1")
        redis = FakeAsyncRedis()
        yield Transporte(sns, sqs, redis, sns.create_topic(Name="copiloto-pedidos")["TopicArn"], espera=10)
        await redis.aclose()


@pytest.fixture
def filas(transporte) -> dict[str, str]:
    # visibilidade zero: a mensagem que falhou volta na hora, sem esperar
    return criar_filas(transporte.sns, transporte.sqs, transporte.topico_arn, "copiloto-", ASSUNTOS, visibilidade=0)


@pytest.fixture
def worker(transporte, store, banco):
    def _worker(*respostas: AIMessage) -> Worker:
        especialistas = especialistas_do_banco(ferramentas_diretas(banco, RegistroNoStore(store)), banco)
        saver = InMemorySaver()
        agentes = {e.nome: criar_agente(modelo(respostas), e, [], store, checkpointer=saver) for e in especialistas}
        return Worker(transporte, agentes, banco, store, espera_fila=1)

    return _worker


@asynccontextmanager
async def rodando(worker: Worker, filas: dict[str, str]):
    tarefa = asyncio.create_task(worker.consumir(filas))
    try:
        yield
    finally:
        tarefa.cancel()
        with suppress(asyncio.CancelledError):
            await tarefa


def corpo(assunto: str, texto: str, cliente_id: str = "c-001", passo: int = 0) -> dict:
    pedido = {"messages": [HumanMessage(texto)], "destinos": [assunto]}
    return {
        "assunto": assunto,
        "conversa": f"t1:{assunto}:tarefa",
        "passo": passo,
        "decisoes": None,
        "contexto": {"cliente_id": cliente_id, "atendente_id": "atendente-teste"},
        "pedido": pedido_para_json(pedido),
    }


def mensagens(sqs, url: str) -> list[dict]:
    return sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10).get("Messages", [])


async def test_filtro_entrega_so_na_fila_do_assunto(transporte, filas):
    await transporte.publicar(corpo("cartoes", "Perdi meu cartão"))

    (recebida,) = mensagens(transporte.sqs, filas["cartoes"])
    assert json.loads(recebida["Body"])["assunto"] == "cartoes"  # raw: o corpo chega sem o envelope do SNS
    assert mensagens(transporte.sqs, filas["pix"]) == mensagens(transporte.sqs, filas["conta"]) == []


async def test_worker_responde_na_correlacao_e_apaga_a_mensagem(transporte, filas, worker):
    w = worker(AIMessage("Ana, seu saldo é R$ 2.350,00."))
    # uma rodada só, até apagar a mensagem; o pedido publica enquanto ela espera (long polling)
    resposta, _ = await asyncio.gather(transporte.pedir(corpo("conta", "Qual meu saldo?")), w.rodada(filas["conta"]))

    assert resposta["parte"]["texto"] == "Ana, seu saldo é R$ 2.350,00."
    assert await transporte.guardada("t1:conta:tarefa:0") == resposta  # o nó que rodar de novo lê daqui
    assert mensagens(transporte.sqs, filas["conta"]) == []


@pytest.fixture(scope="module")
def spans() -> InMemorySpanExporter:
    exportador = InMemorySpanExporter()
    provedor = TracerProvider()
    provedor.add_span_processor(SimpleSpanProcessor(exportador))
    trace.set_tracer_provider(provedor)  # o global vale para o processo todo; só este teste o liga
    return exportador


async def test_worker_continua_o_trace_da_api(transporte, filas, worker, spans):
    w = worker(AIMessage("Ana, seu saldo é R$ 2.350,00."))
    rodada = asyncio.create_task(w.rodada(filas["conta"]))  # criada fora do span da API: o contexto vai no pedido
    with tracer.start_as_current_span("POST /api/atendimentos/{id}/mensagens") as api:
        await transporte.pedir(corpo("conta", "Qual meu saldo?"))
    await rodada

    [especialista] = [s for s in spans.get_finished_spans() if s.name == "especialista conta"]
    assert especialista.context.trace_id == api.get_span_context().trace_id
    assert especialista.parent.span_id == api.get_span_context().span_id
    assert especialista.kind == trace.SpanKind.CONSUMER


async def test_falha_vai_para_a_dlq_depois_das_tentativas(transporte, filas, worker):
    w = worker(AIMessage("nunca chega aqui"))
    await transporte.publicar(corpo("pix", "Quero o meu Pix de volta", cliente_id="c-nao-existe"))
    for _ in range(4):  # três recebimentos que falham; no quarto, o SQS já moveu para a DLQ
        await w.rodada(filas["pix"])

    dlq = transporte.sqs.get_queue_url(QueueName="copiloto-pix-dlq")["QueueUrl"]
    assert len(mensagens(transporte.sqs, dlq)) == 1
    assert mensagens(transporte.sqs, filas["pix"]) == []
    assert await transporte.guardada("t1:pix:tarefa:0") is None


async def test_pedido_repetido_nao_chama_o_modelo_de_novo(transporte, filas, worker, store):
    # um roteiro só com a chamada sensível: se o worker chamasse o modelo de novo, o roteiro acabaria
    w = worker(chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"))
    pedido = corpo("cartoes", "Perdi meu cartão")
    async with rodando(w, filas):
        primeira = await transporte.pedir(pedido)
        await transporte.redis.flushall()  # o Redis esqueceu: vale a cópia do store
        do_store = await transporte.pedir(pedido)
        await transporte.redis.flushall()
        await store.adelete(RESPOSTAS, "t1:cartoes:tarefa:0")  # o worker caiu antes de guardar: vale o checkpointer
        do_checkpointer = await transporte.pedir(pedido)

    assert primeira == do_store == do_checkpointer
    assert primeira["pausa"]["action_requests"][0]["name"] == "bloquear_cartao"


async def test_grafo_com_especialistas_remotos_pausa_e_retoma(
    transporte, filas, worker, store, banco, ana, monkeypatch
):
    # a ligação que o montar_grafo ganha no modo remoto: o nó de cada especialista passa a ser o remoto
    monkeypatch.setattr(montagem, "no_especialista", lambda assunto, *_: no_especialista_remoto(assunto, transporte))
    grafo = montagem.montar_grafo(modelo=modelo(), banco=banco, store=store, checkpointer=InMemorySaver())
    w = worker(
        chamada("bloquear_cartao", final_cartao="4821", motivo="roubo"),
        chamada("abrir_contestacao", transacao_id="t-1002", motivo="não reconheço"),
        AIMessage("Ana, bloqueei o cartão e abri a contestação da compra."),
    )
    config = {"configurable": {"thread_id": "t1"}}
    entrada = {"messages": [HumanMessage("Roubaram meu cartão e fizeram uma compra")]}
    registro = RegistroNoStore(store)

    async with rodando(w, filas):
        await grafo.ainvoke(entrada, config, context=ana)
        # duas pausas seguidas no agente do worker; a API lê e responde cada uma como no modo local
        for acao in ("bloquear_cartao", "abrir_contestacao"):
            pendente = pendencia(await grafo.aget_state(config))
            assert [(a["nome"], a["especialista"]) for a in pendente["acoes"]] == [(acao, "cartoes")]
            decisoes = [(a, {"type": "approve"}) for a in pendente["acoes"]]
            await grafo.ainvoke(Command(resume=retomada(decisoes)), config, context=ana)

    (pausa,) = (await grafo.aget_state(config)).interrupts
    assert pausa.value["tipo"] == "revisao"
    assert pausa.value["sugestao"] == "Ana, bloqueei o cartão e abri a contestação da compra."
    assert registro.buscar("c-001", "bloqueio", "4821") is not None
    assert registro.buscar("c-001", "contestacao", "t-1002") is not None


def com_uso(mensagem: AIMessage) -> AIMessage:
    """Com uso e modelo, para a chamada entrar no consumo."""
    mensagem.usage_metadata = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100}
    mensagem.response_metadata = {"model_name": "global.amazon.nova-2-lite-v1:0"}
    return mensagem


async def eventos(grafo, entrada, contexto, atendimento_id: str) -> list[tuple[str, dict]]:
    return [(e.event, e.data) async for e in executar(grafo, entrada, contexto, atendimento_id)]


def grafo_remoto(transporte, banco, store, monkeypatch):
    monkeypatch.setattr(montagem, "no_especialista", lambda assunto, *_: no_especialista_remoto(assunto, transporte))
    return montagem.montar_grafo(modelo=modelo(), banco=banco, store=store, checkpointer=InMemorySaver())


async def test_painel_e_consumo_do_remoto_iguais_aos_do_local(
    transporte, filas, worker, montar, store, banco, ana, monkeypatch
):
    def roteiro():  # só leitura: as duas execuções veem o mesmo banco
        return [com_uso(chamada("listar_cartoes")), com_uso(AIMessage("Ana, seus cartões estão ativos."))]

    entrada = {"messages": [HumanMessage("Perdi meu cartão")]}
    local = await eventos(montar(roteiro()), entrada, ana, "local")
    grafo = grafo_remoto(transporte, banco, store, monkeypatch)
    async with rodando(worker(*roteiro()), filas):
        remoto = await eventos(grafo, entrada, ana, "remoto")

    assert remoto == local
    assert [d["etapa"] for e, d in remoto if e == "passo"] == ["triagem", "ferramenta", "resultado", "sugestao"]
    assert "".join(d["texto"] for e, d in remoto if e == "texto") == "Ana, seus cartões estão ativos."
    assert dict(remoto)["consumo"]["tokens_entrada"] == 2000  # as duas chamadas do worker


async def test_retomada_no_remoto_nao_repete_passo_nem_consumo(
    transporte, filas, worker, store, banco, ana, monkeypatch
):
    grafo = grafo_remoto(transporte, banco, store, monkeypatch)
    w = worker(
        com_uso(chamada("bloquear_cartao", final_cartao="4821", motivo="perdi")),
        com_uso(AIMessage("Ana, bloqueei o cartão final 4821.")),
    )
    async with rodando(w, filas):
        primeira = await eventos(grafo, {"messages": [HumanMessage("Perdi meu cartão")]}, ana, "t1")
        decisoes = [(a, {"type": "approve"}) for a in dict(primeira)["pendente"]["acoes"]]
        # o nó roda de novo desde o início: a pausa do passo 0 volta do Redis, sem avisos
        segunda = await eventos(grafo, Command(resume=retomada(decisoes)), ana, "t1")

    passos = [(d["etapa"], d.get("nome")) for e, d in primeira + segunda if e == "passo"]
    assert passos == [
        ("triagem", None),
        ("ferramenta", "bloquear_cartao"),
        ("resultado", "bloquear_cartao"),
        ("sugestao", None),
    ]
    assert dict(primeira)["consumo"]["tokens_entrada"] == 1000
    assert dict(segunda)["consumo"]["tokens_entrada"] == 2000  # o total do atendimento: cada chamada uma vez
    assert await consumo_do_atendimento(store, "t1") == dict(segunda)["consumo"]


async def test_pedido_repetido_nao_avisa_de_novo(transporte, filas, worker):
    w = worker(com_uso(chamada("listar_cartoes")), com_uso(AIMessage("Ana, seus cartões estão ativos.")))
    pedido = corpo("cartoes", "Perdi meu cartão")
    primeiros, repetidos = [], []
    async with rodando(w, filas):
        await transporte.pedir(pedido, primeiros.append)
        await transporte.redis.flushall()  # o pedido passa pela fila de novo; o worker responde do store
        await transporte.pedir(pedido, repetidos.append)

    assert [a["passo"]["etapa"] for a in primeiros if "passo" in a] == ["ferramenta", "resultado"]
    assert (
        primeiros[-1]["consumo"]["global.amazon.nova-2-lite-v1:0"]["input_tokens"] == 2000
    )  # por último, as duas chamadas
    assert repetidos == []


async def test_pedido_em_andamento_em_outro_worker_nao_chama_o_modelo(transporte, filas, worker):
    # um modelo sem roteiro: se este worker rodasse o agente, o modelo falso falharia
    w = worker()
    await transporte.travar("t1:conta:tarefa:0", "outro-worker")  # a visibilidade venceu com o outro ainda rodando
    await transporte.publicar(corpo("conta", "Qual meu saldo?"))
    await w.rodada(filas["conta"])

    assert mensagens(transporte.sqs, filas["conta"]) == []  # a cópia sai da fila: quem tem a trava responde
    assert await transporte.guardada("t1:conta:tarefa:0") is None
    assert await transporte.redis.get("copiloto:trava:t1:conta:tarefa:0") == b"outro-worker"  # a trava não é dele


async def test_trava_solta_depois_da_resposta(transporte, filas, worker):
    w = worker(AIMessage("Ana, seu saldo é R$ 2.350,00."))
    await asyncio.gather(transporte.pedir(corpo("conta", "Qual meu saldo?")), w.rodada(filas["conta"]))
    assert await transporte.redis.get("copiloto:trava:t1:conta:tarefa:0") is None


async def test_sigterm_termina_o_pedido_que_pegou_e_para(transporte, filas, worker, monkeypatch):
    atender = Worker.atender

    async def sigterm_no_meio(self, corpo):
        self.encerrar()  # o ECS para a tarefa com o agente rodando
        await atender(self, corpo)

    monkeypatch.setattr(Worker, "atender", sigterm_no_meio)
    w = worker(AIMessage("Ana, seu saldo é R$ 2.350,00."))
    consumo = asyncio.create_task(w.consumir({"conta": filas["conta"]}))
    resposta = await transporte.pedir(corpo("conta", "Qual meu saldo?"))
    await asyncio.wait_for(consumo, 5)  # o worker para sozinho, sem cancelamento

    assert resposta["parte"]["texto"] == "Ana, seu saldo é R$ 2.350,00."
    assert mensagens(transporte.sqs, filas["conta"]) == []  # terminou e apagou


async def test_sigterm_devolve_na_hora_o_que_chegou_depois(transporte, worker):
    # uma fila com visibilidade, como a da AWS: sem a devolução, a mensagem sumiria por 60 s
    (url,) = criar_filas(transporte.sns, transporte.sqs, transporte.topico_arn, "lenta-", ["conta"], 60).values()
    w = worker()  # sem roteiro: nada roda depois do SIGTERM
    w.encerrar()
    await transporte.publicar(corpo("conta", "Qual meu saldo?"))
    await w.rodada(url)  # a leitura que já estava em andamento quando o SIGTERM chegou

    assert len(mensagens(transporte.sqs, url)) == 1  # voltou na hora para outro worker
