"""Worker dos especialistas: lê a fila de cada assunto, roda o agente e responde pelo Redis.

uv run copiloto-worker                        # todos os especialistas
uv run copiloto-worker --assuntos pix,cartoes
"""

import argparse
import asyncio
import contextlib
import json
import logging
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from uuid import uuid4

from langchain_core.callbacks import UsageMetadataCallbackHandler
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Command

from copiloto.agentes.especialistas import criar_agente, especialistas_do_banco
from copiloto.api.eventos import pedaco_do_rascunho, traduzir
from copiloto.config import Configuracoes
from copiloto.dependencias import abrir_recursos
from copiloto.dominio import Banco, Contexto
from copiloto.fila.transporte import Transporte, abrir_transporte, correlacao, criar_filas, pedido_do_json
from copiloto.grafo.nos import responder
from copiloto.memoria.cliente import consolidador, ferramenta_lembrar
from copiloto.memoria.conhecimento import ferramenta_conhecimento
from copiloto.rastreio import continuar, ligar_rastreio

log = logging.getLogger(__name__)
RESPOSTAS = ("filas", "respostas")  # no store: correlação → resposta do worker


class Pausa(Exception):
    """O agente parou para o atendente aprovar uma ação; `valor` é o pedido do HumanInTheLoopMiddleware."""

    def __init__(self, valor: Any) -> None:
        super().__init__("o agente espera a decisão do atendente")
        self.valor = valor


@dataclass(frozen=True)
class AgenteNaConversa:
    """O agente numa thread própria do checkpointer, que é o que deixa a pausa atravessar processos.

    Faz o papel do agente dentro do `responder`: começa a conversa, retoma com as decisões do atendente ou devolve o
    que já existe. Uma mensagem repetida (o nó rodou de novo, a fila entregou duas vezes) não chama o modelo de novo.
    Só quando o agente roda, `avisar` recebe os passos, o rascunho e o consumo, no formato dos eventos da API.
    """

    agente: CompiledStateGraph
    assunto: str
    conversa: str
    avisar: Callable[[dict[str, Any]], Awaitable[None]]
    decisoes: Any = None

    async def ainvoke(self, entrada: Any, *, context: Contexto) -> dict[str, Any]:
        config = {"configurable": {"thread_id": self.conversa}}
        estado = await self.agente.aget_state(config)
        if estado.interrupts:
            if self.decisoes is None:  # o nó rodou de novo antes da decisão: a mesma pausa
                raise Pausa(estado.interrupts[0].value)
            entrada = Command(resume=self.decisoes)
        elif estado.next:  # o worker anterior caiu no meio: continua de onde parou
            entrada = None
        elif estado.values:  # já terminou
            return estado.values
        uso = UsageMetadataCallbackHandler()
        caminho = (self.assunto,)  # o mesmo formato do subgrafo do especialista no modo local
        try:
            async for modo, dados in self.agente.astream(
                entrada, {**config, "callbacks": [uso]}, context=context, stream_mode=["updates", "messages"]
            ):
                if modo == "messages":
                    eventos = [p] if (p := pedaco_do_rascunho(caminho, *dados)) else []
                else:
                    eventos = [e for no, atualizacao in dados.items() for e in traduzir(caminho, no, atualizacao)]
                for evento in eventos:
                    await self.avisar({evento.event: evento.data})
        finally:
            if uso.usage_metadata:  # também quando falhou: o que foi gasto conta
                await self.avisar({"consumo": uso.usage_metadata})
        estado = await self.agente.aget_state(config)  # o que o ainvoke devolveria: a pausa ou o resultado
        if estado.interrupts:
            raise Pausa(estado.interrupts[0].value)
        return estado.values


