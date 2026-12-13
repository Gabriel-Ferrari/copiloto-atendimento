"""Memória do cliente: consolidar fato novo com os guardados mais próximos."""

import pytest
from langchain_core.messages import HumanMessage
from langgraph.store.memory import InMemoryStore

from copiloto.memoria.cliente import Consolidacao, lembrancas, lembrar

from .conftest import DIMENSOES, EmbeddingsFalsos

NS = ("clientes", "c-001", "memorias")


def decide(**decisao):
    async def consolidar(fato, vizinhos):
        assert vizinhos == {"k1": "Mora em São Paulo."}
        return Consolidacao(**decisao)

    return consolidar


@pytest.mark.parametrize(
    ("decisao", "esperado"),
    [
        ({"acao": "substituir", "chave": "k1", "fato": "Mora em Curitiba."}, ["Mora em Curitiba."]),
        ({"acao": "ignorar"}, ["Mora em São Paulo."]),
        ({"acao": "novo"}, ["Mora em São Paulo.", "Mudou para Curitiba."]),
        # chave que não estava entre os vizinhos: o modelo não apaga fato que não viu
        (
            {"acao": "substituir", "chave": "k9", "fato": "Mora em Curitiba."},
            ["Mora em São Paulo.", "Mudou para Curitiba."],
        ),
    ],
)
async def test_fato_novo_passa_pela_consolidacao(store, decisao, esperado):
    await store.aput(NS, "k1", {"fato": "Mora em São Paulo."}, index=["fato"])
    await lembrar(store, "c-001", "Mudou para Curitiba.", decide(**decisao))
    assert sorted(i.value["fato"] for i in await store.asearch(NS)) == esperado


async def test_sem_consolidacao_o_fato_fica_a_parte(store):
    await store.aput(NS, "k1", {"fato": "Mora em São Paulo."}, index=["fato"])

    async def falha(fato, vizinhos):
        raise TimeoutError

    assert await lembrar(store, "c-001", "Mudou para Curitiba.", falha) == "Anotado na memória do cliente."
    assert len(await store.asearch(NS)) == 2


async def test_busca_manda_str_comum_para_os_embeddings():
    tipos = []

    class Anota(EmbeddingsFalsos):
        def embed_query(self, text):
            tipos.append(type(text))
            return super().embed_query(text)

    store = InMemoryStore(index={"embed": Anota(), "dims": DIMENSOES})
    await store.aput(NS, "k1", {"fato": "Mora em São Paulo."}, index=["fato"])
    # o `.text` é uma subclasse de str que também é função: com ela, os embeddings do Gemini respondem 500
    assert await lembrancas(store, "c-001", HumanMessage("Onde eu moro?").text) == ["Mora em São Paulo."]
    assert tipos[-1] is str
