"""As ferramentas do servidor MCP do banco como ferramentas do LangChain, com o cliente da sessão em toda chamada."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langchain.tools import ToolRuntime
from langchain_core.tools import BaseTool, StructuredTool
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.shared.memory import create_connected_server_and_client_session

from copiloto.dominio import Banco, Contexto
from copiloto.ferramentas.servidor import criar_servidor, funcoes_do_banco
from copiloto.memoria.registro import RegistroDeAcoes

# o servidor em memória registra cada pedido do protocolo no INFO
logging.getLogger("mcp.server.lowlevel.server").setLevel(logging.WARNING)


def com_cliente_da_sessao(ferramenta: BaseTool) -> BaseTool:
    """Tira o `cliente_id` do esquema que o modelo vê e põe, em toda chamada, o cliente da sessão (`runtime.context`).

    Um prompt malicioso não consegue consultar outra pessoa: mesmo que o modelo mande um `cliente_id`, vale o da sessão.
    """
    esquema = (
        dict(ferramenta.args_schema)
        if isinstance(ferramenta.args_schema, dict)
        else ferramenta.args_schema.model_json_schema()
    )
    esquema["properties"] = {k: v for k, v in esquema.get("properties", {}).items() if k != "cliente_id"}
    esquema["required"] = [c for c in esquema.get("required", []) if c != "cliente_id"]

    async def chamar(runtime: ToolRuntime[Contexto], **args: Any) -> Any:
        resultado = await ferramenta.ainvoke({**args, "cliente_id": runtime.context.cliente_id})
        # só o texto: o bloco do MCP traz um id próprio (lc_...), que o Gemini mandava no lugar do ID do Pix
        return resultado if isinstance(resultado, str) else "\n".join(bloco["text"] for bloco in resultado)

    return StructuredTool(
        name=ferramenta.name, description=ferramenta.description, args_schema=esquema, coroutine=chamar
    )


def ferramentas_diretas(banco: Banco, registro: RegistroDeAcoes) -> dict[str, BaseTool]:
    """As mesmas funções, sem o protocolo no meio: para testes e avaliações, que montam o grafo sem event loop."""
    ferramentas = (StructuredTool.from_function(f) for f in funcoes_do_banco(banco, registro))
    return {f.name: com_cliente_da_sessao(f) for f in ferramentas}


@asynccontextmanager
async def ferramentas_do_banco(
    banco: Banco, registro: RegistroDeAcoes, url: str | None = None
) -> AsyncIterator[dict[str, BaseTool]]:
    """Sem `url`, o servidor roda neste processo e a sessão MCP fica aberta enquanto a API ou o worker vivem. Com
    `url`, cada chamada abre uma sessão HTTP com o servidor de fora (`copiloto-mcp --http`)."""
    if url:
        carregadas = await load_mcp_tools(None, connection={"transport": "streamable_http", "url": url})
        yield {f.name: com_cliente_da_sessao(f) for f in carregadas}
        return
    async with create_connected_server_and_client_session(criar_servidor(banco, registro)) as sessao:
        yield {f.name: com_cliente_da_sessao(f) for f in await load_mcp_tools(sessao)}
