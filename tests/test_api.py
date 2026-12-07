"""A API de ponta a ponta com dependências falsas: SSE, pendências e validação na borda."""

import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from copiloto.api.app import criar_app
from copiloto.dependencias import Dependencias
from copiloto.grafo.montagem import montar_grafo

from .conftest import modelo


@pytest.fixture
def cliente_http(store, banco):
    @asynccontextmanager
    async def falsas():
        grafo = montar_grafo(modelo=modelo(), banco=banco, store=store, checkpointer=InMemorySaver())
        yield Dependencias(grafo=grafo, banco=banco, store=store)

    with TestClient(criar_app(falsas)) as http:
        yield http


def eventos(resposta) -> list[tuple[str, dict]]:
    lidos = []
    for bloco in resposta.text.strip().split("\n\n"):
        campos = dict(linha.split(": ", 1) for linha in bloco.splitlines() if ": " in linha)
        lidos.append((campos["event"], json.loads(campos["data"])))
    return lidos


def test_atendimento_com_golpe_ate_a_resposta_aprovada(cliente_http):
    assert [c["id"] for c in cliente_http.get("/api/clientes").json()] == ["c-001", "c-002", "c-003"]
    atendimento = cliente_http.post("/api/atendimentos", json={"cliente_id": "c-001"}).json()["id"]
    base = f"/api/atendimentos/{atendimento}"

    texto = "Caí num golpe, meu CPF 123.456.789-09 foi usado"
    recebidos = eventos(cliente_http.post(f"{base}/mensagens", json={"texto": texto}))
    nomes = [nome for nome, _ in recebidos]
    assert nomes == ["mensagem", "passo", "passo", "pendente", "fim"]
    assert "123.456" not in recebidos[0][1]["texto"]  # o CPF chega mascarado ao grafo e ao histórico
    assert recebidos[1][1] == {
        "etapa": "triagem",
        "destino": "seguranca",
        "por": "regra",
        "motivo": "Relato de golpe sem produto: segurança primeiro.",
    }
    assert recebidos[3][1]["tipo"] == "revisao"

    conflito = cliente_http.post(f"{base}/mensagens", json={"texto": "oi?"})
    assert conflito.status_code == 409

    revisado = eventos(
        cliente_http.post(f"{base}/revisao", json={"acao": "editar", "texto": "Ana, já acionei a segurança."})
    )
    assert revisado[0] == ("mensagem", {"autor": "banco", "texto": "Ana, já acionei a segurança."})

    conversa = cliente_http.get(base).json()
    assert [m["autor"] for m in conversa["mensagens"]] == ["cliente", "banco"]
    assert conversa["pendente"] is None


def test_validacao_na_borda(cliente_http):
    assert cliente_http.post("/api/atendimentos", json={"cliente_id": "c-999"}).status_code == 404
    atendimento = cliente_http.post("/api/atendimentos", json={"cliente_id": "c-002"}).json()["id"]
    assert cliente_http.post(f"/api/atendimentos/{atendimento}/mensagens", json={"texto": ""}).status_code == 422
    assert cliente_http.post(f"/api/atendimentos/{atendimento}/revisao", json={"acao": "aprovar"}).status_code == 409
    assert cliente_http.get("/api/atendimentos/nao-existe").status_code == 404
