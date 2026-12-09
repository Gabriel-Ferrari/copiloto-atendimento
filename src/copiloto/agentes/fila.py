"""Fila de modelos: quando um falha (limite, alta demanda, saída fora do formato), o próximo da fila responde."""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel


class SaidaFora(Exception):
    """O modelo respondeu, mas não no formato pedido."""


def exigir_formato(saida: BaseModel | None) -> BaseModel:
    # sem isso, o modelo que responde em texto em vez de chamar a ferramenta do esquema devolve None, que não é erro:
    # a fila não passa a vez, e quem usa a saída quebra adiante
    if saida is None:
        raise SaidaFora("o modelo não devolveu a saída no formato pedido")
    return saida


def saida_estruturada(modelo: BaseChatModel, reservas: Sequence[BaseChatModel], esquema: type[BaseModel]) -> Runnable:
    principal, *resto = (
        m.with_structured_output(esquema) | RunnableLambda(exigir_formato) for m in (modelo, *reservas)
    )
    return principal.with_fallbacks(resto) if resto else principal
