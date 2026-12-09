"""API HTTP do copiloto. As rotas que rodam o grafo respondem em SSE, passo a passo."""

import logging
from collections.abc import AsyncIterable, AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.sse import EventSourceResponse, ServerSentEvent
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from copiloto.agentes.triagem import BOAS_VINDAS, FORA_DO_ESCOPO, SEGURANCA
from copiloto.api import esquemas as e
from copiloto.api.eventos import config_do, executar, pendencia, retomada
from copiloto.api.login import ATENDENTE_DEMO, Atendente, TokenInvalido, visitante
from copiloto.auditoria import Trilha
from copiloto.consumo import consumo_do_atendimento
from copiloto.dependencias import Dependencias, abrir_dependencias
from copiloto.dominio import Banco, Cliente, ClienteNaoEncontrado, Contexto, SegmentoDesconhecido, no_escopo
from copiloto.grafo.nos import registro_da_revisao
from copiloto.guardrails import mascarar
from copiloto.memoria.cliente import apagar_lembranca, todas_as_lembrancas
from copiloto.rastreio import ligar_rastreio

NS_ATENDIMENTOS = ("atendimentos",)
FIXAS = {SEGURANCA, FORA_DO_ESCOPO, BOAS_VINDAS}  # texto pronto, sem modelo: o juiz não julga
log = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False, description="ID token do Google (Sign in with Google)")


def _deps(request: Request) -> Dependencias:
    return request.app.state.deps


Deps = Annotated[Dependencias, Depends(_deps)]


def _atendente(
    deps: Deps,
    credenciais: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    x_visitante: Annotated[str | None, Header(description="ID aleatório do navegador, para quem não entrou")] = None,
) -> Atendente:
    """Sem token, o visitante deste navegador (ou o demo, sem ID). Síncrona de propósito: a primeira conferência de um
    token busca as chaves do Cognito, e o FastAPI roda dependências síncronas fora do laço de eventos."""
    if deps.login is None or credenciais is None:
        return visitante(x_visitante) or ATENDENTE_DEMO
    try:
        return deps.login.verificar(credenciais.credentials)
    except TokenInvalido:
        raise _nao_autenticado("A sessão expirou ou é inválida. Entre de novo.") from None


def _nao_autenticado(mensagem: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, mensagem, headers={"WWW-Authenticate": "Bearer"})


Eu = Annotated[Atendente, Depends(_atendente)]
publicas = APIRouter(prefix="/api")
rotas = APIRouter(prefix="/api", dependencies=[Depends(_atendente)])  # token inválido é 401 em todas


async def _sessao(atendimento_id: str, deps: Deps, atendente: Eu) -> Contexto:
    item = await deps.store.aget(NS_ATENDIMENTOS, atendimento_id)
    # atendimento de outro atendente responde como se não existisse
    if item is None or item.value["atendente_id"] != atendente.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Atendimento não encontrado.")
    try:
        deps.banco.buscar_cliente(item.value["cliente_id"])
    except ClienteNaoEncontrado:  # o atendente excluiu o cliente: o atendimento some junto
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Atendimento não encontrado.") from None
    return Contexto(**item.value)


Sessao = Annotated[Contexto, Depends(_sessao)]


def _cliente(cliente_id: str, deps: Deps, atendente: Eu) -> str:
    """O id que o front manda, no escopo de quem pede. Trocar o id na URL não abre o cliente de outro atendente:
    `c-001@outro` vira `c-001@outro@eu`, que não existe. Cliente criado por outro responde como se não existisse."""
    cliente_id = no_escopo(cliente_id, atendente.id)
    try:
        deps.banco.buscar_cliente(cliente_id)
    except ClienteNaoEncontrado:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cliente não encontrado.") from None
    return cliente_id


DoAtendente = Annotated[str, Depends(_cliente)]


def _criado(cliente_id: DoAtendente, deps: Deps) -> str:
    """Só o cliente que o atendente criou muda de nome ou sai. Depois do 404: o de outro atendente nem existe."""
    if not deps.banco.foi_criado(cliente_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Os clientes de exemplo não mudam de nome nem saem. Crie um cliente para isso."
        )
    return cliente_id


Criado = Annotated[str, Depends(_criado)]


async def _dentro_do_teto(deps: Deps, atendente: Eu) -> None:
    if motivo := await deps.teto.consumir(deps.store, atendente):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, motivo)


async def _pendente(deps: Dependencias, atendimento_id: str) -> dict[str, Any] | None:
    return pendencia(await deps.grafo.aget_state(config_do(atendimento_id)))


