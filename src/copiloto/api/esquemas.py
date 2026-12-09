"""Contratos da API (entrada validada na borda, saída estável para o front)."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator


class ClienteResumo(BaseModel):
    id: str
    nome: str
    segmento: str
    criado: bool  # False: cópia de um cliente do arquivo, que não muda de nome nem sai


class NomeDoCliente(BaseModel):
    # o nome vai para o prompt dos agentes: só letras, espaço, apóstrofo e hífen, sem quebra de linha
    nome: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80, pattern=r"^[A-Za-zÀ-ÖØ-öø-ÿ' -]+$")
    ]


class NovoCliente(NomeDoCliente):
    segmento: str = Field(max_length=40)


class Cognito(BaseModel):
    dominio: str
    client_id: str


class ComoEntrar(BaseModel):
    cognito: Cognito | None  # None: a API roda sem login


class NovoAtendimento(BaseModel):
    cliente_id: str  # o atendente vem do token, nunca daqui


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


ValorCorrigido = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class DecisaoDeAcao(BaseModel):
    type: Literal["approve", "edit", "reject"]
    message: str | None = Field(None, max_length=500)  # na recusa, o motivo que o agente vai ler
    args: dict[str, ValorCorrigido] | None = Field(None, max_length=10)  # na edição, só os campos corrigidos

    @model_validator(mode="after")
    def args_so_na_edicao(self) -> Self:
        if (self.type == "edit") != bool(self.args):
            raise ValueError("Mande args na edição, e só nela.")
        return self


class DecisoesDeAcoes(BaseModel):
    decisoes: list[DecisaoDeAcao] = Field(min_length=1)


class FatoGuardado(BaseModel):
    chave: str
    fato: str


class MemoriaDoCliente(BaseModel):
    fatos: list[FatoGuardado]
    acoes: list[dict[str, Any]]
