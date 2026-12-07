"""Base de conhecimento (normas e FAQ do banco) indexada por significado no store."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from langchain.tools import BaseTool, tool
from langgraph.store.base import BaseStore

NS = ("conhecimento",)
PASTA_PADRAO = Path(__file__).resolve().parent.parent / "dados" / "conhecimento"


def trechos(pasta: Path) -> Iterator[tuple[str, dict[str, Any]]]:
    """Um trecho por seção "## " de cada .md: pequeno o bastante para a busca achar o ponto certo."""
    for arquivo in sorted(pasta.glob("*.md")):
        for secao in arquivo.read_text(encoding="utf-8").split("\n## ")[1:]:
            titulo, _, corpo = secao.partition("\n")
            titulo = titulo.strip()
            yield (
                f"{arquivo.stem}/{titulo}",
                {"fonte": f"{arquivo.stem}/{titulo}", "texto": f"{titulo}. {corpo.strip()}"},
            )


async def carregar_conhecimento(store: BaseStore, pasta: Path = PASTA_PADRAO) -> int:
    """Indexa a base se ela ainda não estiver no store. Devolve quantos trechos indexou.

    shortcut: no Postgres a base fica salva e não é reindexada; ao mudar os .md, apagar o namespace "conhecimento".
    """
    if await store.asearch(NS, limit=1):
        return 0
    total = 0
    for chave, valor in trechos(pasta):
        await store.aput(NS, chave, valor, index=["texto"])
        total += 1
    return total


def ferramenta_conhecimento(store: BaseStore) -> BaseTool:
    @tool
    def buscar_conhecimento(pergunta: str) -> str:
        """Busca nas normas e no FAQ do banco: prazos, tarifas, limites e procedimentos. Cite a fonte entre colchetes."""
        itens = store.search(NS, query=pergunta, limit=3)
        return "\n\n".join(f"[{i.value['fonte']}] {i.value['texto']}" for i in itens) or "Nada encontrado na base."

    return buscar_conhecimento
