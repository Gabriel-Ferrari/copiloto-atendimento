"""A trilha de auditoria: os eventos que a API publica e a entrega no EventBridge (moto)."""

import json
from contextlib import asynccontextmanager, contextmanager

import boto3
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from moto import mock_aws

from copiloto.api.app import criar_app
from copiloto.auditoria import AuditoriaNoEventBridge, Trilha, abrir_auditoria
from copiloto.dependencias import Dependencias
from copiloto.dominio import Contexto
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.registro import RegistroNoStore

from .conftest import chamada, modelo


class Gravador:
    def __init__(self) -> None:
        self.eventos: list[tuple[str, dict]] = []

    def publicar(self, tipo: str, detalhe: dict) -> None:
        self.eventos.append((tipo, detalhe))


@pytest.fixture
def abrir_http(store, banco):
    @contextmanager
    def abrir(respostas=()):
        gravador = Gravador()

        @asynccontextmanager
        async def falsas():
            grafo = montar_grafo(modelo=modelo(respostas), banco=banco, store=store, checkpointer=InMemorySaver())
            yield Dependencias(
                grafo=grafo, banco=banco, store=store, registro=RegistroNoStore(store), auditoria=gravador
            )

        with TestClient(criar_app(falsas)) as http:
            yield http, gravador

    return abrir


def _atendimento(http) -> str:
    return f"/api/atendimentos/{http.post('/api/atendimentos', json={'cliente_id': 'c-001'}).json()['id']}"


def test_acao_proposta_corrigida_executada_e_revisada(abrir_http):
    roteiro = [chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"), AIMessage("Ana, bloqueei o 1937.")]
    with abrir_http(roteiro) as (http, gravador):
        base = _atendimento(http)
        http.post(f"{base}/mensagens", json={"texto": "Perdi meu cartão de débito"})
        http.post(f"{base}/acoes", json={"decisoes": [{"type": "edit", "args": {"final_cartao": "1937"}}]})
        http.post(f"{base}/revisao", json={"acao": "aprovar"})

    tipos = [t for t, _ in gravador.eventos]
    assert tipos == ["acao.proposta", "acao.decidida", "acao.executada", "revisao.registrada"]
    proposta, decidida, executada, revisao = (d for _, d in gravador.eventos)
    assert proposta["args"]["final_cartao"] == "4821" and proposta["especialista"] == "cartoes"
    # a trilha mostra o que rodou de fato: os dados corrigidos pelo atendente, não os que o modelo propôs
    assert decidida["decisao"] == "edit" and decidida["args"]["final_cartao"] == "1937"
    assert "Protocolo BLO-" in executada["resultado"]
    assert revisao["julgar"] is True and revisao["acao"] == "aprovar"
    assert revisao["sugestao"] == "Ana, bloqueei o 1937." and revisao["consultas"]
    # todo evento diz de qual atendimento, cliente e atendente ele é
    assert {d["atendimento_id"] for _, d in gravador.eventos} == {base.rsplit("/", 1)[1]}
    assert all(d["cliente_id"] and d["atendente_id"] and d["instante"] for _, d in gravador.eventos)


def test_acao_recusada_nao_vira_execucao(abrir_http):
    roteiro = [chamada("bloquear_cartao", final_cartao="4821", motivo="perdi"), AIMessage("Ana, não bloqueei.")]
    with abrir_http(roteiro) as (http, gravador):
        base = _atendimento(http)
        http.post(f"{base}/mensagens", json={"texto": "Perdi meu cartão de débito"})
        http.post(f"{base}/acoes", json={"decisoes": [{"type": "reject", "message": "cliente desistiu"}]})

    assert [t for t, _ in gravador.eventos] == ["acao.proposta", "acao.decidida"]
    assert gravador.eventos[1][1]["motivo"] == "cliente desistiu"


def test_resposta_fixa_vai_para_a_trilha_sem_ir_ao_juiz(abrir_http):
    with abrir_http() as (http, gravador):
        base = _atendimento(http)
        http.post(f"{base}/mensagens", json={"texto": "Caí num golpe"})
        http.post(f"{base}/revisao", json={"acao": "descartar"})

    [(tipo, revisao)] = gravador.eventos
    assert tipo == "revisao.registrada" and revisao["julgar"] is False and revisao["enviado"] is None


async def test_falha_na_publicacao_nao_derruba_o_atendimento(caplog):
    class Fora:
        def publicar(self, tipo, detalhe):
            raise ConnectionError("EventBridge fora do ar")

    await Trilha(Fora(), Contexto("c-001", "a-1"), "at-1").publicar("acao.proposta", nome="bloquear_cartao")
    assert "Falha ao publicar acao.proposta" in caplog.text


async def test_consultas_grandes_saem_do_evento():
    gravador = Gravador()
    consultas = [{"ferramenta": "buscar_conhecimento", "texto": "x" * 300_000}]
    await Trilha(gravador, Contexto("c-001", "a-1"), "at-1").revisao({"consultas": consultas}, julgar=True)
    [(_, detalhe)] = gravador.eventos
    assert detalhe["consultas"] == [] and detalhe["consultas_cortadas"] is True and detalhe["julgar"] is False


@mock_aws
def test_evento_chega_pelo_barramento_com_fonte_e_tipo():
    eventos, sqs = boto3.client("events", region_name="us-east-1"), boto3.client("sqs", region_name="us-east-1")
    eventos.create_event_bus(Name="copiloto")
    fila = sqs.create_queue(QueueName="trilha")["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=fila, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    eventos.put_rule(Name="tudo", EventBusName="copiloto", EventPattern=json.dumps({"source": ["copiloto"]}))
    eventos.put_targets(Rule="tudo", EventBusName="copiloto", Targets=[{"Id": "fila", "Arn": arn}])

    AuditoriaNoEventBridge(eventos, "copiloto").publicar("acao.decidida", {"nome": "bloquear_cartao", "valor": 1.5})

    [mensagem] = sqs.receive_message(QueueUrl=fila)["Messages"]
    entregue = json.loads(mensagem["Body"])
    assert entregue["source"] == "copiloto" and entregue["detail-type"] == "acao.decidida"
    assert entregue["detail"] == {"nome": "bloquear_cartao", "valor": 1.5}


def test_sem_barramento_a_trilha_fica_no_log():
    assert type(abrir_auditoria(None)).__name__ == "AuditoriaNoLog"
