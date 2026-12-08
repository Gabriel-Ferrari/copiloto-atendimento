# Copiloto de atendimento bancário

Agentes de IA que ajudam um **atendente humano** de banco: leem a mensagem do cliente, consultam os dados e as
normas, propõem ações e escrevem a resposta. **Nada chega ao cliente nem muda na conta sem o atendente aprovar.**

Banco, clientes e normas são **fictícios** (`src/copiloto/dados/`). Na tela inicial dá para criar outros clientes;
eles ficam na memória da API até ela reiniciar.

![Tela do atendimento: conversa à esquerda, passos do copiloto e memória do cliente à direita](docs/tela-atendimento.jpg)

## O que ele faz

- **Triagem mista:** regras fixas resolvem o óbvio sem gastar chamada (golpe, cartão roubado, Pix). O modelo,
  com saída estruturada, classifica o resto e aponta todos os assuntos da mensagem.
- **Um assunto de cada vez:** com mais de um assunto ("limite do Pix e meus cartões"), os especialistas respondem
  em fila. Cada um escreve só a sua parte, que entra depois da anterior, e os alertas consideram tudo o que foi
  consultado.
- **Especialistas:** um agente por assunto (cartões, Pix, conta), cada um com as próprias ferramentas. Para criar um
  novo, basta um item em `especialistas_do_banco`: a triagem e o grafo se ajustam sozinhos.
- **Humano no controle, em dois pontos:**
  - ações sensíveis (bloquear cartão, contestar compra, pedir devolução de Pix) pausam para aprovação;
  - toda resposta passa pela revisão do atendente: aprovar, editar ou descartar. O descarte vira dado de avaliação.
- **Memória curta:** a conversa de cada atendimento, no checkpointer.
- **Memória longa:**
  - fatos do cliente, com busca por significado, injetados no prompt. Antes de guardar um fato, o modelo compara com
    os guardados mais próximos e ignora a repetição ou substitui o que mudou ("prefere WhatsApp" no lugar de "prefere e-mail");
  - o atendente apaga um fato pelo painel, a pedido do cliente (LGPD). O texto ainda pode estar no histórico da
    conversa em que foi dito;
  - base de conhecimento (normas e FAQ) com busca por significado e fonte citada;
  - registro de ações, que impede repetir uma ação em outro atendimento.
- **Guardrails:**
  - CPF e número de cartão são mascarados antes de chegar ao modelo ou ao histórico;
  - as ferramentas leem o cliente da sessão, nunca do modelo;
  - uma fonte citada que não veio da base aparece como alerta para o atendente;
  - um prazo ou valor que não veio de nenhuma consulta também ("7 dias úteis" quando a norma diz "até 7 dias").
- **Login opcional com o Google, sem senha própria:** a tela abre no modo demo, e o "Entrar" do topo leva ao botão do
  Google. Com ele, o front manda o token de identidade, e a API confere assinatura, validade e se ele foi emitido para
  este app. O atendente vem do token, nunca do corpo da requisição, e cada um só vê os atendimentos que abriu (o de
  outro responde 404). Sem `GOOGLE_CLIENT_ID`, o "Entrar" não aparece.
- **Resiliência e custo:** fila de modelos: quando um falha (cota do dia esgotada, alta demanda), o próximo
  responde. Primeiro os do nível gratuito do Gemini e, por último, o Claude Haiku 5.5 (pago). Há também retentativa
  nos nós e no modelo para 429/500, limite de chamadas por execução e degradação elegante (sem memória, o
  atendimento segue).
- **Custo e tracing:** cada atendimento soma os tokens do modelo e o custo estimado pela tabela de preços
  (`consumo.py`), que aparecem no painel e em `GET /api/atendimentos/{id}`. Com `LANGSMITH_*` no `.env`, cada
  execução vira um trace no LangSmith, agrupado por atendimento e filtrável por cliente e atendente.
- **Passo a passo ao vivo:** a API responde em SSE, e o front mostra triagem, ferramentas e resultados conforme
  acontecem. O rascunho aparece enquanto o modelo escreve (`stream_mode="messages"`); a versão que vale, já com os
  alertas, chega na revisão.

## Arquitetura

