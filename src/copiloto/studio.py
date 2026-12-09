"""O grafo para o LangGraph Studio (`make studio`): o mesmo do atendimento, com o banco fictício e a base de normas
neste processo. As conversas e as pausas ficam no checkpointer do próprio Studio.

No Studio, informe o contexto da execução, por exemplo {"cliente_id": "c-001", "atendente_id": "studio"}.
"""

import asyncio

from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.memory import InMemoryStore

from copiloto.config import Configuracoes
from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dependencias import criar_modelos
from copiloto.grafo.montagem import montar_grafo
from copiloto.memoria.conhecimento import carregar_conhecimento

_grafo: CompiledStateGraph | None = None
_trava = asyncio.Lock()


async def grafo() -> CompiledStateGraph:
    """O Studio chama esta fábrica a cada execução: o grafo é montado na primeira e reaproveitado nas outras."""
    global _grafo
    async with _trava:
        if _grafo is None:
            cfg = Configuracoes(database_url=None)
            modelo, *reservas = criar_modelos(cfg)
            embeddings = GoogleGenerativeAIEmbeddings(
                model=cfg.modelo_embeddings,
                google_api_key=cfg.google_api_key.get_secret_value(),
                output_dimensionality=cfg.dimensoes_embeddings,
            )
            store = InMemoryStore(index={"embed": embeddings, "dims": cfg.dimensoes_embeddings})
            await carregar_conhecimento(store)
            # sem `ferramentas`, as do banco entram sem o protocolo MCP no meio: o Studio mostra o grafo, não o MCP
            _grafo = montar_grafo(modelo=modelo, reservas=reservas, banco=BancoEmMemoria.do_arquivo(), store=store)
    return _grafo
