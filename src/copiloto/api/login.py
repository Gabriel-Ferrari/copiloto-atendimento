"""Quem é o atendente. O login é opcional: sem token, ele é um visitante, identificado por um ID aleatório que o
front guarda no navegador; com a conta Google, pelo Cognito, ele tem os próprios atendimentos em qualquer navegador,
sem senha guardada aqui.

O front leva o atendente à página de login do Cognito, que o manda ao Google (o Google federado). Na volta, troca o
código pelos tokens e manda o de identidade (ID token, válido por 1 hora) em cada pedido. A API confere assinatura,
emissor, validade, se o token foi emitido para o app do front e se é mesmo o de identidade. O `atendente_id` sai
dele, nunca do corpo da requisição.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import jwt

PREFIXO_GOOGLE = "google-"
PREFIXO_COGNITO = "cognito-"


@dataclass(frozen=True)
class Atendente:
    id: str
    nome: str

    @property
    def anonimo(self) -> bool:
        """Visitante ou demo: não entrou."""
        return not self.id.startswith((PREFIXO_GOOGLE, PREFIXO_COGNITO))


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
class LoginCognito:
    # nenhum dos dois é segredo: o front precisa deles para levar o atendente à página de login
    dominio: str  # https://<prefixo>.auth.<região>.amazoncognito.com
    client_id: str  # o app do front, público (code com PKCE, sem segredo)
    verificar: Callable[[str], Atendente]


def login_cognito(pool_id: str, client_id: str, dominio: str) -> LoginCognito:
    regiao = pool_id.split("_")[0]  # o ID do pool começa pela Região: us-east-2_AbC123
    emissor = f"https://cognito-idp.{regiao}.amazonaws.com/{pool_id}"
    # as chaves públicas do pool, buscadas na primeira conferência e guardadas
    chaves = jwt.PyJWKClient(f"{emissor}/.well-known/jwks.json")

    def verificar(token: str) -> Atendente:
        try:
            chave = chaves.get_signing_key_from_jwt(token)
            dados = jwt.decode(
                token,
                chave,
                algorithms=["RS256"],
                audience=client_id,
                issuer=emissor,
                options={"require": ["exp", "iat", "sub", "token_use"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise  # Cognito fora do ar não é token inválido
        except (jwt.InvalidTokenError, jwt.PyJWKClientError) as erro:
            raise TokenInvalido from erro
        if dados["token_use"] != "id":  # o de acesso também é assinado pelo pool, mas não diz quem é o atendente
            raise TokenInvalido
        return Atendente(id=_id(dados), nome=dados.get("name") or dados.get("email", ""))

    return LoginCognito(dominio, client_id, verificar)


def _id(dados: dict[str, Any]) -> str:
    """Quem entra pelo Google fica com o ID do Google, o mesmo de antes do Cognito: os clientes e atendimentos dele
    continuam dele. O `sub` do Cognito só para quem entrar de outro jeito."""
    google = next((i["userId"] for i in dados.get("identities", []) if i.get("providerName") == "Google"), None)
    return f"{PREFIXO_GOOGLE}{google}" if google else f"{PREFIXO_COGNITO}{dados['sub']}"
