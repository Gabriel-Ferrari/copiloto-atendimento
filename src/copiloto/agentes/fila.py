"""Fila de modelos: quando um falha (cota do dia esgotada, alta demanda), o próximo da fila responde."""

from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from pydantic import BaseModel


def saida_estruturada(modelo: BaseChatModel, reservas: Sequence[BaseChatModel], esquema: type[BaseModel]) -> Runnable:
    principal, *resto = (m.with_structured_output(esquema) for m in (modelo, *reservas))
    return principal.with_fallbacks(resto) if resto else principal