@dataclass(frozen=True)
class Worker:
    transporte: Transporte
    agentes: dict[str, CompiledStateGraph]  # assunto → agente com checkpointer
    banco: Banco
    store: BaseStore
    espera_fila: int = 20  # long polling do SQS, em segundos (20 é o máximo)
    dono: str = field(default_factory=lambda: uuid4().hex)  # quem segura a trava de um pedido
    parar: asyncio.Event = field(default_factory=asyncio.Event)  # o SIGTERM: termina o que pegou e não lê mais

    def encerrar(self) -> None:
        log.info("SIGTERM: o worker termina os pedidos que pegou e para de ler as filas.")
        self.parar.set()

    async def atender(self, corpo: dict[str, Any]) -> None:
        """Responde um pedido uma vez só. O repetido (o nó rodou de novo, a fila entregou duas vezes) recebe a mesma
        resposta, sem chamar o modelo: a do Redis, a do store (dura o atendimento todo) ou, se o worker caiu antes de
        guardar, a que o checkpointer do agente ainda tem. O que outro worker ainda está rodando (a trava no Redis) é
        descartado: quem o pegou primeiro responde no canal."""
        chave = correlacao(corpo)
        resposta = await self.transporte.guardada(chave)
        if not resposta and (item := await self.store.aget(RESPOSTAS, chave)):
            resposta = item.value
        if resposta:
            await self.transporte.responder(chave, resposta)
            return
        if not await self.transporte.travar(chave, self.dono):
            # a visibilidade venceu ou o SQS entregou duas vezes: outro worker já roda o agente deste pedido
            log.info("Pedido %s em andamento em outro worker; esta cópia sai da fila.", chave)
            return
        try:
            assunto = corpo["assunto"]
            avisar = partial(self.transporte.avisar, chave)
            agente = AgenteNaConversa(self.agentes[assunto], assunto, corpo["conversa"], avisar, corpo.get("decisoes"))
            pedido = pedido_do_json(corpo["pedido"])
            try:
                parte = await responder(assunto, agente, self.banco, self.store, pedido, Contexto(**corpo["contexto"]))
                resposta = {"parte": parte}
            except Pausa as pausa:
                resposta = {"pausa": pausa.valor}
            # sem esta cópia durável, um nó que refaz duas pausas depois de o Redis esquecer receberia só a última,
            # e a decisão da primeira iria para ela
            await self.store.aput(RESPOSTAS, chave, resposta, index=False)
            await self.transporte.responder(chave, resposta)
        finally:
            await self.transporte.soltar(chave, self.dono)

    async def rodada(self, url: str) -> None:
        """Uma leitura da fila. O que falha não é apagado: volta quando vence a visibilidade e, depois de algumas
        tentativas, vai para a DLQ."""
        sqs = self.transporte.sqs
        recebidas = await asyncio.to_thread(
            sqs.receive_message, QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=self.espera_fila
        )
        if self.parar.is_set():  # o SIGTERM chegou durante a espera: devolve agora, para outro worker pegar
            for m in recebidas.get("Messages", []):
                await asyncio.to_thread(
                    sqs.change_message_visibility, QueueUrl=url, ReceiptHandle=m["ReceiptHandle"], VisibilityTimeout=0
                )
            return

        async def uma(mensagem: dict[str, Any]) -> None:
            corpo = json.loads(mensagem["Body"])
            try:
                with continuar(corpo, f"especialista {corpo['assunto']}"):
                    await self.atender(corpo)
            except Exception:
                log.exception("Falha no pedido %s; ele volta para a fila.", mensagem["MessageId"])
                return
            await asyncio.to_thread(sqs.delete_message, QueueUrl=url, ReceiptHandle=mensagem["ReceiptHandle"])

        await asyncio.gather(*(uma(m) for m in recebidas.get("Messages", [])))

    async def consumir(self, urls: dict[str, str]) -> None:
        """Lê as filas até o SIGTERM. Uma rodada só acaba quando os pedidos dela terminam: o que já foi pego termina."""

        async def fila(assunto: str, url: str) -> None:
            while not self.parar.is_set():
                try:
                    await self.rodada(url)
                except Exception:  # a fila fora do ar (o emulador reiniciou): tenta de novo, sem derrubar as outras
                    log.exception("Falha ao ler a fila de %s.", assunto)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self.parar.wait(), 5)

        await asyncio.gather(*(fila(a, u) for a, u in urls.items()))


async def rodar(cfg: Configuracoes, assuntos: list[str] | None = None) -> None:
    async with abrir_recursos(cfg) as r, abrir_transporte(cfg) as transporte:
        especialistas = especialistas_do_banco(r.ferramentas, r.banco)
        if desconhecidos := set(assuntos or ()) - {e.nome for e in especialistas}:
            raise SystemExit(f"Assuntos sem especialista: {', '.join(sorted(desconhecidos))}")
        # shortcut: repete as ferramentas comuns do montar_grafo; unificar quando o montagem.py expuser uma função
        comuns = [
            ferramenta_conhecimento(r.store),
            ferramenta_lembrar(r.store, consolidador(r.modelo, r.reservas)),
            *([r.busca_web] if r.busca_web else []),
        ]
        agentes = {
            e.nome: criar_agente(r.modelo, e, comuns, r.store, r.reservas, checkpointer=r.checkpointer)
            for e in especialistas
            if not assuntos or e.nome in assuntos
        }
        sqs = transporte.sqs
        urls = (
            criar_filas(transporte.sns, sqs, transporte.topico_arn, cfg.fila_prefixo, agentes)
            if cfg.fila_endpoint  # no emulador, cria o que faltar; na AWS, as filas vêm do CDK
            else {a: sqs.get_queue_url(QueueName=f"{cfg.fila_prefixo}{a}")["QueueUrl"] for a in agentes}
        )
        log.info("Worker ouvindo: %s.", ", ".join(urls))
        worker = Worker(transporte, agentes, r.banco, r.store)
        # o ECS manda SIGTERM ao parar a tarefa (deploy, menos tarefas) e SIGKILL depois do stopTimeout (worker.ts)
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, worker.encerrar)
        await worker.consumir(urls)
        log.info("Worker parado: os pedidos que ele pegou terminaram.")


def main() -> None:
    from dotenv import load_dotenv

    leitor = argparse.ArgumentParser(description="Worker dos especialistas: lê as filas e responde pelo Redis.")
    leitor.add_argument("--assuntos", help="separados por vírgula, como pix,cartoes; sem ele, todos")
    args = leitor.parse_args()
    load_dotenv()  # o SDK do LangSmith lê LANGSMITH_* do ambiente, não das Configuracoes
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ligar_rastreio("copiloto-worker")
    assuntos = [a.strip() for a in args.assuntos.split(",")] if args.assuntos else None
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(rodar(Configuracoes(), assuntos))
