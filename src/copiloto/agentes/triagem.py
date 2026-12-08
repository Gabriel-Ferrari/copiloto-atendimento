"""Triagem: decide quem cuida da mensagem.

Roteador misto: regras fixas resolvem o óbvio sem gastar chamada de modelo (e sem risco de o modelo
errar um caso de golpe); o modelo, com saída estruturada, fica com o resto.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, SystemMessage
from pydantic import Field, create_model

from copiloto.agentes.especialistas import Especialista

SEGURANCA, FORA_DO_ESCOPO, BOAS_VINDAS = "seguranca", "fora_escopo", "boas_vindas"


@dataclass(frozen=True)
class Regra:
    padrao: re.Pattern[str]
    destino: str
    motivo: str


# A ordem importa: a primeira que casar decide. Golpe com Pix ou cartão vai para o especialista,
# que consegue agir (MED, bloqueio); golpe sem produto vai direto para a segurança.
REGRAS_PADRAO = (
    Regra(
        re.compile(r"cart[ãa]o.{0,25}(roubad|furtad|perdid)|(perdi|roubaram|furtaram).{0,25}cart[ãa]o", re.I),
        "cartoes",
        "Perda ou roubo de cartão.",
    ),
    Regra(
        # com cartão ou fatura na mesma frase, o Pix pode ser só o meio ("paguei a fatura com Pix"): o modelo decide
        re.compile(r"^(?!.*\b(?:cart[ãa]o|fatura)).*\bpix\b", re.I | re.S),
        "pix",
        "A mensagem fala de Pix.",
    ),
    Regra(
        re.compile(r"\b(golpe|golpista|estelionat|sequestr|amea[çc])", re.I),
        SEGURANCA,
        "Relato de golpe sem produto: segurança primeiro.",
    ),
    Regra(
        # a mensagem inteira é cumprimento ou pedido de ajuda; com qualquer assunto junto, não casa
        re.compile(
            r"^\W*(?:(?:oi+|ol[áa]|opa|e a[íi]|bom dia|boa tarde|boa noite|tudo bem|tudo bom|"
            r"preciso de ajuda|me ajuda|ajuda)\W*)+$",
            re.I,
        ),
        BOAS_VINDAS,
        "Só um cumprimento, sem assunto.",
    ),
)


@dataclass(frozen=True)
class Decisao:
    destino: str
    por: Literal["regra", "modelo"]
    motivo: str


class Triagem:
    def __init__(
        self, modelo: BaseChatModel, especialistas: Sequence[Especialista], regras: Sequence[Regra] = REGRAS_PADRAO
    ) -> None:
        opcoes = {e.nome: e.descricao for e in especialistas}
        opcoes[SEGURANCA] = (
            "Golpe ou tentativa de golpe (SMS, ligação ou mensagem falsa em nome do banco), ameaça ou extorsão, "
            "quando não há compra no cartão nem Pix já feito para resolver."
        )
        opcoes[BOAS_VINDAS] = "Só cumprimento ou pedido de ajuda, sem dizer o assunto."
        opcoes[FORA_DO_ESCOPO] = "Assunto que não é deste banco ou que nenhum especialista atende."
        Saida = create_model(
            "SaidaDaTriagem",
            categoria=(Literal[tuple(opcoes)], Field(description="Quem deve cuidar da última mensagem do cliente.")),
            motivo=(str, Field(description="Uma frase curta com o porquê.")),
        )
        self._regras = tuple(regras)
        self._classificador = modelo.with_structured_output(Saida)
        self._prompt = SystemMessage(
            "Você faz a triagem do atendimento de um banco. Classifique a ÚLTIMA mensagem do cliente "
            "(as anteriores são só contexto) em uma categoria:\n" + "\n".join(f"- {n}: {d}" for n, d in opcoes.items())
        )

    def por_regra(self, texto: str) -> Decisao | None:
        regra = next((r for r in self._regras if r.padrao.search(texto)), None)
        return Decisao(regra.destino, "regra", regra.motivo) if regra else None

    async def decidir(self, mensagens: Sequence[AnyMessage]) -> Decisao:
        if decisao := self.por_regra(mensagens[-1].text):
            return decisao
        saida = await self._classificador.ainvoke([self._prompt, *mensagens[-6:]])
        return Decisao(saida.categoria, "modelo", saida.motivo)
