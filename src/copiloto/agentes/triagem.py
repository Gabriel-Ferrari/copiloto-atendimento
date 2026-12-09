"""Triagem: decide quem cuida da mensagem. Com mais de um assunto, devolve um especialista por assunto e diz qual
assunto espera o resultado de outro ("cancela o Pix agendado e me diz como fica meu saldo": conta espera pix).

Roteador misto: regras fixas resolvem o óbvio sem gastar chamada de modelo (e sem risco de o modelo
errar um caso de golpe); o modelo, com saída estruturada, fica com o resto.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, SystemMessage
from pydantic import Field, create_model

from copiloto.agentes.especialistas import Especialista
from copiloto.agentes.fila import saida_estruturada

SEGURANCA, FORA_DO_ESCOPO, BOAS_VINDAS = "seguranca", "fora_escopo", "boas_vindas"


@dataclass(frozen=True)
class Regra:
    padrao: re.Pattern[str]
    destino: str
    motivo: str


# A ordem importa: a primeira que casar decide. Golpe com Pix ou cartão vai para o especialista,
# que consegue agir (MED, bloqueio); golpe sem produto vai direto para a segurança.
# Regra é para mensagem de um assunto só: com assunto da conta junto ("perdi meu cartão e quero saber meu saldo"), a
# regra mandaria só para um especialista e o outro pedido ficaria sem resposta. Aí o modelo decide.
_SEM_CONTA = r"^(?!.*\b(?:saldo|extrato|tarifa|pacote))"
REGRAS_PADRAO = (
    Regra(
        re.compile(
            _SEM_CONTA + r".*(?:cart(?:[ãa]o|[õo]es).{0,25}(roubad|furtad|perdid)|"
            r"(perdi|roubaram|furtaram).{0,25}cart(?:[ãa]o|[õo]es))",
            re.I | re.S,
        ),
        "cartoes",
        "Perda ou roubo de cartão.",
    ),
    Regra(
        # com cartão, fatura ou assunto da conta na mesma frase, pode haver outro pedido ou o Pix ser só o meio
        # ("paguei a fatura com Pix"): o modelo decide
        re.compile(r"^(?!.*\b(?:cart(?:[ãa]o|[õo]es)|fatura|saldo|extrato|tarifa|pacote)).*\bpix\b", re.I | re.S),
        "pix",
        "A mensagem fala de Pix.",
    ),
    Regra(
        # com produto na mensagem (o Pix já caiu na regra acima, se estava sozinho), o modelo decide quem age
        re.compile(
            r"^(?!.*\b(?:pix|cart(?:[ãa]o|[õo]es)|fatura|compra|saldo|extrato|tarifa|pacote))"
            r".*\b(golpe|golpista|estelionat|sequestr|amea[çc])",
            re.I | re.S,
        ),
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
    destinos: tuple[str, ...]  # especialistas na ordem em que vão responder; resposta fixa vem sozinha
    por: Literal["regra", "modelo"]
    motivo: str
    # assunto → os assuntos cujo resultado ele usa na resposta; quem não está aqui roda na primeira onda
    espera: dict[str, list[str]] = field(default_factory=dict)
    # o pedido fora do escopo que veio junto dos atendidos ("meu saldo e opções de investimento"): o aviso é fixo
    fora_do_escopo: str = ""


def _depende(assunto: str, de: str, espera: dict[str, list[str]]) -> bool:
    """`assunto` espera `de`, direta ou indiretamente."""
    vistos, pilha = set(), [assunto]
    while pilha:
        for outro in espera.get(pilha.pop(), []):
            if outro == de:
                return True
            if outro not in vistos:
                vistos.add(outro)
                pilha.append(outro)
    return False


def sanear_dependencias(
    destinos: Sequence[str], pares: Sequence[tuple[str, str]]
) -> tuple[tuple[str, ...], dict[str, list[str]]]:
    """A saída do modelo é fronteira de confiança: só vale a dependência entre dois assuntos diferentes da mensagem.
    Num ciclo não dá para saber quem vem antes, então nenhuma dependência do ciclo fica e eles rodam juntos.
    Devolve os destinos reordenados para cada um vir depois dos que ele espera, que é a ordem da resposta juntada."""
    espera: dict[str, list[str]] = {}
    for assunto, de in pares:
        if assunto in destinos and de in destinos and assunto != de and de not in espera.get(assunto, []):
            espera.setdefault(assunto, []).append(de)
    espera = {a: validas for a, des in espera.items() if (validas := [d for d in des if not _depende(d, a, espera)])}
    ordem: list[str] = []

    def ordenar(assunto: str) -> None:
        for de in espera.get(assunto, []):
            ordenar(de)
        if assunto not in ordem:
            ordem.append(assunto)

    for assunto in destinos:
        ordenar(assunto)
    return tuple(ordem), espera


class Triagem:
    def __init__(
        self,
        modelo: BaseChatModel,
        especialistas: Sequence[Especialista],
        regras: Sequence[Regra] = REGRAS_PADRAO,
        reservas: Sequence[BaseChatModel] = (),
    ) -> None:
        opcoes = {e.nome: e.descricao for e in especialistas}
        opcoes[SEGURANCA] = (
            "Golpe ou tentativa de golpe (SMS, ligação ou mensagem falsa em nome do banco), ameaça ou extorsão, "
            "quando não há compra no cartão nem Pix já feito para resolver."
        )
        opcoes[BOAS_VINDAS] = (
            "Só cumprimento ou pedido de ajuda sem dizer o assunto ('oi', 'preciso de ajuda'), ou o cliente encerrando "
            "ou desistindo ('obrigado', 'esquece', 'deixa pra lá'). Mensagem que diz um assunto, mesmo um que não "
            "atendemos, não é boas_vindas."
        )
        opcoes[FORA_DO_ESCOPO] = (
            "Assunto que nenhum especialista acima atende, mesmo sendo de banco: investimentos e aplicações, "
            "empréstimo, financiamento, seguro, consórcio, previdência, câmbio. Também o que não é de banco."
        )
        Categoria = Literal[tuple(opcoes)]
        # um par por dependência, em vez de um dict com o assunto na chave: esquema fixo, que o Nova e o Mistral seguem
        Dependencia = create_model(
            "Dependencia",
            assunto=(Categoria, Field(description="O assunto que precisa do resultado do outro.")),
            espera=(Categoria, Field(description="O assunto que precisa ser resolvido antes.")),
        )
        Saida = create_model(
            "SaidaDaTriagem",
            categorias=(
                list[Categoria],
                Field(
                    min_length=1,
                    description="Quem deve cuidar da última mensagem do cliente: uma categoria por assunto, na ordem "
                    "em que aparecem. Mais de uma só quando o cliente pede coisas de assuntos diferentes.",
                ),
            ),
            dependencias=(
                list[Dependencia],
                Field(
                    default_factory=list,
                    description="Só quando a resposta de um assunto precisa do resultado de outro da mesma mensagem. "
                    "Quase sempre vazia.",
                ),
            ),
            fora_do_escopo=(
                str,
                Field(
                    default="",
                    description="Com fora_escopo junto de outra categoria: o pedido fora do escopo em poucas palavras, "
                    "como 'investimentos'. Vazio nos outros casos.",
                ),
            ),
            motivo=(str, Field(description="Uma frase curta com o porquê.")),
        )
        self._especialistas = {e.nome for e in especialistas}
        self._regras = tuple(regras)
        self._classificador = saida_estruturada(modelo, reservas, Saida)
        self._prompt = SystemMessage(
            "Você faz a triagem do atendimento de um banco. Classifique a ÚLTIMA mensagem do cliente "
            "(as anteriores são só contexto) em uma ou mais categorias, uma por assunto:\n"
            + "\n".join(f"- {n}: {d}" for n, d in opcoes.items())
            + "\n\nAssunto é o que o cliente quer resolver; uma palavra solta, como 'cartão', já diz o assunto. Pix, "
            "cartão ou conta citados só como meio de "
            "pagamento, causa ou parte do relato não são assunto à parte: 'paguei a fatura com Pix' é só cartões, e "
            "'SMS pedindo um Pix para desbloquear o cartão' é só segurança. Use mais de uma categoria apenas quando "
            "houver dois pedidos, como 'meu limite do Pix e quais são meus cartões'. Um pedido atendido e outro fora "
            "do escopo na mesma mensagem levam as duas categorias: 'meu saldo e opções de investimento' é conta e "
            "fora_escopo. Use as mensagens anteriores para entender a última: depois de um pedido de investimento, "
            "'quero uma carteira equilibrada' continua fora_escopo.\n\n"
            "Com mais de uma categoria, diga em dependencias quando um assunto só pode ser respondido depois do "
            "resultado de outro: em 'cancela o Pix agendado e me diz como fica meu saldo', conta espera pix, porque "
            "o saldo muda com o cancelamento. Assuntos que se resolvem cada um por si não têm dependência: 'meu "
            "limite do Pix e quais são meus cartões' fica com dependencias vazia."
        )

    def por_regra(self, texto: str) -> Decisao | None:
        regra = next((r for r in self._regras if r.padrao.search(texto)), None)
        return Decisao((regra.destino,), "regra", regra.motivo) if regra else None

    async def decidir(self, mensagens: Sequence[AnyMessage]) -> Decisao:
        if decisao := self.por_regra(mensagens[-1].text):
            return decisao
        saida = await self._classificador.ainvoke([self._prompt, *mensagens[-6:]])
        # um especialista por assunto, sem repetir; resposta fixa só quando nenhum especialista se aplica
        especialistas = tuple(dict.fromkeys(c for c in saida.categorias if c in self._especialistas))
        if not especialistas:
            return Decisao((saida.categorias[0],), "modelo", saida.motivo)
        destinos, espera = sanear_dependencias(especialistas, [(d.assunto, d.espera) for d in saida.dependencias])
        fora = (saida.fora_do_escopo.strip() or "esse outro assunto") if FORA_DO_ESCOPO in saida.categorias else ""
        return Decisao(destinos, "modelo", saida.motivo, espera, fora)
