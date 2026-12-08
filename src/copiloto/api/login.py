"""Quem é o atendente. O login é opcional: sem token, ele é o atendente demo; com a conta Google, ele tem os
próprios atendimentos, sem senha guardada aqui.

O front recebe do Google um token de identidade (ID token, válido por 1 hora) e o manda em cada pedido. A API
confere assinatura, emissor, validade e se o token foi emitido para este app. O `atendente_id` sai dele, nunca do
corpo da requisição.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2 import id_token


@dataclass(frozen=True)
class Atendente:
    id: str
    nome: str


# shortcut: quem não entra com o Google usa este atendente, e os atendimentos dele são de todos os que não entraram;
# tornar o login obrigatório antes de publicar a API
ATENDENTE_DEMO = Atendente(id="atendente-demo", nome="Atendente demo")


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
        return Atendente(id=f"google-{dados['sub']}", nome=dados.get("name") or dados.get("email", ""))

    return LoginGoogle(client_id, verificar)
