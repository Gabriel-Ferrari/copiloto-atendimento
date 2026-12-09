"""O servidor MCP do banco: cartões, Pix e conta como ferramentas do protocolo.

É a fronteira entre o agente e o sistema do banco. Na API e no worker ele roda no mesmo processo, por um transporte em
memória; com `MCP_URL`, os agentes falam com ele por HTTP, como falariam com o sistema de outro time. O mesmo servidor
atende o MCP Inspector ou outro cliente MCP: `uv run copiloto-mcp` (stdio) ou `uv run copiloto-mcp --http`.

O servidor confia no `cliente_id` que recebe. Por isso escuta só em 127.0.0.1: exposto numa rede, o cliente viria de
um token autenticado, nunca de um argumento.
"""

import argparse
import asyncio
import functools
import logging
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP

from copiloto.dominio import Banco
from copiloto.ferramentas.cartoes import ferramentas_de_cartoes
from copiloto.ferramentas.conta import ferramentas_de_conta
from copiloto.ferramentas.pix import ferramentas_de_pix
from copiloto.memoria.registro import RegistroDeAcoes, abrir_registro

PORTA = 8001


def funcoes_do_banco(banco: Banco, registro: RegistroDeAcoes) -> list[Callable[..., str]]:
    return [
        *ferramentas_de_cartoes(banco, registro),
        *ferramentas_de_pix(banco, registro),
        *ferramentas_de_conta(banco),
    ]


def _em_thread(funcao: Callable[..., str]) -> Callable[..., Any]:
    """O banco é síncrono (Postgres com psycopg): roda numa thread para não segurar o event loop do servidor."""

    @functools.wraps(funcao)  # o FastMCP lê a assinatura e o docstring da função original
    async def rodar(*args: Any, **kwargs: Any) -> str:
        return await asyncio.to_thread(funcao, *args, **kwargs)

    return rodar


def criar_servidor(banco: Banco, registro: RegistroDeAcoes) -> FastMCP:
    servidor = FastMCP(
        "banco",
        instructions="Sistema do banco fictício do copiloto: cartões, Pix e conta corrente de um cliente.",
        host="127.0.0.1",
        port=PORTA,
    )
    for funcao in funcoes_do_banco(banco, registro):
        servidor.add_tool(_em_thread(funcao))
    return servidor


async def _servir(http: bool) -> None:
    from dotenv import load_dotenv
    from langchain_google_genai import GoogleGenerativeAIEmbeddings

    from copiloto.config import Configuracoes
    from copiloto.dados.banco_postgres import abrir_banco
    from copiloto.memoria.persistencia import abrir_persistencia

    load_dotenv()
    cfg = Configuracoes()
    embeddings = GoogleGenerativeAIEmbeddings(
        model=cfg.modelo_embeddings,
        google_api_key=cfg.google_api_key.get_secret_value(),
        output_dimensionality=cfg.dimensoes_embeddings,
    )
    # sem DATABASE_URL, banco e registro ficam na memória deste processo, separados dos da API
    async with abrir_persistencia(cfg.database_url, embeddings, cfg.dimensoes_embeddings) as (_, store):
        with abrir_banco(cfg.database_url) as banco:
            servidor = criar_servidor(banco, abrir_registro(store, cfg.tabela_acoes, cfg.fila_endpoint))
            await (servidor.run_streamable_http_async() if http else servidor.run_stdio_async())


def main() -> None:
    argumentos = argparse.ArgumentParser(description="Servidor MCP com as ferramentas do banco fictício.")
    argumentos.add_argument("--http", action="store_true", help=f"HTTP em http://127.0.0.1:{PORTA}/mcp, não stdio")
    # no stdio, a saída padrão é o canal do protocolo: o log vai para o stderr
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(_servir(argumentos.parse_args().http))
