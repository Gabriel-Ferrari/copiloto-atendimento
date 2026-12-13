"""Raiz de composição: o único lugar que sabe quais implementações concretas são usadas."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from botocore.config import Config
from google.genai import Client
from google.genai.types import HttpOptions, HttpRetryOptions
from langchain.chat_models import init_chat_model
from langchain_aws import BedrockEmbeddings
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_tavily import TavilySearch
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from copiloto.api.login import LoginCognito, login_cognito
from copiloto.api.teto import SEM_TETO, TetoDiario
from copiloto.auditoria import Auditoria, AuditoriaNoLog, abrir_auditoria
from copiloto.config import Configuracoes
from copiloto.dados.banco_postgres import abrir_banco
from copiloto.dominio import Banco
from copiloto.ferramentas.conexao import ferramentas_do_banco
from copiloto.fila.transporte import abrir_transporte
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.conhecimento import carregar_conhecimento
from copiloto.memoria.persistencia import abrir_persistencia
from copiloto.memoria.registro import RegistroDeAcoes, abrir_registro

log = logging.getLogger(__name__)
# em INFO, uma linha por embedding com os metadados da resposta: 20 linhas numa conversa curta
logging.getLogger("langchain_aws.embeddings.bedrock").setLevel(logging.WARNING)


@dataclass(frozen=True)
class Dependencias:
    grafo: CompiledStateGraph
    banco: Banco
    store: BaseStore
    registro: RegistroDeAcoes
    login: LoginCognito | None = None  # None: sem login, só visitantes
    teto: TetoDiario = SEM_TETO
    auditoria: Auditoria = field(default_factory=AuditoriaNoLog)  # a trilha: o EventBridge na AWS, o log aqui


@dataclass(frozen=True)
class Recursos:
    """O que a API e o worker dos especialistas usam igual: modelos, banco, memória e busca na web."""

    modelo: BaseChatModel
    reservas: list[BaseChatModel]
    banco: Banco
    store: BaseStore
    checkpointer: BaseCheckpointSaver
    busca_web: BaseTool | None
    registro: RegistroDeAcoes  # no DynamoDB (TABELA_ACOES) ou no store
    ferramentas: dict[str, BaseTool]  # as do servidor MCP do banco, com o cliente da sessão


def criar_modelo(nome: str, **extra: Any) -> BaseChatModel:
    """Um modelo do Bedrock (`bedrock_converse:<id>`), com as credenciais da AWS (a role da tarefa ou o `aws login`), ou
    do Gemini (`google_genai:<id>`), com a GOOGLE_API_KEY do ambiente.

    Sem retentativa no SDK: o modelo que falha (limite, alta demanda) passa a vez ao próximo da fila na hora.
    """
    if nome.startswith("google_genai:"):
        return init_chat_model(nome, max_retries=1, timeout=60, **extra)  # 1 é "sem retentativa" no SDK do Google
    return init_chat_model(
        nome, max_tokens=8192, config=Config(retries={"total_max_attempts": 1, "mode": "standard"}), **extra
    )


def criar_modelos(cfg: Configuracoes) -> list[BaseChatModel]:
    """O principal e as reservas, na ordem em que são tentados."""
    nomes = [cfg.modelo, *filter(None, (n.strip() for n in cfg.modelos_reserva.split(",")))]
    log.info("Fila de modelos: %s.", " > ".join(nomes))
    return [criar_modelo(nome) for nome in nomes]


def criar_embeddings(cfg: Configuracoes) -> Embeddings:
    """Os embeddings da memória e da base de conhecimento: os do Gemini, por padrão, ou os do Titan, pelo Bedrock.

    Sem fila de reserva, ao contrário dos modelos de chat: no limite ou num erro passageiro, o SDK espera e tenta de
    novo. Sem isso, um 429 no meio da reindexação da partida deixaria a base incompleta.
    """
    if cfg.modelo_embeddings.startswith("gemini"):
        gemini = GoogleGenerativeAIEmbeddings(
            model=cfg.modelo_embeddings, output_dimensionality=cfg.dimensoes_embeddings
        )
        # a classe não repassa a retentativa ao SDK: o cliente dela é trocado por um que tenta de novo
        gemini.client = Client(http_options=HttpOptions(retry_options=HttpRetryOptions(attempts=6)))
        return gemini
    return BedrockEmbeddings(
        model_id=cfg.modelo_embeddings,
        model_kwargs={"dimensions": cfg.dimensoes_embeddings},
        config=Config(retries={"total_max_attempts": 6, "mode": "adaptive"}),
    )


@asynccontextmanager
async def abrir_recursos(cfg: Configuracoes) -> AsyncIterator[Recursos]:
    modelo, *reservas = criar_modelos(cfg)
    embeddings = criar_embeddings(cfg)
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
        registro = abrir_registro(store, cfg.tabela_acoes, cfg.fila_endpoint)
        log.info("Registro de ações: %s.", f"DynamoDB ({cfg.tabela_acoes})" if cfg.tabela_acoes else "store")
        with abrir_banco(cfg.database_url) as banco:
            async with ferramentas_do_banco(banco, registro, cfg.mcp_url) as ferramentas:
                log.info("Ferramentas do banco por MCP: %s.", cfg.mcp_url or "servidor neste processo")
                yield Recursos(modelo, reservas, banco, store, checkpointer, busca_web, registro, ferramentas)


@asynccontextmanager
async def abrir_dependencias(cfg: Configuracoes | None = None) -> AsyncIterator[Dependencias]:
    cfg = cfg or Configuracoes()
    async with (
        abrir_recursos(cfg) as r,
        abrir_transporte(cfg) if cfg.especialistas_remotos else nullcontext() as transporte,
    ):
        grafo = montar_grafo(
            modelo=r.modelo,
            reservas=r.reservas,
            banco=r.banco,
            store=r.store,
            checkpointer=r.checkpointer,
            busca_web=r.busca_web,
            ferramentas=r.ferramentas,  # já com o registro de ações (DynamoDB ou store)
            transporte=transporte,  # sem ele, os especialistas rodam aqui mesmo
        )
        log.info("Especialistas: %s.", "nos workers, pelas filas" if transporte else "no processo da API")
        login = None
        if cfg.cognito_pool_id and cfg.cognito_client_id and cfg.cognito_dominio:
            login = login_cognito(cfg.cognito_pool_id, cfg.cognito_client_id, cfg.cognito_dominio)
        else:
            log.warning("Sem COGNITO_POOL_ID, COGNITO_CLIENT_ID e COGNITO_DOMINIO: API sem login, só visitantes.")
        teto = TetoDiario(cfg.teto_diario_visitantes, cfg.teto_diario_por_atendente)
        auditoria = abrir_auditoria(cfg.eventos_barramento)
        log.info("Trilha de auditoria: %s.", cfg.eventos_barramento or "no log")
        yield Dependencias(
            grafo=grafo,
            banco=r.banco,
            store=r.store,
            registro=r.registro,
            login=login,
            teto=teto,
            auditoria=auditoria,
        )
