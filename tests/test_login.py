"""Conferência do token do Cognito, sem rede: os tokens são assinados aqui, e as chaves públicas vêm de um JWKS falso."""

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from copiloto.api.login import Atendente, TokenInvalido, login_cognito

POOL = "us-east-2_Teste"
EMISSOR = f"https://cognito-idp.us-east-2.amazonaws.com/{POOL}"
CHAVE = rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def buscas(monkeypatch):
    """O JWKS do pool, contado: a chave pública de CHAVE, com o kid "k1"."""
    chamadas = []
    publica = jwt.algorithms.RSAAlgorithm.to_jwk(CHAVE.public_key(), as_dict=True) | {"kid": "k1", "use": "sig"}

    def buscar(cliente):
        chamadas.append(cliente.uri)
        return {"keys": [publica]}

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", buscar)
    return chamadas


def token(chave=CHAVE, kid="k1", **mudancas) -> str:
    agora = int(time.time())
    dados = {
        "sub": "abc-123",
        "aud": "app-do-front",
        "iss": EMISSOR,
        "token_use": "id",
        "iat": agora,
        "exp": agora + 3600,
        "name": "Maria Souza",
        "email": "maria@exemplo.com",
        "identities": [{"providerName": "Google", "userId": "1098", "providerType": "Google"}],
    } | mudancas
    return jwt.encode({k: v for k, v in dados.items() if v is not None}, chave, algorithm="RS256", headers={"kid": kid})


def login():
    return login_cognito(POOL, "app-do-front", "https://copiloto.auth.us-east-2.amazoncognito.com")


def test_quem_entrou_pelo_google_mantem_o_id_de_antes_do_cognito(buscas):
    conferir = login().verificar
    # o ID do Google, não o do Cognito: os clientes e atendimentos de quem já entrava com o Google continuam dele
    assert conferir(token()) == conferir(token()) == Atendente("google-1098", "Maria Souza")
    assert buscas == [f"{EMISSOR}/.well-known/jwks.json"]  # as chaves do pool, buscadas uma vez só


def test_sem_google_o_id_vem_do_cognito(buscas):
    assert login().verificar(token(identities=None, name=None)) == Atendente("cognito-abc-123", "maria@exemplo.com")


@pytest.mark.parametrize(
    "mudancas",
    [
        {"token_use": "access"},  # o token de acesso não diz quem é o atendente
        {"aud": "outro-app"},
        {"iss": "https://cognito-idp.us-east-2.amazonaws.com/us-east-2_Outro"},
        {"exp": int(time.time()) - 1},
        {"token_use": None},
    ],
    ids=["token-de-acesso", "outro-app", "outro-pool", "vencido", "sem-token-use"],
)
def test_token_que_nao_e_deste_app_ou_venceu(buscas, mudancas):
    with pytest.raises(TokenInvalido):
        login().verificar(token(**mudancas))


def test_assinatura_que_nao_confere(buscas):
    outra = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(TokenInvalido):
        login().verificar(token(chave=outra))
    with pytest.raises(TokenInvalido):  # uma chave que o pool não tem
        login().verificar(token(chave=outra, kid="k9"))
    with pytest.raises(TokenInvalido):
        login().verificar("nem-é-um-token")


def test_cognito_fora_do_ar_nao_e_token_invalido(monkeypatch):
    def fora(_):
        raise jwt.PyJWKClientConnectionError("sem rede")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fora)
    with pytest.raises(jwt.PyJWKClientConnectionError):  # vira 500, não 401: o atendente não perde a sessão
        login().verificar(token())
