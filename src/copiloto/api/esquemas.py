"""Contratos da API (entrada validada na borda, saída estável para o front)."""

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator


class ClienteResumo(BaseModel):
    id: str
    nome: str
    segmento: str


class NovoAtendimento(BaseModel):
    cliente_id: str
    atendente_id: str = Field("atendente-demo", max_length=64)  # shortcut: sem login; vem do token quando houver auth


class AtendimentoCriado(BaseModel):
    id: str


class NovaMensagem(BaseModel):
    texto: str = Field(min_length=1, max_length=2000)


class MensagemDaConversa(BaseModel):
    autor: Literal["cliente", "banco"]
    texto: str


class Consumo(BaseModel):
    tokens_entrada: int
    tokens_saida: int
    custo_usd: float | None  # estimado pela tabela de preços; None se algum modelo não estiver nela


class Atendimento(BaseModel):
    id: str
    cliente: ClienteResumo
    mensagens: list[MensagemDaConversa]
    pendente: dict[str, Any] | None
    consumo: Consumo | None


class DecisaoDeRevisao(BaseModel):
    acao: Literal["aprovar", "editar", "descartar"]
    texto: str | None = Field(None, max_length=4000)

    @model_validator(mode="after")
    def editar_exige_texto(self) -> Self:
        if self.acao == "editar" and not (self.texto or "").strip():
            raise ValueError("Para editar, envie o texto novo.")
        return self


class DecisaoDeAcao(BaseModel):
    type: Literal["approve", "reject"]
    message: str | None = Field(None, max_length=500)  # na recusa, o motivo que o agente vai ler


class DecisoesDeAcoes(BaseModel):
    decisoes: list[DecisaoDeAcao] = Field(min_length=1)


class MemoriaDoCliente(BaseModel):
    fatos: list[str]
    acoes: list[dict[str, Any]]
