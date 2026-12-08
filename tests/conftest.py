"""Testes sem chamar nenhum modelo: modelo falso com respostas roteirizadas e embeddings determinísticos."""

import json
import re
from collections.abc import Iterable, Iterator

import pytest
from langchain_core.embeddings import Embeddings
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.messages.tool import tool_call_chunk as create_tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import Field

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

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        # o do GenericFakeChatModel perde as chamadas de ferramenta e o uso; aqui eles vão no último pedaço
        mensagem = self._generate(messages, stop=stop, **kwargs).generations[0].message
        pedacos = re.split(r"(\s)", mensagem.text)
        for i, pedaco in enumerate(pedacos):
            fim = i == len(pedacos) - 1
            chamadas = [
                create_tool_call_chunk(name=c["name"], args=json.dumps(c["args"]), id=c["id"], index=j)
                for j, c in enumerate(mensagem.tool_calls if fim else [])
            ]
            extra = {"usage_metadata": mensagem.usage_metadata, "chunk_position": "last"} if fim else {}
            parte = AIMessageChunk(
                content=pedaco,
                id=mensagem.id,
                tool_call_chunks=chamadas,
                response_metadata=mensagem.response_metadata if fim else {},
                **extra,
            )
            chunk = ChatGenerationChunk(message=parte)
            if run_manager:
                run_manager.on_llm_new_token(pedaco, chunk=chunk)
            yield chunk


class ModeloForaDoAr(ModeloFalso):
    """Sempre falha, como um modelo sem cota no dia ou com alta demanda."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("429 RESOURCE_EXHAUSTED")


class ModeloPorAssunto(ModeloFalso):
    """Com mais de um assunto, os especialistas rodam em paralelo e a ordem das chamadas varia: cada um tem o próprio
    roteiro, achado pelo assunto que o prompt dá a ele. As outras chamadas (triagem, memória) seguem `messages`.
    `sistemas` guarda o prompt de sistema que cada assunto recebeu, para conferir o que veio da onda anterior;
    `outros`, o texto das demais chamadas (a redação, por exemplo)."""

    roteiros: dict[str, Iterator[AIMessage]]
    sistemas: dict[str, list[str]] = Field(default_factory=dict)
    outros: list[str] = Field(default_factory=list)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        sistema = " ".join(m.text for m in messages if m.type == "system")
        for assunto, roteiro in self.roteiros.items():
            if f"Você cuida só de {assunto}" in sistema:
                self.sistemas.setdefault(assunto, []).append(sistema)
                return ChatResult(generations=[ChatGeneration(message=next(roteiro))])
        self.outros.append("\n".join(m.text for m in messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def modelo(respostas: Iterable[AIMessage] = (), **por_assunto: Iterable[AIMessage]) -> ModeloFalso:
    if por_assunto:
        roteiros = {a: iter(r) for a, r in por_assunto.items()}
        return ModeloPorAssunto(messages=iter(respostas), roteiros=roteiros)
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
    def _montar(respostas: Iterable[AIMessage] = (), **por_assunto: Iterable[AIMessage]):
        return montar_grafo(
            modelo=modelo(respostas, **por_assunto), banco=banco, store=store, checkpointer=InMemorySaver()
        )

    return _montar
