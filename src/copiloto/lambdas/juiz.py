"""Lambda do juiz assíncrono: julga cada revisão logo depois da decisão do atendente, fora do caminho dele.

Recebe do barramento as `revisao.registrada` que passaram pelo modelo, roda o mesmo juiz do eval (`copiloto.juiz`) e
publica `revisao.julgada` no barramento: a Lambda da trilha grava o julgamento junto com o resto do atendimento. As
métricas saem no formato EMF do CloudWatch (uma linha de JSON no log, sem chamada à API): a concordância com o
atendente e quantas sugestões falham em cada critério, no painel.
"""

import json
import os
import sys
import time
from datetime import UTC, datetime
from functools import cache
from typing import Any

import boto3
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable, RunnableLambda

from copiloto.agentes.fila import exigir_formato
from copiloto.auditoria import JULGADA, AuditoriaNoEventBridge
from copiloto.dependencias import criar_modelo
from copiloto.juiz import CRITERIOS, Julgamento, concorda, detalhes, mensagens

NAMESPACE = "Copiloto/Juiz"


def com_nome(modelo: BaseChatModel, nome: str) -> Runnable:
    """O julgamento e o modelo que julgou: com a reserva, a trilha diz de qual dos dois veio."""
    # julgamento vazio (o modelo respondeu em texto) é erro: a fila passa a vez ao próximo
    estruturado = modelo.with_structured_output(Julgamento) | RunnableLambda(exigir_formato)
    return estruturado | RunnableLambda(lambda julgamento: (julgamento, nome))


@cache
def juiz() -> Runnable:
    """O `MODELO_JUIZ` e, se ele falhar (limite, alta demanda, julgamento fora do formato), as `RESERVAS_JUIZ`, em
    ordem e na hora: o `criar_modelo` não repete o pedido no SDK."""
    if segredo := os.environ.get("SEGREDO_CHAVES"):  # a chave do Gemini vem do Secrets Manager, nunca do template
        chaves = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=segredo)["SecretString"])
        os.environ["GOOGLE_API_KEY"] = chaves["GOOGLE_API_KEY"]
    reservas = os.environ.get("RESERVAS_JUIZ", "").split(",")
    nomes = [os.environ["MODELO_JUIZ"], *filter(None, (n.strip() for n in reservas))]
    principal, *reservas = [com_nome(criar_modelo(nome), nome) for nome in nomes]
    return principal.with_fallbacks(reservas).with_retry(stop_after_attempt=3)


@cache
def auditoria() -> AuditoriaNoEventBridge:
    return AuditoriaNoEventBridge(boto3.client("events"), os.environ["EVENTOS_BARRAMENTO"])


def metricas(falhas: list[str], acao: str, modelo: str) -> dict[str, Any]:
    """Uma linha EMF: o CloudWatch tira as métricas do log da Lambda. A média de `Concorda` é a concordância. O modelo
    vai como propriedade, não como dimensão: aparece no Logs Insights sem dividir os gráficos."""
    valores = {"Julgadas": 1, "Concorda": int(concorda(acao, not falhas))}
    valores |= {f"Falha_{c}": int(c in falhas) for c in CRITERIOS}
    formato = {"Namespace": NAMESPACE, "Dimensions": [[]], "Metrics": [{"Name": n, "Unit": "Count"} for n in valores]}
    return {"_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [formato]}, "Modelo": modelo, **valores}


def handler(evento: dict[str, Any], _contexto: Any) -> None:
    revisao = evento["detail"]
    julgamento, modelo = juiz().invoke(mensagens(revisao))
    if julgamento is None:  # o modelo não seguiu o formato: a Lambda tenta de novo e, depois, vai para a DLQ
        raise ValueError("Sem julgamento: o modelo não seguiu o formato.")
    falhas = julgamento.falhas()
    auditoria().publicar(
        JULGADA,
        {
            "atendimento_id": revisao["atendimento_id"],
            "cliente_id": revisao["cliente_id"],
            "atendente_id": revisao["atendente_id"],
            "instante": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "revisao": evento["id"],  # o evento julgado, na trilha
            "acao": revisao["acao"],
            "falhas": falhas,
            "detalhes": detalhes(julgamento),
            "concorda": concorda(revisao["acao"], not falhas),
            "motivo": julgamento.motivo,
            "modelo": modelo,
        },
    )
    sys.stdout.write(json.dumps(metricas(falhas, revisao["acao"], modelo)) + "\n")
