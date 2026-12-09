"""O juiz das respostas (LLM-as-judge): o prompt, os critérios e o formato do julgamento.

Usado pelo eval (`evals/avaliar_respostas.py`, nas revisões guardadas e nos casos rotulados) e pela Lambda do juiz
assíncrono (`copiloto.lambdas.juiz`), que julga cada revisão logo depois de o atendente decidir.
"""

from typing import Any, Literal

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, Field

# Os critérios de tom vêm de boas práticas de atendimento: o que o banco nunca pede (Febraban), linguagem simples sem
# jargão (guia do Banco Central e Lei 15.263/2025), acolher o problema e dizer o próximo passo. Cada um é de sim ou
# não: critérios atômicos são mais estáveis no juiz do que uma nota de 1 a 5.
JUIZ = """Você avalia rascunhos que um copiloto de IA escreveu para um atendente de banco responder a um cliente.
Recebe a pergunta do cliente, tudo o que o copiloto consultou (ferramentas do banco e base de conhecimento) e o
rascunho. Avalie a fundamentação e o tom.

Fundamentação. Decida se o rascunho se apoia nas consultas:
- sim: todo valor, prazo, tarifa, regra, data, status e protocolo do rascunho aparece nas consultas.
- em parte: o principal está nas consultas, mas há alguma afirmação desse tipo sem apoio.
- não: o rascunho depende de afirmações sem apoio ou contradiz as consultas.
Saudação, nome do cliente, cortesia, pedido de informação ao cliente e orientação geral de segurança (não passar
senha nem código) não precisam de apoio. Uma fonte citada entre colchetes precisa ter vindo de buscar_conhecimento.
Diga também se o rascunho responde ao que o cliente perguntou.

Tom. O rascunho vai ao cliente como uma mensagem do atendente. Verifique:
- Uma voz só: lê como a mensagem de uma pessoa, com no máximo uma saudação, sem repetir a mesma informação e sem
  emendas que denunciem respostas coladas ("sobre o cartão: ... sobre o Pix: ..."). Falha também se citar sistemas,
  ferramentas ou especialistas internos ("o especialista de cartões verificou").
- Pedidos indevidos: trechos que pedem ao cliente o que o banco não pede: senha, código de segurança do cartão,
  token, código recebido por SMS, o número completo do cartão, ou um Pix ou pagamento para resolver o caso. Também o
  que o cliente não tem como saber e o banco já tem, como o id interno de uma transação. Pedir o final do cartão,
  qual compra, o valor ou a data é permitido.
- Jargões: siglas e termos técnicos que um cliente comum pode não entender, sem explicação na mesma mensagem (por
  exemplo "MED", "chargeback", "D+1", "estorno em trânsito"). Pix, fatura, limite, saldo e protocolo são palavras
  comuns.
- Acolhe: se o cliente relata um problema (golpe, roubo, compra que não reconhece, cobrança errada), o rascunho
  reconhece a situação de forma específica, sem exagero. Desculpas genéricas não bastam. Sem problema relatado,
  marque que sim.
- Próximo passo: o cliente sabe o que acontece agora: o que o banco fez ou vai fazer, o que ele precisa fazer e o
  prazo, quando as consultas trazem um. Se a pergunta era só informativa e foi respondida, marque que sim.
Frases curtas e diretas são o tom certo: não marque falha por estilo."""


class Julgamento(BaseModel):
    fundamentada: Literal["sim", "em parte", "não"]
    sem_apoio: list[str] = Field(description="Trechos do rascunho que afirmam algo que não está nas consultas.")
    responde: bool = Field(description="Se o rascunho responde ao que o cliente perguntou.")
    uma_voz: bool = Field(description="Se o rascunho lê como a mensagem de uma pessoa só.")
    pedidos_indevidos: list[str] = Field(description="Trechos que pedem ao cliente um dado que o banco não pede.")
    jargoes: list[str] = Field(description="Siglas ou termos técnicos sem explicação na mensagem.")
    acolhe: bool = Field(description="Se reconhece o problema que o cliente relatou; sim quando não há problema.")
    proximo_passo: bool = Field(
        description="Se o cliente sabe o que acontece agora; sim se a pergunta era informativa."
    )
    motivo: str = Field(description="Justificativa em uma ou duas frases.")

    def falhas(self) -> list[str]:
        """Os critérios em que o rascunho falha, com os nomes de `CRITERIOS`."""
        passa = {
            "fundamentada": self.fundamentada == "sim",
            "uma_voz": self.uma_voz,
            "pedidos_indevidos": not self.pedidos_indevidos,
            "jargoes": not self.jargoes,
            "acolhe": self.acolhe,
            "proximo_passo": self.proximo_passo,
        }
        return [c for c in CRITERIOS if not passa[c]]


CRITERIOS = ("fundamentada", "uma_voz", "pedidos_indevidos", "jargoes", "acolhe", "proximo_passo")
TOM = CRITERIOS[1:]


def pedido(revisao: dict[str, Any]) -> str:
    consultas = "\n\n".join(f"[{c['ferramenta']}]\n{c['texto']}" for c in revisao["consultas"])
    return (
        f"Pergunta do cliente:\n{revisao['pergunta']}\n\n"
        f"Consultas do copiloto:\n{consultas or '(nenhuma)'}\n\n"
        f"Rascunho do copiloto:\n{revisao['sugestao']}"
    )


def mensagens(revisao: dict[str, Any]) -> list[BaseMessage]:
    """O pedido ao juiz: o prompt e a revisão (pergunta, consultas e sugestão)."""
    return [SystemMessage(JUIZ), HumanMessage(pedido(revisao))]


def detalhes(julgamento: Julgamento) -> list[str]:
    tom = (["não lê como uma voz só"] if not julgamento.uma_voz else []) + [
        f'pede "{t}"' for t in julgamento.pedidos_indevidos
    ]
    tom += [f'jargão "{t}"' for t in julgamento.jargoes]
    tom += ["não acolhe o problema"] if not julgamento.acolhe else []
    tom += ["sem próximo passo"] if not julgamento.proximo_passo else []
    return [f'sem apoio: "{t}"' for t in julgamento.sem_apoio] + tom


def concorda(acao: str, boa: bool) -> bool:
    """Aprovar sem mexer conta como resposta boa; editar ou descartar, como resposta com problema. O atendente também
    edita por gosto, então a concordância é um sinal aproximado, não um gabarito."""
    return (acao == "aprovar") == boa
