"""Lambda da trilha de auditoria: cada evento do barramento do copiloto vira um item no DynamoDB.

A chave é o atendimento e `instante#tipo#id do evento`: a trilha de um atendimento sai em ordem numa consulta só. O
EventBridge entrega cada evento pelo menos uma vez; o repetido regrava o mesmo item, sem duplicar.
"""

import json
import os
from decimal import Decimal
from functools import cache
from typing import Any

import boto3


@cache
def tabela() -> Any:
    return boto3.resource("dynamodb").Table(os.environ["TABELA_TRILHA"])


def handler(evento: dict[str, Any], _contexto: Any) -> None:
    detalhe = evento["detail"]
    tabela().put_item(
        Item={
            "atendimento_id": detalhe["atendimento_id"],
            "evento": f"{detalhe['instante']}#{evento['detail-type']}#{evento['id']}",
            "tipo": evento["detail-type"],
            "detalhe": json.loads(json.dumps(detalhe), parse_float=Decimal),  # o DynamoDB não aceita float
        }
    )
