"""Contratos da API (entrada validada na borda, saída estável para o front)."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator


class ClienteResumo(BaseModel):
    id: str
    nome: str
    segmento: str


class NovoCliente(BaseModel):
    # o nome vai para o prompt dos agentes: só letras, espaço, apóstrofo e hífen, sem quebra de linha
    nome: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80, pattern=r"^[A-Za-zÀ-ÖØ-öø-ÿ' -]+$")
    ]
    segmento: str = Field(max_length=40)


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
