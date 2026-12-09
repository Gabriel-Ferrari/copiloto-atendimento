"""Registro de ações: o que o copiloto já fez por cliente (bloqueios, contestações, devoluções).

Serve para não repetir uma ação, mesmo que o pedido chegue de novo em outro atendimento ou em dois workers ao mesmo
tempo. A decisão usa a chave exata (cliente, tipo e referência): a busca por significado sempre devolve algo
parecido, e isso não serve para responder "já fiz ou não fiz?".

Na AWS, o registro fica no DynamoDB, com escrita condicional: das duas chamadas que chegam juntas, uma grava e a outra
recebe o protocolo da primeira. No uso local e nos testes, fica no store do LangGraph.
"""

import asyncio
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

import boto3
from botocore.exceptions import ClientError
from langgraph.store.base import BaseStore


class RegistroDeAcoes(Protocol):
    def buscar(self, cliente_id: str, tipo: str, referencia: str) -> dict[str, Any] | None: ...

    def registrar(self, cliente_id: str, tipo: str, referencia: str, **dados: Any) -> dict[str, Any]:
        """Grava a ação uma vez só. Se ela já existe, devolve a que existe, com o protocolo dela."""
        ...

    async def listar(self, cliente_id: str) -> list[dict[str, Any]]: ...


def _nova(tipo: str, referencia: str, dados: dict[str, Any]) -> dict[str, Any]:
    return {
        "tipo": tipo,
        "referencia": referencia,
        "protocolo": f"{tipo[:3].upper()}-{uuid4().hex[:8].upper()}",
        "criado_em": datetime.now(UTC).isoformat(timespec="seconds"),
        **dados,
    }


def _ns(cliente_id: str) -> tuple[str, ...]:
    return ("clientes", cliente_id, "acoes")


class RegistroNoStore:
    def __init__(self, store: BaseStore) -> None:
        self._store = store

    def buscar(self, cliente_id: str, tipo: str, referencia: str) -> dict[str, Any] | None:
        itens = self._store.search(_ns(cliente_id), filter={"tipo": tipo, "referencia": referencia}, limit=1)
        return itens[0].value if itens else None

    def registrar(self, cliente_id: str, tipo: str, referencia: str, **dados: Any) -> dict[str, Any]:
        # shortcut: buscar e gravar não é atômico; com dois workers, usar o RegistroNoDynamo (escrita condicional)
        if feita := self.buscar(cliente_id, tipo, referencia):
            return feita
        acao = _nova(tipo, referencia, dados)
        self._store.put(_ns(cliente_id), acao["protocolo"], acao, index=False)
        return acao

    async def listar(self, cliente_id: str) -> list[dict[str, Any]]:
        return [i.value for i in await self._store.asearch(_ns(cliente_id), limit=50)]


class RegistroNoDynamo:
    """Uma tabela com o cliente na chave de partição e `tipo#referencia` na de ordenação (a tabela do CDK)."""

    def __init__(self, tabela: Any) -> None:  # uma Table do boto3
        self._tabela = tabela

    @staticmethod
    def _chave(cliente_id: str, tipo: str, referencia: str) -> dict[str, str]:
        return {"cliente_id": cliente_id, "acao": f"{tipo}#{referencia}"}

    @staticmethod
    def _sem_chave(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k not in ("cliente_id", "acao")}

    def buscar(self, cliente_id: str, tipo: str, referencia: str) -> dict[str, Any] | None:
        # leitura forte: logo depois de outro worker gravar, a ação já aparece
        resposta = self._tabela.get_item(Key=self._chave(cliente_id, tipo, referencia), ConsistentRead=True)
        return self._sem_chave(resposta["Item"]) if "Item" in resposta else None

    def registrar(self, cliente_id: str, tipo: str, referencia: str, **dados: Any) -> dict[str, Any]:
        acao = _nova(tipo, referencia, dados)
        try:
            self._tabela.put_item(
                Item={**self._chave(cliente_id, tipo, referencia), **acao},
                ConditionExpression="attribute_not_exists(acao)",  # só grava se ninguém gravou antes
            )
        except ClientError as erro:
            if erro.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            return self.buscar(cliente_id, tipo, referencia) or acao  # outro gravou primeiro: vale o protocolo dele
        return acao

    async def listar(self, cliente_id: str) -> list[dict[str, Any]]:
        resposta = await asyncio.to_thread(
            self._tabela.query,
            KeyConditionExpression="cliente_id = :c",
            ExpressionAttributeValues={":c": cliente_id},
            Limit=50,
        )
        return [self._sem_chave(i) for i in resposta["Items"]]


def abrir_registro(store: BaseStore, tabela: str | None, emulador: str | None = None) -> RegistroDeAcoes:
    """Com `tabela`, o DynamoDB; sem ela, o store. Com `emulador` (o moto do `make filas`), a tabela nasce lá."""
    if not tabela:
        return RegistroNoStore(store)
    falso = {"region_name": "us-east-1", "aws_access_key_id": "emulador", "aws_secret_access_key": "emulador"}
    dynamo = boto3.resource("dynamodb", **({"endpoint_url": emulador, **falso} if emulador else {}))
    if emulador and tabela not in [t.name for t in dynamo.tables.all()]:
        criar_tabela(dynamo, tabela)
    return RegistroNoDynamo(dynamo.Table(tabela))


def criar_tabela(dynamo: Any, nome: str) -> None:
    """No emulador e nos testes; na AWS, quem cria é o CDK (infra/lib/acoes.ts), com as mesmas chaves."""
    dynamo.create_table(
        TableName=nome,
        KeySchema=[{"AttributeName": "cliente_id", "KeyType": "HASH"}, {"AttributeName": "acao", "KeyType": "RANGE"}],
        AttributeDefinitions=[
            {"AttributeName": "cliente_id", "AttributeType": "S"},
            {"AttributeName": "acao", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
