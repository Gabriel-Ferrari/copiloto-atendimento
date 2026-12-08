"""Raiz de composição: o único lugar que sabe quais implementações concretas são usadas."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from langchain.chat_models import init_chat_model
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_tavily import TavilySearch
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from copiloto.api.login import LoginGoogle, login_google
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
    login: LoginGoogle | None = None  # None: sem login, todos são o atendente demo


@asynccontextmanager
async def abrir_dependencias(cfg: Configuracoes | None = None) -> AsyncIterator[Dependencias]:
    cfg = cfg or Configuracoes()
    chave = cfg.google_api_key.get_secret_value()
    modelo = init_chat_model(cfg.modelo, google_api_key=chave)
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
        grafo = montar_grafo(modelo=modelo, banco=banco, store=store, checkpointer=checkpointer, busca_web=busca_web)
        if not cfg.google_client_id:
            log.warning("Sem GOOGLE_CLIENT_ID: API sem login, todos entram como o atendente demo.")
        login = login_google(cfg.google_client_id) if cfg.google_client_id else None
        yield Dependencias(grafo=grafo, banco=banco, store=store, login=login)