```mermaid
flowchart LR
    A([Mensagem do cliente]) --> M[Mascarar CPF/cartão]
    M --> T{Triagem<br/>regras + modelo<br/>um ou mais assuntos}
    T --> C[Cartões]
    T --> P[Pix]
    T --> K[Conta]
    T --> S[Segurança<br/>resposta fixa]
    T --> F[Fora do escopo<br/>resposta fixa]
    T --> B[Boas-vindas<br/>resposta fixa]
    C & P & K -. ação sensível .-> H[[Atendente aprova a ação]]
    C & P & K --> N{Falta algum<br/>assunto?}
    N -. sim, o próximo .-> C & P & K
    N -- não --> R
    S & F & B --> R[[Atendente revisa a resposta]]
    R --> E([Resposta ao cliente])
```

Os nós do grafo, o laço dentro de cada especialista e uma conversa inteira estão em [docs/grafo.md](docs/grafo.md).

| Camada | Pasta | Papel |
|---|---|---|
| Domínio | `dominio.py` | Modelos, `Contexto` da sessão e o contrato `Banco` (Protocol) |
| Dados | `dados/` | `BancoEmMemoria` (JSON fictício) e a base de conhecimento em Markdown |
| Memória | `memoria/` | Checkpointer/store (memória ou Postgres), fatos do cliente, registro de ações, conhecimento |
| Ferramentas | `ferramentas/` | Uma fábrica por domínio; dependem só de `Banco` e `RegistroDeAcoes` |
| Agentes | `agentes/` | Prompts, especialistas (`create_agent` + middlewares) e a triagem |
| Grafo | `grafo/` | Estado, nós e montagem do `StateGraph` |
| API | `api/` | FastAPI: rotas, esquemas validados e tradução do grafo em eventos SSE |
| Composição | `dependencias.py` | Único lugar que escolhe as implementações concretas |
| Front | `web/` | Angular 22 (signals, zoneless, OnPush), SSE por `fetch` |

**Stack:** Python 3.12, LangGraph 1.2, LangChain 1.5, Gemini (`gemini-3.5-flash-lite` e `gemini-embedding-001`),
Claude Haiku 5.5 como reserva e juiz, FastAPI, Postgres com pgvector, Angular 22 e uv.

## Como rodar

