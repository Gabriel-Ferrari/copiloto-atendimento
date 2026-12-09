"""O caminho entre o grafo e os workers: o pedido vai pelo SNS e a resposta volta pelo Redis.

O nó publica no tópico com o atributo `assunto`; cada especialista tem uma fila SQS inscrita com filtro nesse
atributo e uma DLQ. O worker guarda a resposta no Redis e publica no canal da correlação, onde o nó espera.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import boto3
from langchain_core.messages import messages_from_dict, messages_to_dict
from redis.asyncio import Redis
from redis.asyncio.cluster import RedisCluster

from copiloto.config import Configuracoes
from copiloto.rastreio import contexto_atual

TENTATIVAS = 3  # recebimentos de uma mensagem antes de ela ir para a DLQ
# a cópia no Redis só poupa a ida à fila quando o nó roda de novo; a que vale fica no store do worker
GUARDA_SEGUNDOS = 24 * 3600
# a trava de um pedido em andamento: a visibilidade da fila na AWS (filas.ts), mais que o nó espera (120 s). Se o worker
# cair, ela vence sozinha
TRAVA_SEGUNDOS = 300


def correlacao(corpo: Mapping[str, Any]) -> str:
    """Um pedido do nó ao worker: a conversa (atendimento e tarefa do nó) e o passo (0 é a resposta, 1 em diante é a
    retomada depois de cada pausa). O nó que roda de novo repete as mesmas correlações."""
    return f"{corpo['conversa']}:{corpo['passo']}"


def pedido_para_json(pedido: Mapping[str, Any]) -> dict[str, Any]:
    return {**pedido, "messages": messages_to_dict(pedido["messages"])}


def pedido_do_json(dados: Mapping[str, Any]) -> dict[str, Any]:
    return {**dados, "messages": messages_from_dict(dados["messages"])}


@dataclass(frozen=True)
class Transporte:
    sns: Any  # clientes do boto3
    sqs: Any
    redis: Redis | RedisCluster
    topico_arn: str
    espera: float  # segundos

    async def publicar(self, corpo: dict[str, Any]) -> None:
        # shortcut: boto3 é síncrono e roda numa thread; com muito volume, trocar por aiobotocore
        await asyncio.to_thread(
            self.sns.publish,
            TopicArn=self.topico_arn,
            Message=json.dumps({**corpo, "rastreio": contexto_atual()}),  # o worker continua o trace da API
            MessageAttributes={"assunto": {"DataType": "String", "StringValue": corpo["assunto"]}},
        )

    async def pedir(
        self, corpo: dict[str, Any], ao_vivo: Callable[[dict[str, Any]], None] = lambda _: None
    ) -> dict[str, Any]:
        """Publica o pedido e espera a resposta do worker: `{"parte": ...}` ou `{"pausa": ...}`. O que o worker avisa
        antes dela (passos, rascunho e consumo do agente) vai para `ao_vivo`."""
        chave = correlacao(corpo)
        async with self.redis.pubsub() as inscricao:
            await inscricao.subscribe(
                _canal(chave)
            )  # antes de publicar: a resposta não pode chegar sem ninguém ouvindo
            if pronta := await self.guardada(chave):  # o nó rodando de novo: o worker já respondeu
                return pronta
            await self.publicar(corpo)
            try:
                async with asyncio.timeout(self.espera):
                    async for mensagem in inscricao.listen():
                        if mensagem["type"] != "message":
                            continue
                        dados = json.loads(mensagem["data"])
                        if "parte" in dados or "pausa" in dados:
                            return dados
                        ao_vivo(dados)
            except TimeoutError:
                raise TimeoutError(f"{corpo['assunto']}: o worker não respondeu em {self.espera:.0f} s") from None
        raise ConnectionError("o canal de respostas fechou antes da resposta")

    async def guardada(self, chave: str) -> dict[str, Any] | None:
        dados = await self.redis.get(f"copiloto:resposta:{chave}")
        return json.loads(dados) if dados else None

    async def responder(self, chave: str, resposta: dict[str, Any]) -> None:
        dados = json.dumps(resposta)
        await self.redis.set(f"copiloto:resposta:{chave}", dados, ex=GUARDA_SEGUNDOS)
        await self.redis.publish(_canal(chave), dados)

    async def travar(self, chave: str, dono: str) -> bool:
        """SET NX: só um worker roda o pedido. False quando outro já está rodando."""
        return bool(await self.redis.set(_trava(chave), dono, nx=True, ex=TRAVA_SEGUNDOS))

    async def soltar(self, chave: str, dono: str) -> None:
        # shortcut: ler e apagar não é atômico; se a trava vencer no meio e outro a pegar, trocar por um script Lua
        if await self.redis.get(_trava(chave)) == dono.encode():
            await self.redis.delete(_trava(chave))

    async def avisar(self, chave: str, aviso: dict[str, Any]) -> None:
        # só publica, sem guardar: o pedido repetido recebe só a resposta, sem repetir passos no painel nem consumo
        await self.redis.publish(_canal(chave), json.dumps(aviso))


def _canal(chave: str) -> str:
    return f"copiloto:respostas:{chave}"


def _trava(chave: str) -> str:
    return f"copiloto:trava:{chave}"


def criar_filas(
    sns: Any, sqs: Any, topico_arn: str, prefixo: str, assuntos: Iterable[str], visibilidade: int = 120
) -> dict[str, str]:
    """No emulador: por assunto, a fila inscrita no tópico com filtro e a DLQ. Devolve assunto → URL da fila.
    Idempotente: o que já existe fica como está. Na AWS, quem cria é o CDK."""
    urls = {}
    for assunto in assuntos:
        dlq = sqs.create_queue(QueueName=f"{prefixo}{assunto}-dlq")["QueueUrl"]
        redrive = {"deadLetterTargetArn": _arn(sqs, dlq), "maxReceiveCount": TENTATIVAS}
        # a visibilidade cobre o tempo do agente; se o worker cair no meio, a mensagem volta depois dela
        atributos = {"VisibilityTimeout": str(visibilidade), "RedrivePolicy": json.dumps(redrive)}
        url = sqs.create_queue(QueueName=f"{prefixo}{assunto}", Attributes=atributos)["QueueUrl"]
        sns.subscribe(
            TopicArn=topico_arn,
            Protocol="sqs",
            Endpoint=_arn(sqs, url),
            # raw: a fila recebe o corpo e os atributos como o nó publicou, sem o envelope do SNS
            Attributes={"FilterPolicy": json.dumps({"assunto": [assunto]}), "RawMessageDelivery": "true"},
        )
        urls[assunto] = url
    return urls


def _arn(sqs: Any, url: str) -> str:
    return sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]


@asynccontextmanager
async def abrir_transporte(cfg: Configuracoes) -> AsyncIterator[Transporte]:
    # o emulador aceita qualquer credencial: assim ele não depende da sessão do `aws login`
    emulador = {"region_name": "us-east-1", "aws_access_key_id": "emulador", "aws_secret_access_key": "emulador"}
    extra = {"endpoint_url": cfg.fila_endpoint, **emulador} if cfg.fila_endpoint else {}
    sns, sqs = boto3.client("sns", **extra), boto3.client("sqs", **extra)
    # no emulador, o tópico nasce aqui (idempotente); na AWS, o CDK cria e `fila_topico` já é o ARN
    topico_arn = sns.create_topic(Name=cfg.fila_topico)["TopicArn"] if cfg.fila_endpoint else cfg.fila_topico
    async with (RedisCluster if cfg.redis_cluster else Redis).from_url(cfg.redis_url) as redis:
        yield Transporte(sns, sqs, redis, topico_arn, cfg.fila_espera_segundos)
