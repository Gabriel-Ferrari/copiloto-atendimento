"""Raiz de composição: o único lugar que sabe quais implementações concretas são usadas."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from botocore.config import Config
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_tavily import TavilySearch
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from copiloto.api.login import LoginGoogle, login_google
from copiloto.api.teto import SEM_TETO, TetoDiario
from copiloto.config import Configuracoes
from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dominio import Banco
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.conhecimento import carregar_conhecimento
from copiloto.memoria.persistencia import abrir_persistencia

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Dependencias:
    grafo: CompiledStateGraph
    banco: Banco
    store: BaseStore
    login: LoginGoogle | None = None  # None: sem login, só visitantes
    teto: TetoDiario = SEM_TETO


def criar_modelo(nome: str, cfg: Configuracoes, **extra: Any) -> BaseChatModel | None:
    """None quando falta a chave do provedor."""
    if nome.startswith("bedrock_converse:"):
        return init_chat_model(
            nome, max_tokens=8192, config=Config(retries={"total_max_attempts": 1, "mode": "standard"}), **extra
        )
    if nome.startswith("anthropic:"):
        if not cfg.anthropic_api_key:
            log.warning("Sem ANTHROPIC_API_KEY: %s fica fora da fila de modelos.", nome)
            return None
        return init_chat_model(nome, api_key=cfg.anthropic_api_key.get_secret_value(), max_tokens=8192, **extra)
    # max_retries=1 é "sem retentativa" no SDK do Google: o modelo sem cota passa a vez ao próximo na hora
    return init_chat_model(
        nome, google_api_key=cfg.google_api_key.get_secret_value(), max_retries=1, timeout=60, **extra
    )


@asynccontextmanager
async def abrir_dependencias(cfg: Configuracoes | None = None) -> AsyncIterator[Dependencias]:
    cfg = cfg or Configuracoes()
    chave = cfg.google_api_key.get_secret_value()
    nomes = [cfg.modelo, *filter(None, (n.strip() for n in cfg.modelos_reserva.split(",")))]
    modelo, *reservas = [m for nome in nomes if (m := criar_modelo(nome, cfg))]
    embeddings = GoogleGenerativeAIEmbeddings(
        model=cfg.modelo_embeddings, google_api_key=chave, output_dimensionality=cfg.dimensoes_embeddings
    )
    busca_web = (
        TavilySearch(max_results=3, tavily_api_key=cfg.tavily_api_key.get_secret_value())
        if cfg.tavily_api_key
        else None
    )
    async with abrir_persistencia(cfg.database_url, embeddings, cfg.dimensoes_embeddings) as (checkpointer, store):
        indexados = await carregar_conhecimento(store)
        log.info(
            "Persistência: %s. Trechos indexados agora: %d.", "Postgres" if cfg.database_url else "memória", indexados
        )
        banco = BancoEmMemoria.do_arquivo()
        grafo = montar_grafo(
            modelo=modelo, reservas=reservas, banco=banco, store=store, checkpointer=checkpointer, busca_web=busca_web
        )
        log.info("Fila de modelos: %s.", " > ".join(nomes))
        if not cfg.google_client_id:
            log.warning("Sem GOOGLE_CLIENT_ID: API sem login, todos entram como o atendente demo.")
        login = login_google(cfg.google_client_id) if cfg.google_client_id else None
        teto = TetoDiario(cfg.teto_diario_visitantes, cfg.teto_diario_por_atendente)
        yield Dependencias(grafo=grafo, banco=banco, store=store, login=login, teto=teto)
