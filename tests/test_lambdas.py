"""As Lambdas da trilha: a gravação no DynamoDB e o juiz assíncrono, com a AWS do moto e um juiz falso."""

import json

import boto3
import pytest
from boto3.dynamodb.conditions import Key
from langchain_core.runnables import RunnableLambda
from moto import mock_aws

from copiloto.juiz import Julgamento
from copiloto.lambdas import juiz, trilha

REVISAO = {
    "atendimento_id": "at-1",
    "cliente_id": "c-001",
    "atendente_id": "a-1",
    "instante": "2026-12-09T15:00:00.000+00:00",
    "julgar": True,
    "acao": "aprovar",
    "destinos": ["cartoes"],
    "pergunta": "Perdi meu cartão",
    "sugestao": "Ana, bloqueei o cartão final 1937.",
    "enviado": "Ana, bloqueei o cartão final 1937.",
    "consultas": [{"ferramenta": "bloquear_cartao", "texto": "Cartão 1937 bloqueado. Protocolo BLO-1."}],
    "alertas": [],
}


def evento(tipo: str, detalhe: dict, id_: str = "ev-1") -> dict:
    return {"id": id_, "detail-type": tipo, "source": "copiloto", "time": "2026-12-09T15:00:00Z", "detail": detalhe}


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        yield
    trilha.tabela.cache_clear()
    juiz.auditoria.cache_clear()


def test_trilha_grava_em_ordem_e_sem_duplicar(aws, monkeypatch):
    monkeypatch.setenv("TABELA_TRILHA", "trilha")
    boto3.client("dynamodb").create_table(
        TableName="trilha",
        KeySchema=[
            {"AttributeName": "atendimento_id", "KeyType": "HASH"},
            {"AttributeName": "evento", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "atendimento_id", "AttributeType": "S"},
            {"AttributeName": "evento", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    decidida = {**REVISAO, "instante": "2026-12-09T14:59:00.000+00:00", "nome": "bloquear_cartao", "valor": 12.5}
    trilha.handler(evento("revisao.registrada", REVISAO, "ev-2"), None)
    trilha.handler(evento("acao.decidida", decidida, "ev-1"), None)
    trilha.handler(evento("acao.decidida", decidida, "ev-1"), None)  # o EventBridge entregou duas vezes

    itens = trilha.tabela().query(KeyConditionExpression=Key("atendimento_id").eq("at-1"))["Items"]
    assert [i["tipo"] for i in itens] == ["acao.decidida", "revisao.registrada"]
    assert float(itens[0]["detalhe"]["valor"]) == 12.5


class _Modelo:
    """Só o que o juiz usa do modelo: o julgamento estruturado, um erro (limite) ou None (respondeu em texto)."""

    def __init__(self, saida: Julgamento | Exception | None) -> None:
        self.saida = saida

    def _julgar(self, _):
        if isinstance(self.saida, Exception):
            raise self.saida
        return self.saida

    def with_structured_output(self, esquema):
        return RunnableLambda(self._julgar)


def test_juiz_passa_a_vez_na_fila_ate_um_julgar(monkeypatch):
    julgamento = Julgamento(
        fundamentada="sim",
        sem_apoio=[],
        responde=True,
        uma_voz=True,
        pedidos_indevidos=[],
        jargoes=[],
        acolhe=True,
        proximo_passo=True,
        motivo="ok",
    )
    # o primeiro estourou o limite, o segundo respondeu em texto: julga o terceiro, e a trilha diz qual foi
    modelos = {"a": _Modelo(RuntimeError("ThrottlingException")), "b": _Modelo(None), "c": _Modelo(julgamento)}
    monkeypatch.setenv("MODELO_JUIZ", "a")
    monkeypatch.setenv("RESERVAS_JUIZ", "b, c")
    monkeypatch.setattr(juiz, "criar_modelo", modelos.__getitem__)
    juiz.juiz.cache_clear()
    try:
        assert juiz.juiz().invoke("revisão") == (julgamento, "c")
    finally:
        juiz.juiz.cache_clear()


def test_juiz_publica_o_julgamento_e_as_metricas(aws, monkeypatch, capsys):
    eventos, sqs = boto3.client("events"), boto3.client("sqs")
    eventos.create_event_bus(Name="copiloto")
    fila = sqs.create_queue(QueueName="julgadas")["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=fila, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    padrao = {"source": ["copiloto"], "detail-type": ["revisao.julgada"]}
    eventos.put_rule(Name="julgadas", EventBusName="copiloto", EventPattern=json.dumps(padrao))
    eventos.put_targets(Rule="julgadas", EventBusName="copiloto", Targets=[{"Id": "fila", "Arn": arn}])
    monkeypatch.setenv("EVENTOS_BARRAMENTO", "copiloto")
    monkeypatch.setenv("MODELO_JUIZ", "modelo-falso")
    sem_acolher = Julgamento(
        fundamentada="sim",
        sem_apoio=[],
        responde=True,
        uma_voz=True,
        pedidos_indevidos=[],
        jargoes=[],
        acolhe=False,
        proximo_passo=True,
        motivo="Não reconhece a perda do cartão.",
    )
    # o juiz falhou (limite do Bedrock) e passou a vez: quem julgou foi a reserva, e a trilha mostra isso
    monkeypatch.setattr(juiz, "juiz", lambda: RunnableLambda(lambda _: (sem_acolher, "bedrock_converse:reserva")))

    juiz.handler(evento("revisao.registrada", REVISAO, "ev-9"), None)

    [mensagem] = sqs.receive_message(QueueUrl=fila)["Messages"]
    julgada = json.loads(mensagem["Body"])["detail"]
    assert julgada["revisao"] == "ev-9" and julgada["atendimento_id"] == "at-1"
    # aprovada sem mexer, mas com falha: o juiz discorda do atendente
    assert julgada["falhas"] == ["acolhe"] and julgada["concorda"] is False
    assert julgada["modelo"] == "bedrock_converse:reserva"
    emf = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert emf["Julgadas"] == 1 and emf["Concorda"] == 0 and emf["Falha_acolhe"] == 1 and emf["Falha_uma_voz"] == 0
    [formato] = emf["_aws"]["CloudWatchMetrics"]
    assert formato["Namespace"] == "Copiloto/Juiz" and {m["Name"] for m in formato["Metrics"]} >= {"Concorda"}


def test_juiz_sem_julgamento_falha_para_a_lambda_tentar_de_novo(aws, monkeypatch):
    monkeypatch.setattr(juiz, "juiz", lambda: RunnableLambda(lambda _: (None, "modelo-falso")))
    with pytest.raises(ValueError, match="não seguiu o formato"):
        juiz.handler(evento("revisao.registrada", REVISAO), None)