def _esperando(tipo: str | None):
    """Garante que o atendimento espera exatamente esta decisão (None: nenhuma) antes de rodar o grafo."""

    async def verificar(atendimento_id: str, contexto: Sessao, deps: Deps) -> Contexto:
        pendente = await _pendente(deps, atendimento_id)
        if (pendente or {}).get("tipo") != tipo:
            esperado = pendente["tipo"] if pendente else "nenhuma"
            raise HTTPException(status.HTTP_409_CONFLICT, f"Decisão pendente neste atendimento: {esperado}.")
        return contexto

    return verificar


async def _decisoes(atendimento_id: str, corpo: e.DecisoesDeAcoes, deps: Deps) -> list[tuple[dict, dict]]:
    """(ação pendente, decisão): uma decisão por ação, na mesma ordem. O HumanInTheLoopMiddleware de cada especialista
    casa as listas pela posição."""
    acoes = (await _pendente(deps, atendimento_id) or {}).get("acoes", [])
    if len(corpo.decisoes) != len(acoes):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Há {len(acoes)} ações pendentes: mande uma decisão para cada, na mesma ordem.",
        )
    return [(acao, _decisao(d, acao)) for d, acao in zip(corpo.decisoes, acoes, strict=True)]


def _decisao(decisao: e.DecisaoDeAcao, acao: dict[str, Any]) -> dict[str, Any]:
    if decisao.type != "edit" or decisao.args is None:
        return decisao.model_dump(exclude_none=True)
    if extras := sorted(set(decisao.args) - set(acao["args"])):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"{acao['nome']} não tem os campos: {', '.join(extras)}."
        )
    # o nome vem da ação pendente, nunca do corpo: corrigir os dados não troca a ação
    return {"type": "edit", "edited_action": {"name": acao["nome"], "args": {**acao["args"], **decisao.args}}}


def _resumo(cliente: Cliente, banco: Banco) -> e.ClienteResumo:
    # o front vê o id sem o escopo: o atendente sai do pedido, nunca do id
    return e.ClienteResumo(
        id=cliente.id.partition("@")[0],
        nome=cliente.nome,
        segmento=cliente.segmento,
        criado=banco.foi_criado(cliente.id),
    )


@publicas.get("/saude")
async def saude() -> dict[str, str]:
    """Para o health check do load balancer: responde sem tocar no modelo nem no banco."""
    return {"status": "ok"}


@publicas.get("/login")
async def como_entrar(deps: Deps) -> e.ComoEntrar:
    login = deps.login
    return e.ComoEntrar(cognito=e.Cognito(dominio=login.dominio, client_id=login.client_id) if login else None)


@rotas.get("/eu")
async def quem_sou(atendente: Eu) -> Atendente:
    return atendente


@rotas.get("/clientes")
async def listar_clientes(deps: Deps, atendente: Eu) -> list[e.ClienteResumo]:
    """Os do arquivo e os que este atendente criou."""
    return [_resumo(c, deps.banco) for c in deps.banco.listar_clientes(atendente.id)]


@rotas.post("/clientes", status_code=status.HTTP_201_CREATED)
async def criar_cliente(corpo: e.NovoCliente, deps: Deps, atendente: Eu) -> e.ClienteResumo:
    try:
        return _resumo(deps.banco.criar_cliente(corpo.nome, corpo.segmento, atendente.id), deps.banco)
    except SegmentoDesconhecido:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Segmento desconhecido.") from None


@rotas.patch("/clientes/{cliente_id}")
async def renomear_cliente(cliente_id: Criado, corpo: e.NomeDoCliente, deps: Deps) -> e.ClienteResumo:
    return _resumo(deps.banco.renomear_cliente(cliente_id, corpo.nome), deps.banco)


@rotas.delete("/clientes/{cliente_id}", status_code=status.HTTP_204_NO_CONTENT)
async def excluir_cliente(cliente_id: Criado, deps: Deps) -> None:
    """Os atendimentos dele passam a responder 404; memória e protocolos ficam no store, sem dono que os leia."""
    deps.banco.excluir_cliente(cliente_id)
    log.info("Cliente %s excluído.", cliente_id)


@rotas.get("/clientes/{cliente_id}/memoria")
async def memoria_do_cliente(cliente_id: DoAtendente, deps: Deps) -> e.MemoriaDoCliente:
    return e.MemoriaDoCliente(
        fatos=await todas_as_lembrancas(deps.store, cliente_id),
        acoes=await deps.registro.listar(cliente_id),
    )


@rotas.delete("/clientes/{cliente_id}/memoria/{chave}", status_code=status.HTTP_204_NO_CONTENT)
async def apagar_fato(cliente_id: DoAtendente, chave: str, deps: Deps) -> None:
    """Pedido do cliente (LGPD): o fato sai da memória e não volta mais ao prompt."""
    if not await apagar_lembranca(deps.store, cliente_id, chave):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fato não encontrado.")
    log.info("Fato %s do cliente %s apagado da memória.", chave, cliente_id)


