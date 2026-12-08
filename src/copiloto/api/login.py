"""Quem é o atendente. O login é opcional: sem token, ele é um visitante, identificado por um ID aleatório que o
front guarda no navegador; com a conta Google, ele tem os próprios atendimentos em qualquer navegador, sem senha
guardada aqui.

O front recebe do Google um token de identidade (ID token, válido por 1 hora) e o manda em cada pedido. A API
confere assinatura, emissor, validade e se o token foi emitido para este app. O `atendente_id` sai dele, nunca do
corpo da requisição.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID

from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2 import id_token

PREFIXO_GOOGLE = "google-"


@dataclass(frozen=True)
class Atendente:
    id: str
    nome: str

    @property
    def anonimo(self) -> bool:
        """Visitante ou demo: não entrou com o Google."""
        return not self.id.startswith(PREFIXO_GOOGLE)


# sem token e sem ID de visitante (chamadas diretas à API, como pelo /docs): todos dividem este atendente
ATENDENTE_DEMO = Atendente(id="atendente-demo", nome="Atendente demo")


def visitante(id_do_navegador: str | None) -> Atendente | None:
    """O ID que o front gera (UUID aleatório) separa os atendimentos de cada navegador. None se não for um UUID.

    shortcut: quem souber o ID vê os atendimentos do visitante, como num link secreto; os dados são fictícios.
    """
    try:
        return Atendente(id=f"visitante-{UUID(id_do_navegador)}", nome="Visitante")
    except (TypeError, ValueError):
        return None


class TokenInvalido(Exception):
    """Token vencido, de outro app ou com assinatura que não confere."""


@dataclass(frozen=True)
class LoginGoogle:
    client_id: str  # não é segredo: o front precisa dele para mostrar o botão do Google
    verificar: Callable[[str], Atendente]


def login_google(client_id: str) -> LoginGoogle:
    pedido = Request()

    @lru_cache(maxsize=256)
    def conferir(token: str) -> dict[str, Any]:
        # busca as chaves públicas do Google: o mesmo token chega em todo pedido, então confere uma vez só
        return id_token.verify_oauth2_token(token, pedido, audience=client_id)

    def verificar(token: str) -> Atendente:
        try:
            dados = conferir(token)
        except exceptions.TransportError:
            raise  # Google fora do ar não é token inválido
        except (ValueError, exceptions.GoogleAuthError) as erro:
            raise TokenInvalido from erro
        if dados["exp"] < time.time():  # o cache guarda o token conferido, mas não sabe que ele venceu depois
            raise TokenInvalido
        return Atendente(id=f"{PREFIXO_GOOGLE}{dados['sub']}", nome=dados.get("name") or dados.get("email", ""))

    return LoginGoogle(client_id, verificar)
