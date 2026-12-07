"""Testes sem chamar nenhum modelo: modelo falso com respostas roteirizadas e embeddings determinísticos."""

from collections.abc import Iterable

import pytest
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from copiloto.dados.banco_em_memoria import BancoEmMemoria
from copiloto.dominio import Contexto
from copiloto.grafo.montagem import montar_grafo

DIMENSOES = 26


class EmbeddingsFalsos(Embeddings):
    """Conta as letras de a a z: determinístico, sem rede e sem numpy."""

    def embed_query(self, text: str) -> list[float]:
        texto = text.lower()
        return [float(texto.count(chr(ord("a") + i))) + 0.01 for i in range(DIMENSOES)]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


class ModeloFalso(GenericFakeChatModel):
    """Devolve as mensagens roteirizadas, em ordem. Aceita ferramentas sem fazer nada com elas."""

    def bind_tools(self, tools, **kwargs):
        return self


def modelo(respostas: Iterable[AIMessage] = ()) -> ModeloFalso:
    return ModeloFalso(messages=iter(respostas))


def chamada(nome: str, **args) -> AIMessage:
    return AIMessage("", tool_calls=[{"name": nome, "args": args, "id": f"chamada-{nome}"}])


@pytest.fixture
def store() -> InMemoryStore:
    return InMemoryStore(index={"embed": EmbeddingsFalsos(), "dims": DIMENSOES})


@pytest.fixture
def banco() -> BancoEmMemoria:
    return BancoEmMemoria.do_arquivo()


@pytest.fixture
def ana() -> Contexto:
    return Contexto(cliente_id="c-001", atendente_id="atendente-teste")


@pytest.fixture
def montar(store, banco):
    def _montar(respostas: Iterable[AIMessage] = ()):
        return montar_grafo(modelo=modelo(respostas), banco=banco, store=store, checkpointer=InMemorySaver())

    return _montar