@rotas.post("/atendimentos", status_code=status.HTTP_201_CREATED)
async def criar_atendimento(corpo: e.NovoAtendimento, deps: Deps, atendente: Eu) -> e.AtendimentoCriado:
    atendimento_id = str(uuid4())
    sessao = Contexto(cliente_id=_cliente(corpo.cliente_id, deps, atendente), atendente_id=atendente.id)
    await deps.store.aput(NS_ATENDIMENTOS, atendimento_id, vars(sessao), index=False)
    return e.AtendimentoCriado(id=atendimento_id)


@rotas.get("/atendimentos/{atendimento_id}")
async def ver_atendimento(atendimento_id: str, contexto: Sessao, deps: Deps) -> e.Atendimento:
    estado = await deps.grafo.aget_state(config_do(atendimento_id))
    mensagens = [
        e.MensagemDaConversa(autor="cliente" if m.type == "human" else "banco", texto=m.text)
        for m in estado.values.get("messages", [])
    ]
    return e.Atendimento(
        id=atendimento_id,
        cliente=_resumo(deps.banco.buscar_cliente(contexto.cliente_id), deps.banco),
        mensagens=mensagens,
        pendente=pendencia(estado),
        consumo=await consumo_do_atendimento(deps.store, atendimento_id),
    )


@rotas.post("/atendimentos/{atendimento_id}/mensagens", response_class=EventSourceResponse)
async def enviar_mensagem(
    atendimento_id: str,
    corpo: e.NovaMensagem,
    contexto: Annotated[Contexto, Depends(_esperando(None))],
    _: Annotated[None, Depends(_dentro_do_teto)],  # depois do 409: pedido recusado não gasta o teto
    deps: Deps,
) -> AsyncIterable[ServerSentEvent]:
    texto = mascarar(corpo.texto)
    yield ServerSentEvent(data={"autor": "cliente", "texto": texto}, event="mensagem")
    trilha = Trilha(deps.auditoria, contexto, atendimento_id)
    async for evento in executar(deps.grafo, {"messages": [HumanMessage(texto)]}, contexto, atendimento_id):
        await trilha.observar(evento.event, evento.data)
        yield evento


@rotas.post("/atendimentos/{atendimento_id}/acoes", response_class=EventSourceResponse)
async def decidir_acoes(
    atendimento_id: str,
    contexto: Annotated[Contexto, Depends(_esperando("acoes"))],  # antes de _decisoes: 409 vem primeiro
    decisoes: Annotated[list[tuple[dict, dict]], Depends(_decisoes)],
    deps: Deps,
) -> AsyncIterable[ServerSentEvent]:
    for acao, d in decisoes:
        # o modelo continua com a chamada que propôs; a trilha mostra os dados que vão rodar de fato
        if d["type"] == "edit":
            corrigida = d["edited_action"]
            dados = {"etapa": "editada", "especialista": acao["especialista"], "nome": corrigida["name"]}
            yield ServerSentEvent(data={**dados, "args": corrigida["args"]}, event="passo")
    trilha = Trilha(deps.auditoria, contexto, atendimento_id)
    await trilha.decisoes(decisoes)
    async for evento in executar(deps.grafo, Command(resume=retomada(decisoes)), contexto, atendimento_id):
        await trilha.observar(evento.event, evento.data)
        yield evento


@rotas.post("/atendimentos/{atendimento_id}/revisao", response_class=EventSourceResponse)
async def revisar(
    atendimento_id: str,
    corpo: e.DecisaoDeRevisao,
    contexto: Annotated[Contexto, Depends(_esperando("revisao"))],
    deps: Deps,
) -> AsyncIterable[ServerSentEvent]:
    # o estado de antes da decisão: a pergunta, a sugestão e o que os especialistas consultaram
    registro = registro_da_revisao((await deps.grafo.aget_state(config_do(atendimento_id))).values, corpo.model_dump())
    trilha = Trilha(deps.auditoria, contexto, atendimento_id)
    falhou = False
    async for evento in executar(deps.grafo, Command(resume=corpo.model_dump()), contexto, atendimento_id):
        falhou = falhou or evento.event == "erro"
        await trilha.observar(evento.event, evento.data)
        yield evento
    if not falhou:
        await trilha.revisao(registro, julgar=not FIXAS & set(registro["destinos"]))


def criar_app(
    dependencias: Callable[[], AbstractAsyncContextManager[Dependencias]] = abrir_dependencias,
) -> FastAPI:
    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI) -> AsyncIterator[None]:
        async with dependencias() as deps:
            app.state.deps = deps
            yield

    app = FastAPI(title="Copiloto de atendimento", lifespan=ciclo_de_vida)
    app.include_router(publicas)
    app.include_router(rotas)
    return app


app = criar_app()
ligar_rastreio("copiloto-api", app)