Pré-requisitos: [uv](https://docs.astral.sh/uv/), Node 22+, Docker (opcional) e uma
[chave do Gemini](https://aistudio.google.com/apikey).

```bash
cp .env.example .env              # preencha GOOGLE_API_KEY
docker compose up -d --wait       # opcional: Postgres; sem ele, tudo em memória
uv sync
uv run copiloto                   # API em http://127.0.0.1:8000 (docs em /docs)
```

Em outro terminal:

```bash
cd web && npm install && npm start   # http://localhost:4200
```

Para usar o Postgres, descomente `DATABASE_URL` no `.env`. Sem ela, a memória some ao reiniciar.

Com `ANTHROPIC_API_KEY` no `.env`, o Claude Haiku 5.5 entra no fim da fila de modelos e vira o juiz do
`avaliar_respostas.py`. A ordem da fila fica em `MODELOS_RESERVA` (veja o `.env.example`).

Para ligar o login opcional com o Google:
1. No [Google Cloud Console](https://console.cloud.google.com/auth/clients), crie um ID do cliente OAuth do tipo
   "Aplicativo da Web", com `http://localhost:4200` e `http://localhost` nas origens JavaScript autorizadas.
   Com o app em modo de teste, inclua as contas que vão entrar como usuários de teste.
2. Ponha o ID em `GOOGLE_CLIENT_ID` no `.env` e reinicie a API.

## Testes e avaliação

```bash
uv run pytest                          # fluxo do grafo, API e guardrails, com modelo falso (sem chave, sem custo)
uv run ruff check . && uv run ruff format --check .
uv run python evals/avaliar_triagem.py # triagem contra 39 casos de referência, com o modelo de verdade
uv run python evals/avaliar_respostas.py # outro modelo julga a fundamentação das respostas revisadas
```

O `avaliar_respostas.py` usa como base as revisões guardadas no Postgres. Cada uma tem a pergunta, a sugestão, o que
os especialistas consultaram e o que o atendente fez com a sugestão. O juiz (por padrão o Claude Haiku 5.5, de outro
provedor que o copiloto) diz se cada afirmação da sugestão se apoia nas consultas, e o relatório cruza o veredito com
aprovar, editar e descartar. A concordância é um sinal aproximado: uma edição pode ser só de tom.

O CI (`.github/workflows/ci.yml`) roda lint, testes e o build do front a cada push.

## Decisões

- **O cliente vem do contexto, não do modelo.** O `Contexto` (cliente e atendente) entra pelo `context_schema` do
  LangGraph, e as ferramentas leem `runtime.context`. Um texto malicioso não faz o agente consultar outra pessoa.
- **Filtro exato para decidir, significado para lembrar.** O registro de ações usa `filter`; a busca semântica sempre
  devolve algo parecido e serviria mal para "já fiz isso?".
- **Antes do `interrupt()`, só leitura.** Ao retomar, o nó roda de novo desde o início; efeitos vêm depois da decisão.
- **Agente dentro do nó.** A conversa com o cliente guarda só mensagens dele e respostas enviadas; o raciocínio e as
  ferramentas ficam no subgrafo do especialista e aparecem no front pelo stream.
- **Identidade de fora, sem senha guardada aqui.** O Google autentica; a API só confere o token (chaves públicas
  do Google, emissor, audiência, validade). Trocar por Cognito, com o Google federado, muda só quem confere o token.
- **Fila de modelos com o pago por último.** O `ModelFallbackMiddleware` nos agentes e o `with_fallbacks` na
  triagem e na memória passam a vez ao próximo modelo. Os modelos do Gemini rodam sem retentativa própria, para o
  que está sem cota ceder a vez na hora; a retentativa fica por fora da fila inteira.
- **Embeddings de 768 dimensões.** O índice HNSW do pgvector aceita até 2000.

## Próximos passos

Fácil:
- [x] Alerta para prazo ou valor sem fonte: a resposta pode prometer "7 dias úteis" sem citar a base. Estender
      `guardrails.citacoes_sem_base`.
- [x] Decidir cada ação separadamente no painel (aprovar uma, recusar outra).
- [ ] Testes do front (Vitest) para `sse.ts` e `AtendimentoService`.
- [ ] Mais casos no eval da triagem, incluindo mensagens ambíguas e conversas de vários turnos.

Médio:
- [x] Streaming de tokens da sugestão (`stream_mode="messages"`), para o texto aparecer enquanto o modelo escreve.
- [x] Decisão `edit` na aprovação: o atendente corrige os argumentos antes de a ação rodar.
- [x] Avaliar a fundamentação das respostas com LLM-as-judge, usando os descartes e as edições como base.
- [x] Tracing e custo por atendimento (LangSmith ou OpenTelemetry).
- [x] Autenticação: `atendente_id` vindo do token, não do corpo da requisição.
- [ ] Clientes por atendente: cada um vê os 3 padrão e os que criou, e só o dono edita ou exclui.
- [x] Memória: consolidar fatos repetidos ou contraditórios e permitir que o atendente apague um fato (LGPD).

Avançado:
- [ ] Especialista remoto por fila (SQS com LocalStack) e resposta por Redis pub/sub com correlation id.
- [ ] Deploy na AWS: modelo no Bedrock, API no ECS Fargate, RDS Postgres com pgvector, infraestrutura em CDK.
- [ ] Ferramentas do banco como servidor MCP (`langchain-mcp-adapters`).
- [ ] Depurar o grafo no LangGraph Studio (`langgraph.json` + `langgraph dev`).

## Referências

[Agentes](https://docs.langchain.com/oss/python/langchain/agents) ·
[Middlewares prontos](https://docs.langchain.com/oss/python/langchain/middleware/built-in) ·
[Humano no controle](https://docs.langchain.com/oss/python/langchain/human-in-the-loop) ·
[Runtime e contexto](https://docs.langchain.com/oss/python/langchain/runtime) ·
[Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) ·
[Persistência](https://docs.langchain.com/oss/python/langgraph/persistence) ·
[Stores](https://docs.langchain.com/oss/python/langgraph/stores) ·
[Subgrafos](https://docs.langchain.com/oss/python/langgraph/use-subgraphs) ·
[SSE no FastAPI](https://fastapi.tiangolo.com/tutorial/server-sent-events/) ·
[linkedSignal](https://angular.dev/guide/signals/linked-signal)
