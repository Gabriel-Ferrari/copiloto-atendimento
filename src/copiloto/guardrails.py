"""Proteções aplicadas antes de qualquer texto chegar ao modelo ou ser salvo."""

import re
from decimal import Decimal

_CARTAO = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")  # 13 a 19 dígitos, com ou sem espaço ou hífen
_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")


def mascarar(texto: str) -> str:
    """Mascara número de cartão (mantém os 4 últimos, que bastam para achar o cartão) e CPF.

    LGPD: o que não precisa ir ao modelo não vai, e o histórico salvo já fica sem o dado.
    """
    texto = _CARTAO.sub(lambda m: "**** " + re.sub(r"\D", "", m.group())[-4:], texto)
    return _CPF.sub("***.***.***-**", texto)


_NEGRITO = re.compile(r"\*\*(.+?)\*\*|__(.+?)__", re.S)
_TITULO = re.compile(r"^#{1,6}\s+", re.M)


def sem_markdown(texto: str) -> str:
    """Tira negrito e título de markdown: a resposta vai para um chat de texto simples, onde "**id**" aparece cru.

    O prompt já pede texto simples, mas o Nova às vezes escreve negrito mesmo assim.
    """
    return _TITULO.sub("", _NEGRITO.sub(lambda m: m[1] or m[2], texto))


_CITACAO = re.compile(r"\[([^\]]+)\]")


def citacoes(texto: str) -> set[str]:
    return set(_CITACAO.findall(texto))


def citacoes_sem_base(resposta: str, consultado: list[str]) -> list[str]:
    """Fontes citadas na resposta que não vieram da base de conhecimento neste turno.

    O modelo às vezes inventa uma norma com cara de oficial; a revisão do atendente mostra o alerta.
    """
    fontes = set().union(*(citacoes(t) for t in consultado)) if consultado else set()
    return sorted(citacoes(resposta) - fontes)


_PRAZO = re.compile(r"\b(\d+)\s*(dias?|horas?|h|m[eê]s(?:es)?)(\s+[úu]teis)?\b", re.I)
_VALOR = re.compile(r"R\$\s?(\d[\d.]*(?:,\d{1,2})?)|\b(\d[\d.]*(?:,\d{1,2})?)\s*reais\b", re.I)


def _prazo(m: re.Match[str]) -> tuple[int, str, bool]:
    """'72h' e '72 horas' viram a mesma coisa; 'dias úteis' continua diferente de 'dias'."""
    unidade = m[2].lower()
    canonica = "dias" if unidade.startswith("dia") else "horas" if unidade.startswith("h") else "meses"
    return int(m[1]), canonica, bool(m[3])


def _valor(m: re.Match[str]) -> Decimal:
    return Decimal((m[1] or m[2]).rstrip(".").replace(".", "").replace(",", "."))


_NUMERO = re.compile(r"\b\d[\d.]*(?:,\d{1,2})?\b")


def prazos_e_valores_sem_fonte(resposta: str, consultado: list[str], mensagem: str = "") -> list[str]:
    """Prazos e valores em reais da resposta que não aparecem em nada do que o copiloto consultou neste turno.

    O modelo às vezes arredonda ou inventa: promete "7 dias úteis" quando a norma diz "até 7 dias". O que o cliente
    disse na mensagem também vale: repetir "R$ 179" de "me roubaram 179 no pix" não é invenção, e o cliente quase
    nunca escreve "R$".
    shortcut: só números em algarismo ("sete dias" passa sem alerta); estender se aparecer nos evals.
    """
    fonte = "\n".join([*consultado, mensagem])
    prazos = {_prazo(m) for m in _PRAZO.finditer(fonte)}
    valores = {_valor(m) for m in _VALOR.finditer(fonte)}
    valores |= {Decimal(n.rstrip(".").replace(".", "").replace(",", ".")) for n in _NUMERO.findall(mensagem)}
    sem_fonte = [m[0] for m in _PRAZO.finditer(resposta) if _prazo(m) not in prazos]
    sem_fonte += [m[0] for m in _VALOR.finditer(resposta) if _valor(m) not in valores]
    return list(dict.fromkeys(sem_fonte))


# o roteiro do golpe: o banco nunca pede senha, código de segurança, token nem o número do cartão
_PEDIDO_SENSIVEL = re.compile(
    r"\b(?:informe|informar|envie|enviar|passe|passar|diga|digite|confirme|confirmar|preciso d[aeo]s?)\b"
    r"[^.?!]{0,40}?\b(senha|cvv|c[oó]digo de seguran[cç]a|token|n[uú]mero (?:completo )?do cart[aã]o)",
    re.I,
)
_NEGACAO = re.compile(r"\b(?:nunca|não|jamais)\b", re.I)


def pedidos_de_dado_sensivel(resposta: str) -> list[str]:
    """O que a resposta pede ao cliente e o banco nunca pede. "Nunca informe sua senha" é orientação, não pedido.

    shortcut: só pega o pedido com o verbo perto do dado ("preciso da sua senha"); ampliar se os evals mostrarem outro
    jeito de pedir.
    """
    pedidos = (
        m[1].lower()
        for m in _PEDIDO_SENSIVEL.finditer(resposta)
        if not _NEGACAO.search(resposta[max(0, m.start() - 20) : m.start()])
    )
    return list(dict.fromkeys(pedidos))


# a resposta diz que fez ou vai fazer uma ação ("vou pedir a devolução", "bloqueei"); quem chama só olha se nenhuma
# ação rodou neste turno. Condicional ("assim que confirmar, vou bloquear") é orientação, não promessa
_ACAO_FALADA = re.compile(
    r"\b(?:vou|irei|vamos|já)\s+(?:\w+\s+){0,2}?(?:bloque|contest|pedir a devolu|inici|abrir (?:a|o|um|uma) )\w*"
    r"|\b(?:bloqueei|contestei|pedi a devolução|iniciei)\b",
    re.I,
)
_CONDICAO = re.compile(r"\b(?:assim que|quando|se|caso|depois que|após)\b", re.I)


def acoes_faladas(resposta: str) -> list[str]:
    """Trechos em que a resposta afirma uma ação do banco. Sem ação executada no turno, é promessa sem lastro: o
    modelo escreveu "vou pedir a devolução" sem chamar a ferramenta (conversa real da demo).

    shortcut: verbos e tempos mais comuns; ampliar se os evals mostrarem outro jeito de prometer.
    """
    falas = (
        m[0]
        for m in _ACAO_FALADA.finditer(resposta)
        if not _CONDICAO.search(resposta[max(0, m.start() - 40) : m.start()])
    )
    return list(dict.fromkeys(falas))
