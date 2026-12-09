"""Trilha de auditoria: o que acontece com as ações e as revisões vira evento no EventBridge.

Na AWS (`EVENTOS_BARRAMENTO`), a API publica no barramento do copiloto, e duas Lambdas consomem os eventos: uma grava
a trilha no DynamoDB (`copiloto.lambdas.trilha`) e a outra julga a revisão logo depois da decisão do atendente
(`copiloto.lambdas.juiz`). Sem o barramento, no uso local, os eventos vão para o log.

Quem publica é a API: ela vê a ação proposta (a pausa), a decisão do atendente e o resultado da ação, inclusive
quando o especialista roda num worker, cujos passos chegam a ela pelo Redis.
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import boto3

from copiloto.dominio import Contexto

log = logging.getLogger(__name__)

FONTE = "copiloto"
PROPOSTA, DECIDIDA, EXECUTADA = "acao.proposta", "acao.decidida", "acao.executada"
REVISAO, JULGADA = "revisao.registrada", "revisao.julgada"  # a segunda, publicada pela Lambda do juiz
LIMITE_BYTES = 200_000  # o evento do EventBridge vai até 256 KB; acima disso, as consultas da revisão ficam de fora


class Auditoria(Protocol):
    def publicar(self, tipo: str, detalhe: dict[str, Any]) -> None: ...


class AuditoriaNoLog:
    """O uso local: sem barramento, a trilha fica no log da API."""

    def publicar(self, tipo: str, detalhe: dict[str, Any]) -> None:
        log.info("Auditoria %s: %s", tipo, json.dumps(detalhe, ensure_ascii=False, default=str))


@dataclass
class AuditoriaNoEventBridge:
    eventos: Any  # cliente do boto3
    barramento: str

    def publicar(self, tipo: str, detalhe: dict[str, Any]) -> None:
        resposta = self.eventos.put_events(
            Entries=[
                {
                    "Source": FONTE,
                    "DetailType": tipo,
                    "Detail": json.dumps(detalhe, ensure_ascii=False, default=str),
                    "EventBusName": self.barramento,
                }
            ]
        )
        if resposta.get("FailedEntryCount"):
            raise RuntimeError(resposta["Entries"][0].get("ErrorMessage", "evento recusado"))


def abrir_auditoria(barramento: str | None) -> Auditoria:
    """Sem barramento, o log. Com ele, o EventBridge de verdade, mesmo rodando local: é como testar as Lambdas no ar."""
    return AuditoriaNoEventBridge(boto3.client("events"), barramento) if barramento else AuditoriaNoLog()


@dataclass
class Trilha:
    """Os eventos de um pedido à API (uma mensagem, uma decisão, uma revisão) de um atendimento."""

    auditoria: Auditoria
    contexto: Contexto
    atendimento_id: str
    aprovadas: set[str] = field(default_factory=set)  # ações aprovadas nesta decisão: o resultado delas é a execução

    async def publicar(self, tipo: str, **dados: Any) -> None:
        """Nunca derruba o atendimento: se a publicação falha, fica o erro no log."""
        detalhe = {
            "atendimento_id": self.atendimento_id,
            "cliente_id": self.contexto.cliente_id,
            "atendente_id": self.contexto.atendente_id,
            "instante": datetime.now(UTC).isoformat(timespec="milliseconds"),
            **dados,
        }
        if "consultas" in detalhe and len(json.dumps(detalhe, default=str).encode()) > LIMITE_BYTES:
            # sem as consultas, o juiz não tem como dizer se a sugestão tinha fundamento
            detalhe |= {"consultas": [], "consultas_cortadas": True, "julgar": False}
        try:
            await asyncio.to_thread(self.auditoria.publicar, tipo, detalhe)
        except Exception:
            # shortcut: o evento perdido só fica no log; num banco de verdade, uma outbox no Postgres garantiria a
            # entrega (gravar junto com o checkpoint e publicar depois)
            log.exception("Falha ao publicar %s do atendimento %s na trilha.", tipo, self.atendimento_id)

    async def decisoes(self, decisoes: list[tuple[dict[str, Any], dict[str, Any]]]) -> None:
        """A decisão do atendente sobre cada ação, com os dados que vão rodar de fato (os corrigidos, na edição)."""
        for acao, decisao in decisoes:
            nome, args = acao["nome"], acao["args"]
            if decisao["type"] == "edit":
                nome, args = decisao["edited_action"]["name"], decisao["edited_action"]["args"]
            if decisao["type"] != "reject":
                self.aprovadas.add(nome)
            motivo = {"motivo": decisao["message"]} if decisao.get("message") else {}
            await self.publicar(
                DECIDIDA, decisao=decisao["type"], especialista=acao["especialista"], nome=nome, args=args, **motivo
            )

    async def observar(self, evento: str | None, dados: Any) -> None:
        """O que passa pelo SSE e interessa à trilha: as ações propostas (a pausa) e as que rodaram (o resultado)."""
        if not isinstance(dados, dict):
            return
        if evento == "pendente" and dados.get("tipo") == "acoes":
            for acao in dados["acoes"]:
                await self.publicar(
                    PROPOSTA,
                    especialista=acao["especialista"],
                    nome=acao["nome"],
                    args=acao["args"],
                    pausa=acao["pausa"],
                )
        elif evento == "passo" and dados.get("etapa") == "resultado" and dados.get("nome") in self.aprovadas:
            await self.publicar(
                EXECUTADA, especialista=dados["especialista"], nome=dados["nome"], resultado=dados["texto"]
            )

    async def revisao(self, registro: dict[str, Any], julgar: bool) -> None:
        """A revisão do atendente, com o que o juiz precisa: pergunta, sugestão e consultas. `julgar` é falso nas
        respostas fixas (boas-vindas, segurança), que não passam pelo modelo."""
        await self.publicar(REVISAO, julgar=julgar, **registro)
