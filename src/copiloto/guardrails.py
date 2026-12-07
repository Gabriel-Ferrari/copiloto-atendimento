"""Proteções aplicadas antes de qualquer texto chegar ao modelo ou ser salvo."""

import re

_CARTAO = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")  # 13 a 19 dígitos, com ou sem espaço ou hífen
_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")


def mascarar(texto: str) -> str:
    """Mascara número de cartão (mantém os 4 últimos, que bastam para achar o cartão) e CPF.

    LGPD: o que não precisa ir ao modelo não vai, e o histórico salvo já fica sem o dado.
    """
    texto = _CARTAO.sub(lambda m: "**** " + re.sub(r"\D", "", m.group())[-4:], texto)
    return _CPF.sub("***.***.***-**", texto)


_CITACAO = re.compile(r"\[([^\]]+)\]")


def citacoes(texto: str) -> set[str]:
    return set(_CITACAO.findall(texto))


def citacoes_sem_base(resposta: str, consultado: list[str]) -> list[str]:
    """Fontes citadas na resposta que não vieram da base de conhecimento neste turno.

    O modelo às vezes inventa uma norma com cara de oficial; a revisão do atendente mostra o alerta.
    """
    fontes = set().union(*(citacoes(t) for t in consultado)) if consultado else set()
    return sorted(citacoes(resposta) - fontes)
