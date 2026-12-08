"""Conferência do token do Google, sem rede: a biblioteca do Google é trocada por uma falsa."""

import time

import pytest
from google.oauth2 import id_token

from copiloto.api.login import Atendente, TokenInvalido, login_google


def conferido(monkeypatch, resultado):
    chamadas = []

    def falso(token, pedido, audience):
        chamadas.append(audience)
        if isinstance(resultado, Exception):
            raise resultado
        return resultado

    monkeypatch.setattr(id_token, "verify_oauth2_token", falso)
    return chamadas


def test_token_valido_vira_atendente_e_confere_uma_vez(monkeypatch):
    chamadas = conferido(monkeypatch, {"sub": "123", "name": "Maria", "exp": time.time() + 3600})
    login = login_google("meu-app")
    assert login.verificar("t") == login.verificar("t") == Atendente("google-123", "Maria")
    assert chamadas == ["meu-app"]  # a audiência é este app; o segundo pedido usa o cache


def test_token_vencido_depois_de_conferido(monkeypatch):
    conferido(monkeypatch, {"sub": "123", "name": "Maria", "exp": time.time() - 1})
    with pytest.raises(TokenInvalido):
        login_google("meu-app").verificar("t")


def test_assinatura_ou_app_errado(monkeypatch):
    conferido(monkeypatch, ValueError("Token used too late"))
    with pytest.raises(TokenInvalido):
        login_google("meu-app").verificar("t")
