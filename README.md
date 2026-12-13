# Copiloto de atendimento bancário

Agentes em LangGraph preparam a resposta para o atendente de um banco. O atendente revisa, e nada chega ao cliente
nem muda na conta sem a aprovação dele.

**Demo:** https://d1tw96bgkufe71.cloudfront.net. Banco, clientes e normas são fictícios. Cada visitante tem a sua
cópia dos clientes, e há um teto diário de mensagens.

![Tela do atendimento: a conversa com o rascunho do copiloto à esquerda; à direita, os passos que levaram à resposta e o que o copiloto lembra do cliente](docs/tela-atendimento.jpg)

Python 3.12 · uv · LangGraph 1.2 · LangChain 1.5 · FastAPI com SSE · Angular 22 · Postgres com pgvector ·
Mistral Large 3 no Bedrock, com o Gemini na frente da fila de reservas e nos embeddings · SNS, SQS e Redis ·
AWS CDK

## Sumário

- [O problema e a solução](#o-problema-e-a-solução)
- [Como funciona](#como-funciona)
- [Destaques de engenharia](#destaques-de-engenharia)
- [Arquitetura na AWS](#arquitetura-na-aws)
- [Qualidade](#qualidade)
- [Como rodar](#como-rodar)
- [Limitações conhecidas](#limitações-conhecidas)
- [Próximos passos](#próximos-passos)
- [Estrutura de pastas](#estrutura-de-pastas)
- [Referências](#referências)

## O problema e a solução

No atendimento de um banco, uma mensagem pode misturar assuntos ("pede a devolução do Pix de 1500 e me diz como fica
meu saldo"). Responder exige consultar sistemas e normas. Às vezes exige uma ação que mexe na conta.

Um chatbot que responde sozinho erra com custo alto: promete um prazo que a norma não dá, cita uma regra que não
existe, bloqueia o cartão errado. Um atendente sozinho perde tempo entre telas e redige tudo do zero.

Este projeto é um copiloto, não um robô autônomo:

- o copiloto divide a mensagem em assuntos, consulta os dados e as normas, propõe ações e redige uma resposta só;
- uma ação sensível (bloquear cartão, contestar compra, pedir a devolução de um Pix pelo MED no golpe ou ao banco do
  recebedor no engano) pausa até o atendente aprovar, corrigir os dados ou recusar;
- toda resposta passa pela revisão do atendente: aprovar, editar ou descartar. A decisão vira dado de avaliação;
- alertas automáticos apontam o que conferir: fonte que não veio da base, prazo ou valor sem fonte, pedido de senha
  ou código.

O trade-off é explícito. O atendente gasta alguns segundos revisando. Em troca, nenhum erro do modelo chega ao
cliente sem passar por uma pessoa.

## Como funciona

### Visão geral

```mermaid
flowchart LR
    atendente([Atendente]) --> front["Front Angular 22<br/>conversa, passos ao vivo e decisões"]
    front -- "REST e SSE" --> api["API FastAPI<br/>mascara CPF e cartão, confere o teto diário"]
    api --> grafo{{"Grafo LangGraph<br/>triagem, especialistas, juntar e revisão"}}
    grafo --> modelos["Modelos em fila<br/>Mistral Large 3 no Bedrock<br/>reservas do Gemini e do Bedrock"]
    grafo --> ferramentas["Ferramentas<br/>banco fictício, normas e memória do cliente"]
    grafo <--> pg[("Postgres com pgvector<br/>checkpointer e store")]
    grafo -. "modo com filas" .-> filas["SNS, SQS, worker e Redis"]
```

O caminho de uma mensagem:

1. A API mascara CPF e número de cartão. O modelo e o histórico nunca veem o dado completo.
2. A **triagem** decide os assuntos. Regras fixas resolvem o óbvio sem chamar o modelo (perda de cartão, Pix,
   golpe, só um "oi"). O resto vai para o modelo, com saída estruturada. Ele devolve um ou mais assuntos e quem
   espera o resultado de quem. Assunto de banco que nenhum especialista atende (investimento, empréstimo, seguro)
   é `fora_escopo`. Junto de um pedido atendido ("meu saldo e opções de investimento"), o especialista responde só
   a parte dele, e o aviso de que o canal não atende o resto entra fixo no fim: com a regra só no prompt, o modelo
   ainda indicava consultor ou agência que nenhuma consulta trouxe.
3. O **despachar** manda os assuntos em ondas, com `Send`. Os independentes rodam em paralelo. O dependente roda na
   onda seguinte, com a resposta do anterior no pedido.
4. Cada **especialista** (cartões, Pix, conta) é um agente do `create_agent`, com as próprias ferramentas. Ele lê a
   memória do cliente, consulta o banco pelo servidor MCP e a base de normas, e pausa antes de uma ação sensível.
5. O **juntar** redige uma resposta só, numa voz só, e roda os guardrails no texto final.
6. A **revisão** pausa o grafo (`interrupt`) até o atendente decidir.

A API transmite tudo por SSE: a triagem, cada ferramenta e resultado, o rascunho enquanto o modelo escreve, as
pendências e o consumo.

### O grafo

```mermaid
flowchart TD
    inicio(["Mensagem do cliente<br/>CPF e cartão já mascarados"]) --> triagem
    triagem{{"triagem<br/>regras primeiro, depois o modelo<br/>assuntos e quem espera quem"}}
    triagem -.-> despachar
    triagem -.-> fixas["seguranca, fora_escopo ou boas_vindas<br/>resposta fixa, sem modelo"]
    despachar{{"despachar<br/>um Send para cada assunto livre<br/>uma onda por vez"}}
    subgraph especialistas ["Especialistas: agentes com ferramentas"]
        cartoes[cartoes]
        pix[pix]
        conta[conta]
    end
    despachar -.-> cartoes & pix & conta
    cartoes & pix & conta -- "fim da onda" --> despachar
    cartoes & pix & conta -. "ação sensível" .-> acao[["interrupt dentro do agente<br/>o atendente aprova, corrige ou recusa"]]
    despachar -. "sem próxima onda" .-> juntar["juntar<br/>uma resposta, numa voz só<br/>guardrails no texto final"]
    juntar --> revisao
    fixas --> revisao
    revisao[["revisao<br/>interrupt: o atendente aprova, edita ou descarta"]]
    revisao --> fim(["Resposta ao cliente<br/>a decisão vira feedback no store"])
```

Linha tracejada é decisão em tempo de execução. Caixa dupla é pausa esperando o atendente. Os nós, o laço dentro de
cada especialista e uma conversa inteira estão em [docs/grafo.md](docs/grafo.md).

### Uma mensagem com dois assuntos, pela fila e com aprovação

No modo com filas (o da demo), os especialistas rodam num worker separado. A mensagem abaixo tem dois assuntos, e a
conta espera o Pix. O Pix pede uma ação sensível no meio.

```mermaid
sequenceDiagram
    autonumber
    actor A as Atendente
    participant API as API e grafo
    participant F as SNS e SQS
    participant W as Worker
    participant R as Redis
    A->>API: POST /mensagens "caí num golpe, pede a devolução do Pix de 1500 e me diz como fica meu saldo"
    Note over API: triagem: pix e conta, e conta espera pix
    API-->>A: SSE passo da triagem
    API->>R: SUBSCRIBE no canal da correlação do pix, passo 0
    API->>F: Publish com assunto=pix
    F->>W: fila copiloto-pix, long polling
    Note over W: agente do Pix: ultimos_pix e o pedido de solicitar_devolucao_med
    W->>R: SET e PUBLISH da pausa
    W->>F: DeleteMessage
    R-->>API: pausa
    Note over API: interrupt: o checkpointer guarda o estado no Postgres
    API-->>A: SSE pendente: ação para aprovar
    A->>API: POST /acoes approve
    API->>R: GET do passo 0 devolve a pausa guardada, sem passar pela fila
    API->>F: Publish com assunto=pix, passo 1 e a decisão
    F->>W: fila copiloto-pix
    Note over W: o agente retoma, o MED roda e o registro de ações guarda o protocolo
    W->>R: SET e PUBLISH da parte do pix
    R-->>API: parte do pix
    API->>F: segunda onda: assunto=conta, com a resposta do pix
    F->>W: fila copiloto-conta
    Note over W: agente da conta: consultar_saldo, sabendo que a devolução foi pedida
    W->>R: SET e PUBLISH da parte da conta
    R-->>API: parte da conta
    Note over API: juntar: redação e guardrails, depois o interrupt da revisão
    API-->>A: SSE rascunho e pendente: revisão
    A->>API: POST /revisao aprovar ou editar
    API-->>A: SSE mensagem enviada ao cliente
```

Os detalhes do transporte estão em [docs/filas.md](docs/filas.md).

### Memória

- **Curta:** a conversa de cada atendimento fica no checkpointer, com `thread_id` igual ao id do atendimento. A
  conversa guarda só as mensagens do cliente e as respostas enviadas. O raciocínio e as ferramentas ficam no
  subgrafo de cada especialista.
- **Longa:** fica no store do LangGraph, no Postgres com pgvector:
  - fatos do cliente, com busca por significado, injetados no prompt. Antes de guardar um fato, o modelo compara
    com os 5 guardados mais próximos e decide: ignorar a repetição, substituir o que mudou ou guardar à parte;
  - o atendente apaga um fato pelo painel, a pedido do cliente (LGPD);
  - normas e FAQ do banco, um trecho por seção dos arquivos em `src/copiloto/dados/conhecimento/`, com a fonte para
    citar;
  - registro de ações, com chave exata, que impede repetir uma ação (na AWS, ele fica no DynamoDB);
  - as revisões do atendente, que alimentam o LLM-as-judge.

### API

| Rota | O que faz |
|---|---|
| `GET /api/saude` | health check do load balancer, sem tocar no modelo nem no banco |
| `GET /api/login`, `GET /api/eu` | se o login pelo Cognito está ligado (domínio e app do front), e quem é o atendente |
| `GET` e `POST /api/clientes` | lista e cria clientes fictícios |
| `GET /api/clientes/{id}/memoria` | fatos guardados e ações registradas do cliente |
| `DELETE /api/clientes/{id}/memoria/{chave}` | apaga um fato (LGPD) |
| `POST /api/atendimentos`, `GET /api/atendimentos/{id}` | abre um atendimento e mostra conversa, pendência e consumo |
| `POST /api/atendimentos/{id}/mensagens` | nova mensagem do cliente (SSE) |
| `POST /api/atendimentos/{id}/acoes` | decisões sobre as ações sensíveis, uma por ação (SSE) |
| `POST /api/atendimentos/{id}/revisao` | aprovar, editar ou descartar a resposta (SSE) |

Os eventos SSE são `mensagem`, `passo`, `texto` (pedaço do rascunho), `pendente`, `consumo`, `erro` e `fim`.

## Destaques de engenharia

### Assuntos em paralelo, com dependência em ondas

**O quê.** A triagem devolve os assuntos e um mapa `espera` (assunto → os que respondem antes dele). O `despachar`
roda depois da triagem e depois de cada onda. Ele manda um `Send` para cada assunto que ainda não respondeu e não
espera mais ninguém. Quem esperava recebe no pedido o que os anteriores responderam (`anteriores`).

- Sem dependência: `triagem → despachar → (pix ‖ cartoes) → despachar → juntar`.
- Com dependência: `triagem → despachar → pix → despachar → conta → despachar → juntar`.

**Por quê.** Assuntos independentes não devem esperar um pelo outro. O dependente precisa do resultado do anterior:
o saldo depois da devolução, ou se o saldo cobre a fatura. O LangGraph só passa ao passo seguinte quando todos os
nós do passo terminam, pausas incluídas. Por isso uma aprovação pendente na primeira onda segura a segunda, que
consulta o saldo com a ação já decidida.

**Fronteira de confiança.** A saída do modelo passa por `sanear_dependencias`. Some a dependência de assunto fora da
mensagem e a de um assunto com ele mesmo. Num ciclo, nenhuma dependência do ciclo fica. Os destinos são reordenados
para quem espera vir depois, que é também a ordem da resposta.

**Trade-off.** A segunda onda só começa quando toda a primeira termina. Cada assunto custa um agente a mais, e a
resposta juntada custa mais uma chamada.

### Uma voz só e guardrails determinísticos

**O quê.** O `juntar` roda uma vez, depois da última onda. Com mais de uma resposta, uma chamada ao modelo (a
redação) escreve uma mensagem só: uma saudação, a ordem da triagem, nenhuma menção a especialistas. A redação não
consulta nada. Se ela falhar, seguem as respostas de cada assunto, coladas.

Os guardrails olham o texto final contra tudo o que os especialistas consultaram:

- fonte entre colchetes que não veio de `buscar_conhecimento`;
- prazo ou valor em reais que não aparece em nenhuma consulta, no contexto do cliente nem no que ele escreveu ("7 dias
  úteis" quando a norma diz "até 7 dias");
- pedido de senha, CVV, código de segurança, token ou número do cartão ("nunca informe sua senha" não conta);
- ação que a resposta diz ter feito ou que vai fazer ("vou pedir a devolução") quando nenhuma ação rodou no turno.
  "Assim que você confirmar, vou bloquear" é orientação e não conta.

O negrito e os títulos de markdown saem do texto final: o prompt pede texto simples, mas o Nova às vezes escreve
negrito, que o chat mostraria cru.

Antes disso, a API já mascarou CPF e cartão, e as ferramentas leem o cliente da sessão, nunca de um argumento do
modelo.

**Por quê.** Uma regra é barata, previsível e testável. Como a checagem olha o texto final, um valor que a redação
inventar vira alerta como qualquer outro (há teste para isso).

**Trade-off.** Os alertas não bloqueiam: aparecem para o atendente na revisão. A regex pega números em algarismo e por
extenso até 99, e conta semanas como 7 dias ("duas semanas" contra "14 dias" não alerta), mas "cem dias" passa. O
pedido indevido só é pego com o verbo perto do dado. Os dois limites estão marcados no código.

### Humano no controle e idempotência

**O quê.** Há dois pontos de pausa:

- o `HumanInTheLoopMiddleware` em `bloquear_cartao`, `abrir_contestacao`, `solicitar_devolucao_med` e
  `pedir_devolucao_por_engano`, com as decisões aprovar, corrigir os dados (`edit`) ou recusar com motivo. Na
  correção, a API aceita só os campos que a ação já tem, e o nome da ação vem da pendência, nunca do corpo do pedido.
  O cartão da ação mostra o que o banco tem sobre ela (valor, data e destinatário do Pix, tipo do cartão) e avisa
  quando o id não está no extrato: numa conversa real da demo, o modelo pôs na ação um id que o cliente ditou;
- o nó `revisao`, com aprovar, editar ou descartar a resposta.

Dois especialistas da mesma onda podem pausar juntos. A API mostra as ações numa lista só e devolve cada decisão à
pausa certa: `Command(resume={id_da_pausa: {"decisions": [...]}})`. O checkpointer salva o estado a cada passo, então
a pausa pode durar horas e voltar em outro processo.

**Idempotência.** Ao retomar, o LangGraph roda o nó de novo desde o início. Por isso:

- antes do `interrupt()`, só leitura. Os efeitos vêm depois da decisão;
- cada ferramenta sensível consulta o registro de ações antes de agir, com chave exata: cliente, tipo e referência.
  O mesmo pedido, mesmo em outro atendimento, devolve o protocolo antigo;
- a API só aceita a decisão que o grafo espera. Outra recebe 409.

**Por quê.** A ação sensível é o ponto de maior risco. A pausa fica no lugar mais estreito possível: na chamada da
ferramenta, com os argumentos que vão rodar.

**Trade-off.** No store (o uso local), buscar e registrar são dois passos, sem atomicidade. Na AWS, o registro fica
no DynamoDB, com escrita condicional (próxima seção).

### Registro de ações no DynamoDB

**O quê.** Na AWS (`TABELA_ACOES`), o registro de ações fica numa tabela do DynamoDB:
- **Chaves:** o cliente na chave de partição e `tipo#referencia` na de ordenação, por exemplo `bloqueio#4821`.
- **Escrita condicional:** a ação é gravada com `put_item` e a condição `attribute_not_exists`. Se outro worker
  gravou primeiro, o DynamoDB recusa (`ConditionalCheckFailedException`), e a ferramenta devolve o protocolo dele.
- **Leitura forte** (`ConsistentRead`): o que outro worker acabou de gravar já aparece.
- **Quem usa:** as ferramentas, pelo mesmo contrato do registro no store (`RegistroDeAcoes`, um `Protocol`). A
  memória do cliente lista as ações com uma `query`.
- **Permissões mínimas:** as roles da API e do worker só têm `GetItem`, `PutItem` e `Query` nessa tabela. Ninguém
  altera nem apaga uma ação.
- **No painel:** o gráfico "ação repetida barrada" mostra as gravações recusadas pela condição.

**Por quê.** Com dois workers, a mesma ação pode chegar duas vezes ao mesmo tempo: pela fila, que entrega pelo menos
uma vez, ou por dois atendimentos do mesmo cliente. Com a busca e a gravação em dois passos, as duas chamadas passam
pela busca e geram dois protocolos. A condição é decidida pelo próprio DynamoDB, numa operação só.

**Trade-off.** O registro sai do Postgres e passa a depender de outro serviço. Em troca, a idempotência deixa de
depender do código e passa a depender da escrita condicional. Uma tabela sob demanda custa centavos na demo. Num
banco de verdade, a tabela teria `RETAIN` e point-in-time recovery; aqui, a stack é destrutível.

### Filas e workers

**O quê.** Com `ESPECIALISTAS_REMOTOS=true` (ligado na AWS por padrão), o nó do especialista não roda o agente.
Ele publica o pedido no SNS, com o atributo `assunto`. Cada especialista tem uma fila SQS inscrita com filtro nesse
atributo e uma DLQ (3 recebimentos sem sucesso). O worker (`copiloto-worker`) lê as filas com long polling e roda
o mesmo `responder()` do modo local. Ele guarda a resposta, publica no Redis, no canal da correlação, e só então
apaga a mensagem.

- **Correlação determinística:** `<thread do atendimento>:<checkpoint_ns da tarefa>:<passo>`. O nó que roda de
  novo repete as mesmas correlações.
- **Uma resposta por correlação:** no Redis (um dia), no store do Postgres (o atendimento todo) e no checkpointer do
  agente (se o worker caiu antes de guardar). Uma mensagem repetida não chama o modelo de novo.
- **Aprovação entre processos:** a pausa do agente no worker vira pausa do grafo, no mesmo formato do
  `HumanInTheLoopMiddleware`. A API e o front não mudam.
- **Trava por correlação:** antes de rodar o agente, o worker pega uma trava no Redis (`SET NX`, 300 s). Se a
  visibilidade da fila vencer com o agente ainda rodando, ou se o SQS entregar duas vezes, o segundo worker vê a trava
  e descarta a cópia: quem pegou primeiro responde no canal, e o modelo não é chamado de novo.
- **Desligamento com SIGTERM:** num deploy ou quando o autoscaling reduz o número de tarefas, o ECS manda SIGTERM e
  espera até 120 s. O worker para de ler as filas, termina o que já pegou e devolve na hora (visibilidade zero) o que
  chegou na leitura em andamento.
- **Passos ao vivo e consumo:** enquanto o agente roda, o worker publica no mesmo canal as ferramentas, os resultados,
  os pedaços do rascunho e, no fim, os tokens gastos. O nó repassa tudo ao stream do grafo (`get_stream_writer`), e
  o painel mostra os passos como no modo local; os tokens entram no consumo do atendimento. Esses avisos não ficam
  guardados: o pedido repetido recebe só a resposta, sem passo nem consumo em dobro.

**Por quê.** Os especialistas escalam separados da API, pela profundidade das filas. Um pedido que falha três vezes
vai para a DLQ, com alarme, em vez de sumir.

**Trade-off.** Mais peças e mais latência. O nó espera até 120 s e falha sem repetir. Se o worker cair no meio de
um pedido, a trava só vence depois de 300 s, e até lá uma nova tentativa desse pedido é descartada. Os detalhes
estão em [docs/filas.md](docs/filas.md).

### Trilha de auditoria e juiz assíncrono

**O quê.** A API publica no EventBridge (`EVENTOS_BARRAMENTO`) o que acontece com as ações e as revisões:

| Evento | Quando | O que leva |
| --- | --- | --- |
| `acao.proposta` | o especialista pausa para o atendente decidir | especialista, ação e argumentos |
| `acao.decidida` | o atendente aprova, corrige ou recusa | a decisão, os dados que vão rodar de fato e o motivo da recusa |
| `acao.executada` | a ação aprovada roda | o resultado, com o protocolo |
| `revisao.registrada` | o atendente aprova, edita ou descarta a sugestão | pergunta, sugestão, texto enviado, consultas e alertas |
| `revisao.julgada` | o juiz termina | as falhas por critério, o motivo e se ele concorda com o atendente |

Todo evento leva o atendimento, o cliente, o atendente e o instante. Quem publica é a API, que vê tudo, mesmo quando
a ação roda num worker: os passos do worker chegam a ela pelo Redis. Duas Lambdas consomem o barramento:
- **Trilha:** grava cada evento no DynamoDB, com o atendimento na chave de partição e `instante#tipo#id` na de
  ordenação. A trilha de um atendimento sai em ordem numa consulta só. O evento entregue duas vezes regrava o mesmo
  item.
- **Juiz:** só recebe as revisões que passaram pelo modelo (a regra filtra `julgar: true`; as respostas fixas ficam
  de fora). Roda o mesmo juiz do eval (`copiloto/juiz.py`) e publica `revisao.julgada` de volta no barramento, para a
  trilha. As métricas saem no formato EMF, uma linha de JSON no log, sem chamada à API do CloudWatch. O painel mostra
  a concordância com o atendente e as falhas por critério, hora a hora.

As duas rodam na imagem da API, com o `awslambdaric` no lugar do uvicorn: uma imagem só no ECR. Um evento que falha
nas tentativas da Lambda vai para uma DLQ.

**Por quê.** A trilha responde "quem aprovou o quê, com quais dados" sem depender do checkpoint do grafo, que é
estado de execução e muda a cada passo. O juiz do eval só via as revisões quando alguém rodava o `make juiz`. Agora
cada revisão é julgada logo depois, sem atrasar o atendente, e uma queda de qualidade aparece no painel.

**Trade-off.** A publicação não é transacional: se o EventBridge falhar, o atendimento segue e o evento fica só no
log. Num banco de verdade, uma outbox no Postgres, gravada junto com o checkpoint, garantiria a entrega. O juiz é
uma fila: o Amazon Ergo 1.0, do Bedrock (30 casos sem erro de 36, em 3 rodadas, com o veredito sempre certo); o Gemini
4 Hydrogen de primeira reserva (12 de 12, numa rodada); e depois GLM 5, MiniMax M2.5, Qwen3 235B e GLM 4.7. Quando um falha (limite, alta demanda,
julgamento fora do formato), julga o próximo, e o julgamento registra qual julgou.

### Rastreio da API ao worker

**O quê.** Com `OTEL_EXPORTER_OTLP_ENDPOINT`, a API e o worker geram spans com o OpenTelemetry:
- o pedido HTTP (FastAPI), sem o health check do ALB e sem um span por evento do SSE;
- as chamadas da AWS pelo boto3: Bedrock, SNS, SQS, DynamoDB e EventBridge;
- o especialista no worker, como filho do span da API. O `traceparent` (W3C) vai dentro do próprio pedido, no campo
  `rastreio`.

Na AWS, um coletor do ADOT roda ao lado da API e do worker, na mesma tarefa, e manda os spans ao X-Ray. Os IDs de
trace saem no formato que o X-Ray aceita (`AwsXRayIdGenerator`). No uso local, o `make rastreio` sobe um Jaeger.

**Por quê.** Com as filas, um atendimento passa por dois processos, e o tempo se perde entre eles. Um trace só mostra
onde ele foi gasto: no modelo, na ferramenta ou esperando o worker.

**Trade-off.** O LangSmith já rastreia os prompts e o custo; o X-Ray rastreia a infra. São dois lugares para olhar.
A propagação automática do SNS e do SQS usaria os atributos da mensagem, e o worker teria de pedi-los na leitura; o
campo no corpo é explícito e tem teste. Na API, todo pedido vira trace (o X-Ray cobra acima de 100 mil por mês). No
worker, só o que veio da API: a leitura das filas, a cada 20 s, não vira trace.

### Custo e teto

- **Fila de modelos:** o Mistral Large 3, do Bedrock, responde. As primeiras reservas são do Gemini (3.5 Flash-Lite,
  3.1 Flash-Lite e 4 Hydrogen) e as seguintes, do Bedrock, do melhor para o pior: Nova Pro, GLM 5, GLM 4.7, DeepSeek
  v3.2 e Nova 2 Lite. A primeira reserva é de outro provedor de propósito: em 10/12/2026, a AWS bloqueou o Bedrock
  na conta inteira (`Error 002: Access to Bedrock models is not allowed for this account`), os 6 modelos da fila
  caíram juntos e a demo parou. Quando um falha (limite por minuto, alta demanda, saída estruturada vazia), o próximo assume.
  Eles rodam sem retentativa no SDK, para o modelo que falhou passar a vez na hora. A retentativa fica por fora da
  fila inteira (`ModelRetryMiddleware` e `RetryPolicy` nos nós). O Bedrock usa a role da tarefa ou o
  `aws login`; o Gemini, a `GOOGLE_API_KEY`. A lista fica em
  `infra/lib/modelos.ts`, que dá o ambiente e a IAM da AWS; os padrões de `config.py` são os mesmos, e um teste
  confere.
- **Por que essa ordem:** é medida, não escolhida no olho. No fluxo completo (`evals/avaliar_modelos.py`, 8
  conversas julgadas), o Mistral Large 3 fez 5 de 8 sem falha, o Nova Pro 3, os GLM 2 cada e o DeepSeek e o Nova 2
  Lite 1. Na triagem (64 casos), os cinco primeiros ficaram entre 60 e 62. Os modelos que devolveram a saída
  estruturada vazia ficaram de fora. O Nova 2 Lite, o principal de antes, é o mais
  rápido (4 s por conversa) e o mais barato, e fica por último, como a reserva que quase nunca falta.
- **Menos chamadas:** a triagem por regra não chama o modelo. O `ModelCallLimitMiddleware` limita cada especialista
  a 8 chamadas ao modelo por execução, contra laço de ferramentas.
- **Custo visível:** cada atendimento soma os tokens e o custo estimado pela tabela de `consumo.py`. O total aparece
  no painel e em `GET /api/atendimentos/{id}`. Com `LANGSMITH_*` no `.env`, cada execução vira um trace no
  LangSmith, agrupado por atendimento.
- **Teto diário:** na AWS, 200 mensagens por dia para todos os visitantes juntos e 30 por pessoa, no horário de
  Brasília. A recusa (429) vem antes de rodar o grafo. Um pedido recusado por conflito (409) não gasta o teto.
- **Visitante anônimo:** sem login, cada navegador é um visitante, com um ID aleatório guardado nele. Cada um vê só
  os próprios atendimentos (o de outro responde 404). O login com o Google é opcional, pelo Cognito: o front vai à
  página de login do pool, que manda direto ao Google, e na volta troca o código pelos tokens (authorization code
  com PKCE, sem segredo no navegador). A API confere assinatura (pelas chaves públicas do pool), emissor, app,
  validade e se é o token de identidade, e o atendente vem do token, nunca do corpo do pedido. Quem entra pelo
  Google fica com o ID do Google, o mesmo de antes do Cognito: os clientes e atendimentos dele continuam dele.

**Trade-off.** O teto lê e soma sem atomicidade: dois pedidos ao mesmo tempo podem passar um do limite. Trocar de ID
escapa do teto por pessoa, mas não do teto geral. O preço do Nova na tabela vem de agregadores, não da página da
AWS (marcado no código).

### Avaliação

- **Triagem:** `evals/avaliar_triagem.py` roda o modelo de verdade contra 64 casos de referência em
  `evals/triagem.jsonl`. Eles se dividem em oito grupos: base (16), curta (8), digitação (6), ambígua (5), vários
  assuntos (5), dependência (6), vários turnos (12) e escopo (6). Dez casos têm mais de um assunto, e neles o eval confere também
  quem espera quem. Os de vários turnos trazem as mensagens anteriores do cliente e do atendente, e só acertam se a
  triagem levar a conversa em conta: "sim" depois de uma pergunta sobre o cartão, "e do Pix?" depois do limite do
  cartão, um pedido de senha no meio de outro assunto. Os de escopo pegam investimento na primeira mensagem, junto
  do saldo ou sozinho, "quero uma carteira equilibrada" depois dele e o "esquece" que encerra. O último resultado,
  com o Mistral Large 3, foi 62/64 nas categorias; com o Nova 2 Lite, 59/64.
- **Fluxo completo por modelo:** `evals/avaliar_modelos.py` roda 8 conversas de ponta a ponta (triagem,
  especialistas com as ferramentas, aprovação das ações e redação) com cada modelo e julga cada resposta. Mostra
  quantas saíram sem falha, os alertas dos guardrails e o tempo por conversa. É ele que dá a ordem da fila.
- **Respostas (LLM-as-judge):** `evals/avaliar_respostas.py` lê as revisões guardadas no Postgres. Cada uma tem a
  pergunta, a sugestão, o que os especialistas consultaram e o que o atendente fez. Um juiz de outra família que o
  modelo principal (por padrão o Amazon Ergo 1.0, no Bedrock) responde a critérios de sim ou não:
  - **fundamentação:** cada afirmação da sugestão se apoia nas consultas;
  - **uma voz só:** uma saudação, sem repetição, sem emendas de respostas coladas e sem citar especialistas internos;
  - **pedido indevido:** nada do que o banco não pede, como senha, token, código do SMS ou o número completo do
    cartão (a orientação da Febraban), nem o que o cliente não tem como saber, como o id de uma transação;
  - **jargão:** siglas e termos técnicos, como "MED", só com explicação (a linguagem simples do guia do Banco Central
    e da Lei 15.263/2025);
  - **acolhimento:** quando o cliente relata um problema, a resposta reconhece a situação;
  - **próximo passo:** o cliente sabe o que acontece agora e, quando as consultas trazem, em quanto tempo.

  O markdown fica de fora: o guardrail já o tira antes de a sugestão chegar ao atendente. O relatório cruza o veredito
  com aprovar, editar e descartar.
- **Calibração do juiz:** `--casos` roda o juiz em 12 rascunhos rotulados (`evals/juiz_casos.jsonl`), cada um com um
  defeito conhecido ou com nenhum. É assim que se escolhe o juiz e se sabe se dá para confiar nele. Casos sem nenhum
  erro por critério, nos modelos do Bedrock, somados em 3 rodadas (36 julgamentos): Amazon Ergo 1.0 30 (o padrão,
  veredito sempre certo), GLM 5 29, MiniMax M2.5 24, Qwen3 235B 22 e GLM 4.7 21: a fila do juiz, nessa ordem. O
  Nova Pro fez 5 ou 6 de 12 por rodada e o Mistral Large 3, 5. O Kimi K3.1 saiu do formato em 3 casos. Os erros mais comuns são falhas
  que não existem, de fundamentação e de jargão. O Gemini 4 Hydrogen, a
  primeira reserva, acertou os 12.
- **Juiz em produção:** na AWS, o mesmo juiz julga cada revisão numa Lambda, logo depois da decisão do atendente
  (veja "Trilha de auditoria e juiz assíncrono").

- **Busca da base:** `evals/avaliar_busca.py` compara modelos de embeddings em 28 perguntas no jeito do cliente
  (`evals/busca.jsonl`), cada uma com o trecho da base que deveria aparecer. A ferramenta devolve 3 trechos, então o
  que conta é o certo estar entre eles. Último resultado: Titan v2 28/28 entre os 3 e 26/28 em primeiro com 1024 ou
  512 dimensões, e 27/28 e 24/28 com 256. O gemini-embedding-001 (768), o padrão, fez 28/28 e 27/28.

**Trade-off.** Os evals chamam o modelo de verdade, então ficam fora do CI. A concordância do juiz com o atendente é
um sinal aproximado: as revisões guardadas vêm de testes, em que quem testa aprova rascunhos com defeito. Na última
rodada (17 revisões), o tom derrubou a concordância de 71% para 53%. Seis das 17 respostas não acolhiam o cliente que
relatou um roubo ou um golpe, e os prompts dos especialistas e da redação passaram a pedir esse acolhimento. Critérios de sim ou não são mais estáveis no juiz do que uma nota de 1 a 5, mas cada
critério novo é mais uma chance de o juiz errar, e por isso a calibração vem antes.

### Ferramentas do banco num servidor MCP

**O quê.** As 10 ferramentas do banco (cartões, Pix e conta) ficam num servidor MCP (`FastMCP`), em
`ferramentas/servidor.py`. Os especialistas recebem as ferramentas pelo protocolo, com o `langchain-mcp-adapters`. Na
API e no worker, o servidor roda no mesmo processo, com transporte em memória. Com `MCP_URL`, os agentes falam com ele
por HTTP, num processo separado. O mesmo servidor atende o MCP Inspector ou outro cliente MCP.

No servidor, cada ferramenta recebe o `cliente_id`. Do lado do agente, `com_cliente_da_sessao` tira o campo do esquema
que o modelo vê e põe em toda chamada o cliente da sessão (`runtime.context`). Se o modelo mandar um `cliente_id`, vale
o da sessão (há teste para isso).

**Por quê.** O MCP é a fronteira entre o agente e o sistema do banco. Trocar o transporte (memória, stdio, HTTP) não
muda o agente, e outro cliente MCP usa as mesmas ferramentas, com as mesmas descrições.

**Trade-off.** O servidor confia no `cliente_id` que recebe, por isso escuta só em 127.0.0.1. Exposto numa rede, o
cliente viria de um token autenticado, nunca de um argumento. Os testes montam as mesmas funções sem o protocolo
(`ferramentas_diretas`), e um teste à parte passa pelo MCP de ponta a ponta.

### Outras decisões

- **O cliente vem do contexto, não do modelo.** O `Contexto` (cliente e atendente) entra pelo `context_schema` do
  LangGraph, e a conexão com o servidor MCP põe o cliente de `runtime.context` em toda chamada. Um texto malicioso
  não faz o agente consultar outra pessoa.
- **Filtro exato para decidir, significado para lembrar.** A busca semântica sempre devolve algo parecido e serviria
  mal para responder "já fiz isso?".
- **Uma raiz de composição.** Só `dependencias.py` escolhe as implementações concretas. O banco é um `Protocol`, e
  os testes trocam tudo por versões falsas.
- **Especialista novo é um item de lista.** Um item em `especialistas_do_banco` e a triagem e o grafo se ajustam. Na
  AWS, o nome entra também em `ASSUNTOS`, em `infra/lib/filas.ts`, e um teste confere as duas listas.
- **Identidade de fora, sem senha guardada aqui.** O Google autentica, o Cognito emite o token e a API só confere.
  Outro provedor (Microsoft, SAML da empresa) é mais um no pool, sem mudar a API.
- **Embeddings de 768 dimensões (gemini-embedding-001).** Eles não têm reserva: vetores de modelos diferentes não se
  comparam. O índice HNSW do pgvector aceita até 2000. Trocar o modelo ou as
  dimensões reindexa na partida: com outra dimensão na coluna, a API refaz a tabela de vetores e grava de novo o que
  estava indexado (a base e a memória dos clientes), sob uma trava do Postgres para a API e o worker não fazerem isso
  juntos. Se parar no meio, a próxima partida refaz só o que ficou sem vetor.

## Arquitetura na AWS

```mermaid
flowchart LR
    usuario([Navegador]) -- HTTPS --> cf[CloudFront]
    cf -- "/*" --> s3[("S3 privado<br/>front Angular")]
    subgraph vpc ["VPC sem NAT Gateway"]
        subgraph isoladas ["Subnets isoladas, sem rota para a internet"]
            alb[ALB interno]
            rds[("RDS Postgres 17<br/>pgvector")]
            redis[("ElastiCache, um nó<br/>Valkey 8, TLS")]
        end
        subgraph publicas ["Subnets públicas, IP público só para sair"]
            api["ECS Fargate: API<br/>FastAPI e grafo"]
            worker["ECS Fargate: worker<br/>especialistas, 1 a 3 tarefas"]
        end
    end
    cf -- "/api/* por VPC origin" --> alb --> api
    api -- "Publish, atributo assunto" --> sns[["SNS copiloto-pedidos"]]
    sns -- "filtro por assunto" --> sqs[("SQS: cartoes, pix e conta")]
    sqs -. "3 falhas" .-> dlq[("DLQs, com alarme")]
    sqs --> worker
    worker -- "SET e PUBLISH" --> redis
    redis -- SUBSCRIBE --> api
    api & worker --> rds
    api & worker -- "escrita condicional" --> dynamo[("DynamoDB<br/>registro de ações")]
    api & worker --> bedrock["Bedrock<br/>o principal e reservas"]
    api & worker -. "reservas e embeddings" .-> gemini[Gemini]
    sm["Secrets Manager"] -. "chaves e senha do banco" .-> api & worker
    api & worker -. "logs e métricas" .-> cw["CloudWatch<br/>painel e alarme"]
    api -- PutEvents --> eb[["EventBridge<br/>barramento da auditoria"]]
    eb --> trilha["Lambda: trilha"] --> ddbt[("DynamoDB<br/>trilha")]
    eb -- "revisão" --> juiz["Lambda: juiz"]
    juiz -. "julgamento" .-> eb
    juiz -. "a fila do juiz" .-> bedrock & gemini
    api & worker -. "spans, pelo coletor ADOT" .-> xray["X-Ray"]
```

Tudo fica em `infra/` (CDK em TypeScript), na stack `Copiloto`. Uma segunda stack, `CopilotoGithub`, só guarda
a role que o GitHub Actions assume para publicar (ver [Publicar pelo GitHub Actions](#publicar-pelo-github-actions)).

- **Entrada:** o CloudFront entrega o front (bucket privado, com Origin Access Control) e a API em `/api/*`. É um
  endereço só, em HTTPS, sem CORS. O ALB é interno, e o CloudFront chega nele por um VPC origin. A rota da API não
  tem cache (cada resposta é de um atendente) nem compressão (que seguraria os eventos do SSE).
- **Rede:** VPC sem NAT Gateway, o item mais caro de uma VPC. As tarefas do Fargate ficam nas subnets públicas, com
  IP público, para chegar ao Bedrock, ao Gemini, à busca na web, ao SQS e ao ECR. O ALB, o RDS e o Redis ficam nas isoladas.
- **Computação:** a API e o worker usam a mesma imagem, com comandos diferentes. O worker não tem load balancer e
  escala de 1 a 3 tarefas pela soma das mensagens visíveis nas filas. As Lambdas da trilha e do juiz também rodam
  nessa imagem, com o `awslambdaric` de entrada.
- **Auditoria:** um barramento do EventBridge com duas regras: tudo o que vem do copiloto vai para a Lambda da
  trilha, e as revisões que passaram pelo modelo vão para a do juiz. Cada Lambda tem a sua DLQ.
- **Filas:** o tópico, as filas, as DLQs e as inscrições com filtro vêm do CDK. A app só acha as filas pelo nome.
  Elas são opcionais: com `-c filas=false`, a stack sobe sem SNS, SQS, Redis e worker, e os especialistas rodam
  dentro da API.
- **Dados:**
  - RDS Postgres 17 com pgvector: checkpointer, store e o banco fictício;
  - DynamoDB sob demanda: o registro de ações e a trilha de auditoria;
  - um nó do ElastiCache (`cache.t4g.micro`) com Valkey 8, só com TLS e com criptografia em repouso. O nó custa uns
    US$ 9 por mês. O Serverless (uns US$ 6) foi a primeira escolha, mas a criação falhou nesta conta sem motivo
    registrado.
- **Segredos:** a senha do banco é gerada pelo RDS no Secrets Manager. As chaves do Gemini e da busca na web
  ficam num segredo criado fora da stack: o valor nunca passa pelo CloudFormation, e o destroy não o apaga. A Lambda
  do juiz lê a chave do Gemini na partida, pelo SDK. O Bedrock não tem chave: usa a role de cada tarefa e da Lambda.
- **IAM de menor privilégio:** a role da API só publica no tópico. A do worker só consome as filas dos
  especialistas, sem as DLQs. As duas só chamam os modelos do Bedrock na fila do atendimento (nos de perfil de
  inferência, o perfil e o modelo base), e na tabela de ações só leem, gravam uma nova e listam. Só a API publica no barramento. A Lambda da trilha só grava item novo na tabela
  dela; a do juiz só publica no barramento, lê o segredo das chaves e chama os modelos da fila dele. A role do GitHub
  Actions só assume as roles do bootstrap do CDK, e só um job do ambiente `producao` deste repositório a assume.
- **Observabilidade:** o painel `Copiloto` no CloudWatch mostra pedidos, erros e tempo de resposta (p90) da API,
  as tarefas saudáveis e com problema, o Bedrock (chamadas, limites, tokens, latência), as tarefas, o banco, o SNS
  (publicados, entregues e falhas), as filas, as DLQs, o Redis (CPU do Valkey, memória e conexões) e os avisos dos
  logs, além das gravações e das ações repetidas barradas no DynamoDB, do juiz (concordância e falhas por critério) e
  das Lambdas. Os gráficos do SNS, das filas e do Redis só existem com filas. O alarme `copiloto-dlq-com-pedido`
  dispara com uma mensagem em qualquer DLQ das filas.
- **Rastreio:** um coletor do ADOT (`aws-otel-collector`, versão fixa) ao lado da API e do worker, na mesma tarefa,
  manda os spans ao X-Ray. Ele não é essencial: se cair, a app segue no ar, só sem rastreio.

## Qualidade

- **Testes:** `uv run pytest -q` roda 167 testes com um modelo falso, sem chave e sem custo. O do `BancoPostgres` e
  os da reindexação na troca de embeddings só rodam com `DATABASE_URL`. Os testes cobrem:
  - o grafo: ondas em paralelo e com dependência, aprovação que segura a onda seguinte, redação que falha ou
    inventa um valor, ação recusada, ação corrigida, ação repetida e a fila de modelos;
  - a API: SSE de ponta a ponta, 409 e 422 na borda, decisões de dois especialistas, login, visitantes e teto;
  - a triagem, os guardrails, a memória e o consumo;
  - as filas, com o `mock_aws` do moto e o fakeredis: filtro por assunto, DLQ, pedido repetido sem chamar o modelo,
    o grafo pausando e retomando com o especialista no worker, os passos ao vivo, a trava por correlação e o
    SIGTERM;
  - o servidor MCP: as 10 ferramentas, o cliente da sessão no lugar do que o modelo mandar e a ação sensível pelo
    protocolo;
  - o registro de ações no DynamoDB (moto): a escrita condicional que devolve o primeiro protocolo;
  - a trilha de auditoria: os eventos de uma ação proposta, corrigida, executada e revisada, a recusa, a resposta
    fixa que não vai ao juiz, a entrega pelo EventBridge (moto) e as duas Lambdas, com um juiz falso;
  - o rastreio: o span do especialista no worker é filho do span da API, do outro lado da fila;
  - a infraestrutura, no template do `cdk synth` (27 testes): banco, ALB e Redis fora da internet, chaves só no
    Secrets Manager, IAM do Bedrock, das filas, das tabelas e das Lambdas, CloudFront sem cache na API, escala e
    desligamento do worker, alarme da DLQ, o barramento e as regras da auditoria, o coletor do rastreio e a role do
    GitHub Actions. Sem o template, esses testes são pulados.
- **Testes do front:** `cd web && npx ng test --watch=false` roda 37 testes no Vitest, com o `fetch` e o
  `HttpClient` falsos:
  - o `postSse`: evento partido entre dois pedaços da rede, `\r\n`, várias linhas de `data` e o erro da API com
    a mensagem para o atendente (429, 422 e HTTP sem JSON);
  - o `AtendimentoService`: o rascunho ao vivo na ordem da triagem, o texto antes de uma ferramenta que sai, a
    parte pronta que não muda mais, o texto do `juntar` acima das partes, o erro no meio do fluxo e o 401 que
    devolve o atendente a visitante;
  - o componente `Decisao`, pela tela: aprovar ou editar o rascunho, Ctrl+Enter, a fonte que não veio da base,
    recusar com ou sem motivo, a correção que manda só o campo que mudou, o campo apagado que trava a aprovação e,
    com várias ações, uma decisão por ação, na ordem;
  - o `LoginService`: o visitante guardado no navegador, os cabeçalhos em todo pedido, a ida ao Cognito com o
    desafio do PKCE, a troca do código na volta (e a volta forjada, com outro `state`, que não troca), a saída
    também do Cognito e o 401 que só avisa quem entrou.
- **Lint:** `ruff check` e `ruff format --check` no Python, e `tsc` na infra.
- **CI:** o GitHub Actions (`.github/workflows/ci.yml`) roda, a cada push, três jobs: lint e testes do Python, testes e
  build do front, e synth da infra seguido de `tests/test_infra.py`. O `make check` roda o mesmo na máquina. O deploy
  (`.github/workflows/deploy.yml`) roda esse CI antes de publicar.
- **Evals:** `uv run python evals/avaliar_triagem.py`, `evals/avaliar_busca.py` e `make juiz` (com `--casos`, a
  calibração do juiz), descritos em [Avaliação](#avaliação).

## Como rodar

### Pré-requisitos

- [uv](https://docs.astral.sh/uv/), Node 22+ e Docker;
- uma [chave do Gemini](https://aistudio.google.com/apikey), obrigatória: os embeddings e as primeiras reservas vêm
  dela;
- AWS CLI v2 com `aws login`, para o Bedrock. Sem ele, o modelo principal falha e as reservas do Gemini respondem;
- opcional: uma chave do [Tavily](https://app.tavily.com), para os especialistas buscarem na web.

### Modo normal

```bash
cp .env.example .env    # preencha GOOGLE_API_KEY e descomente DATABASE_URL
make                    # Postgres (5433), API (8000) e front (4200) num terminal só; Ctrl+C para
```

Abra http://localhost:4200. A documentação da API fica em http://127.0.0.1:8000/docs.

O `make` confere a sessão da AWS e abre o `aws login` se ela venceu. As partes também sobem em terminais separados:
`make banco`, `make api` e `make front`. Sem `DATABASE_URL`, tudo fica em memória e some ao reiniciar.

### Modo com filas, como na AWS

```bash
make filas                            # moto (SNS e SQS, porta 5000) e Redis (6379)
make worker                           # worker de todos os especialistas; cria as filas no emulador
ESPECIALISTAS_REMOTOS=true make api   # em outro terminal
make front                            # em outro terminal
```

Use o Postgres (`DATABASE_URL`): sem ele, a API e o worker não dividem o banco fictício nem as pausas. As filas do
emulador ficam em http://localhost:5000/moto-api/. O `make parar` para o Postgres, o moto e o Redis.

Para o registro de ações no DynamoDB, como na AWS, passe `TABELA_ACOES=copiloto-acoes` à API e ao worker. A tabela
nasce no moto. Para ver o que foi gravado:
`aws dynamodb scan --table-name copiloto-acoes --endpoint-url http://localhost:5000 --region us-east-1`.

### Rastreio e auditoria no uso local (opcional)

```bash
make rastreio   # Jaeger: traces em http://localhost:16686
```

Com `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318` no `.env`, a API e o worker mandam spans ao Jaeger. No modo
com filas, o trace de uma mensagem mostra a API e, debaixo dela, o especialista no worker. Os eventos de auditoria
vão para o log da API (`Auditoria acao.decidida: {...}`). Com `EVENTOS_BARRAMENTO` no `.env` (o `Barramento` do
deploy), eles vão ao EventBridge da AWS, e a trilha e o juiz de lá recebem também o que acontece aqui.

### Servidor MCP do banco (opcional)

```bash
npx @modelcontextprotocol/inspector uv run copiloto-mcp   # o MCP Inspector, pelo stdio
uv run copiloto-mcp --http                               # HTTP em http://127.0.0.1:8001/mcp
MCP_URL=http://127.0.0.1:8001/mcp make api               # a API usa o servidor de fora, em outro terminal
```

Sem `MCP_URL`, a API e o worker rodam o servidor no próprio processo. Com o servidor de fora, use o Postgres
(`DATABASE_URL`): sem ele, cada processo tem o seu banco fictício em memória.

### LangGraph Studio (opcional)

```bash
make studio   # langgraph dev na porta 2024
```

Abra https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024 (pede login gratuito no LangSmith). No campo
de contexto do assistente, informe o cliente: `{"cliente_id": "c-001", "atendente_id": "studio"}`. O Studio mostra o
grafo, o estado de cada nó, a pausa da revisão e a das ações sensíveis, e deixa voltar a um ponto e rodar de novo dali.
O banco fictício e a base de normas ficam na memória do processo; as conversas e as pausas, no checkpointer do Studio.

### Login com o Google (opcional)

O login passa pelo Cognito, então o pool precisa existir na AWS, mesmo para o front local:

1. No Google Cloud Console, crie um ID do cliente OAuth do tipo "Aplicativo da Web". Ponha o ID em
   `GOOGLE_CLIENT_ID` e o segredo em `GOOGLE_CLIENT_SECRET`, no `.env`.
2. `make segredo` guarda o segredo no Secrets Manager e `make deploy-google` cria o pool (veja "Publicar na AWS").
3. No OAuth Client do Google, em URIs de redirecionamento autorizados, cadastre o `RetornoDoGoogle` que o deploy
   mostra.
4. Copie `CognitoPool`, `CognitoCliente` e `CognitoDominio`, da saída do deploy, para `COGNITO_POOL_ID`,
   `COGNITO_CLIENT_ID` e `COGNITO_DOMINIO` no `.env`, e reinicie a API. Sem eles, o botão "Entrar" não aparece.

### Publicar na AWS

Pré-requisitos: AWS CLI v2 com `aws login`, Docker (o CDK constrói a imagem na máquina) e o bootstrap do CDK, uma
vez por conta e Região (`cd infra && npx cdk bootstrap`).

1. `make segredo` cria ou atualiza o segredo `copiloto/chaves` com as chaves do Gemini e do Tavily e o segredo do
   OAuth Client do Google, do `.env`, sem mostrá-los.
2. `make deploy` publica só com visitantes. `make deploy-google` publica com o login pelo Cognito, com o
   `GOOGLE_CLIENT_ID` do `.env`. A primeira vez leva uns 20 minutos, por causa do RDS e do CloudFront.
3. O deploy mostra o `Endereco`, o `PainelUrl`, o `Barramento` e a `Trilha`. Com o login, também o
   `RetornoDoGoogle` (para o OAuth Client do Google) e o pool, o app e o domínio do Cognito (para o `.env`).

Para ver a trilha de um atendimento (o ID está na URL da tela):

```bash
aws dynamodb query --table-name <Trilha> --key-condition-expression "atendimento_id = :a" \
  --expression-attribute-values '{":a": {"S": "<atendimento>"}}' --query "Items[].tipo.S"
```

Os traces ficam no console do CloudWatch, em X-Ray traces, filtrados pelo serviço `copiloto-api`.
4. `make destroy` apaga a stack. O segredo das chaves fica.

O RDS, as duas tarefas do Fargate, o ALB e o ElastiCache cobram por hora, mesmo sem uso. Destrua a stack quando
não estiver usando. Para gastar menos, `cd infra && npx cdk deploy Copiloto -c filas=false` sobe sem SNS, SQS,
Redis e worker, e os especialistas rodam dentro da API.

### Publicar pelo GitHub Actions

O workflow `Deploy` publica a stack `Copiloto` sem chave da AWS guardada no GitHub. O job pede ao GitHub um token
OIDC, e a AWS troca o token por uma role de uma hora. Essa role só confia em jobs do ambiente `producao` deste
repositório e só assume as roles do bootstrap do CDK, as mesmas do deploy local. O deploy é manual, para não
publicar a cada push, e só roda depois do CI passar.

1. `make deploy-github`, uma vez por conta: sobe a stack `CopilotoGithub`, com o provedor OIDC do GitHub e a role.
   Ela mostra a `RoleDePublicacao`. O `make destroy` não a apaga.
2. No GitHub, em Settings > Environments, crie o ambiente `producao` e, em Deployment branches and tags, deixe só a
   `main`: a role confia no ambiente, não na branch. Para pedir aprovação antes de cada deploy, marque Required
   reviewers.
3. Em Settings > Secrets and variables > Actions, na aba Variables, crie `AWS_ROLE_ARN` com a `RoleDePublicacao`.
   Para o login pelo Cognito, crie também `GOOGLE_CLIENT_ID`. Nenhum dos dois é segredo: o do Google fica no
   Secrets Manager (`make segredo`), e o CloudFormation o lê no deploy.
4. Em Actions > Deploy > Run workflow, publique.

A role confere o `sub` do token no formato que o GitHub usa neste repositório, com os IDs do dono e do repositório
(`repo:Gabriel-Ferrari@54036147/copiloto-atendimento@1487646270`): um repositório apagado e recriado com o mesmo nome
não herda a role. Um fork passa o dele no passo 1:

```bash
cd infra && npx cdk deploy CopilotoGithub \
  -c githubSub=$(gh api repos/dono/nome/actions/oidc/customization/sub --jq .sub_claim_prefix)
```

## Limitações conhecidas

- **Visitante sem login:** o ID do visitante fica no navegador. Quem souber esse ID vê os atendimentos e os
  clientes dele, como num link secreto; os dados são fictícios.
- **Worker:** o nó desiste depois de 120 s sem retentativa. Se o worker cair sem o SIGTERM (falta de memória, por
  exemplo), a trava do pedido só vence em 300 s. Uma mensagem acima de 256 KB, o limite do SNS, pediria o padrão
  claim-check.
- **Concorrência:** o teto diário lê e grava sem atomicidade. O registro de ações também, mas só no store (uso
  local); na AWS, ele usa a escrita condicional do DynamoDB.
- **Trilha:** a publicação no EventBridge não é transacional; se falhar, o evento fica só no log da API. Uma
  revisão com mais de 200 KB de consultas vai para a trilha sem elas e não é julgada.
- **Juiz:** quando o Ergo falha, julga a reserva; as métricas do painel misturam os modelos (o de cada julgamento fica
  na trilha).
- **Gemini:** a chave tem limites por minuto e por dia. Sem o Bedrock, a demo depende deles, e os embeddings dependem
  do Gemini sempre. As mensagens que ele responde saem da AWS (CPF e cartão vão mascarados).
- **Guardrails:** são regex. Avisam, não bloqueiam, e os números por extenso só vão até 99.
- **Apagar um fato** tira o fato da memória, mas o texto pode seguir no histórico da conversa em que foi dito.
- **Infra de demonstração:** RDS e Redis numa zona só, sem réplica, sem domínio próprio, e uma conexão ao Postgres
  para o checkpointer e outra para o store, sem pool.

## Próximos passos

O projeto segue em andamento. O que já foi feito está marcado; o resto não tem data prometida.

**Agentes e grafo**
- [x] Especialistas em paralelo, com dependência em ondas, e uma resposta só, numa voz só.
- [x] Cada ação decidida separadamente, inclusive com `edit`: o atendente corrige os argumentos antes de a ação rodar.
- [x] Streaming da sugestão enquanto o modelo escreve.
- [x] Memória que consolida fatos repetidos ou contraditórios, e o atendente pode apagar um fato (LGPD).
- [x] Ferramentas do banco num servidor MCP (`FastMCP` e `langchain-mcp-adapters`), com o cliente da sessão
      injetado em toda chamada.
- [x] Passos ao vivo dos especialistas remotos no painel (`get_stream_writer`) e o consumo dos workers no total do
      atendimento.
- [x] Depurar o grafo no LangGraph Studio (`langgraph.json` + `make studio`).

**Qualidade e segurança da resposta**
- [x] Alertas para fonte que não veio da base, prazo ou valor sem fonte e pedido de senha ou código.
- [x] LLM-as-judge da fundamentação, usando os descartes e as edições do atendente.
- [x] Eval da triagem com mensagens ambíguas, com erros de digitação, com vários assuntos e com dependência entre eles.
- [x] Regras fixas da triagem só para mensagem de um assunto: "perdi meu cartão e quero saber meu saldo" vai ao modelo.
- [x] Correções a partir das conversas reais da demo: o Pix é achado pelo valor, pela data e pelo destinatário (o
      copiloto não pede o id ao cliente), engano vai para a devolução voluntária e golpe para o MED, alerta de ação
      prometida que não rodou e texto sem negrito.
- [x] Conversas de vários turnos no eval da triagem.
- [x] Fora do escopo desde a primeira mensagem: investimento junto de um pedido atendido vira aviso fixo, sem
      indicar consultor; "esquece" e "obrigado" no meio da conversa não recebem outro "Olá".
- [x] Critérios de tom no juiz: uma voz só, pedido de dado que o banco não pede, jargão, acolhimento e próximo passo,
      com casos rotulados para calibrar o juiz. O markdown já sai no guardrail.
- [x] Testes do front (Vitest) para `sse.ts` e `AtendimentoService`.

**Identidade e demo pública**
- [x] `atendente_id` vindo do token (login com o Google, opcional) e visitante anônimo isolado por navegador.
- [x] Teto diário de mensagens.
- [x] Clientes por atendente: cada visitante tem a sua cópia dos clientes fictícios e vê só os que criou.
- [x] Editar o nome e excluir os clientes criados; as cópias dos clientes de exemplo não mudam.
- [x] Login com o Cognito, com o Google federado: authorization code com PKCE no front, e o ID de antes mantido.

**AWS e filas**
- [x] Tudo no Bedrock primeiro: o Mistral Large 3 de reserva do Nova, escolhido pelo eval da triagem, e o Claude
      fora da fila.
- [x] Reserva em outro provedor: o Gemini logo depois do principal, no atendimento e no juiz, e nos embeddings, para
      um bloqueio do Bedrock na conta não derrubar a demo.
- [x] Deploy em CDK: Bedrock, ECS Fargate (API e worker), RDS com pgvector, SNS e SQS com DLQ, ElastiCache e
      CloudFront.
- [x] Especialista remoto por fila e resposta por Redis pub/sub com correlation id.
- [x] Tracing e custo por atendimento (LangSmith).
- [x] Worker que trata o SIGTERM: para de ler e termina o que já pegou.
- [x] Lock por correlação no Redis (`SET NX`), para a visibilidade vencida não chamar o modelo duas vezes.
- [x] Registro de ações no DynamoDB, com escrita condicional para a idempotência.
- [x] Eventos de auditoria (ação proposta, aprovada, recusada, executada) no EventBridge, com uma Lambda que grava a
      trilha no DynamoDB.
- [x] Juiz assíncrono: cada revisão julgada logo depois por uma Lambda, fora do caminho do atendente, com a
      concordância e as falhas por critério no painel.
- [x] Tracing com o X-Ray, da API ao worker: OpenTelemetry com o coletor do ADOT e o contexto dentro do pedido.
- [x] Deploy pelo GitHub Actions com OIDC, sem chave da AWS guardada.

## Estrutura de pastas

```
src/copiloto/
  agentes/          prompts, triagem, especialistas (create_agent + middlewares) e a fila de modelos
  api/              FastAPI: rotas, esquemas, eventos SSE, login e teto diário
  dados/            banco fictício (JSON, em memória ou no Postgres) e as normas em Markdown
  ferramentas/      ferramentas de cartões, Pix e conta; o servidor MCP e a conexão dos agentes
  fila/             transporte (SNS, SQS e Redis), nó remoto e worker
  grafo/            estado, nós e montagem do StateGraph
  lambdas/          as Lambdas da trilha de auditoria e do juiz assíncrono
  memoria/          checkpointer e store, fatos do cliente, conhecimento e registro de ações
  auditoria.py      os eventos da trilha (EventBridge, ou o log no uso local)
  config.py         configurações lidas do .env
  consumo.py        tokens e custo por atendimento
  dependencias.py   raiz de composição
  dominio.py        modelos, Contexto da sessão e o contrato Banco
  guardrails.py     máscara de CPF e cartão e os alertas da revisão
  juiz.py           o juiz das respostas (LLM-as-judge), do eval e da Lambda
  rastreio.py       OpenTelemetry: o trace da API ao worker
  studio.py         o grafo para o LangGraph Studio
web/                front Angular 22 (signals, zoneless, OnPush), SSE por fetch
infra/              CDK em TypeScript: a stack Copiloto e a role do deploy pelo GitHub (CopilotoGithub)
.github/workflows/  CI a cada push e o deploy manual com OIDC
evals/              eval da triagem e LLM-as-judge
tests/              pytest: grafo, API, filas emuladas e o template da infra
docs/               grafo.md, filas.md e a imagem da tela
Makefile            atalhos (make help)
langgraph.json      configuração do langgraph dev (Studio)
docker-compose.yml  Postgres com pgvector; moto e Redis no perfil filas; Jaeger no perfil rastreio
Dockerfile          imagem da API, do worker e das Lambdas
```

## Referências

LangChain e LangGraph:
[Agentes](https://docs.langchain.com/oss/python/langchain/agents) ·
[Middlewares prontos](https://docs.langchain.com/oss/python/langchain/middleware/built-in) ·
[Humano no controle](https://docs.langchain.com/oss/python/langchain/human-in-the-loop) ·
[Runtime e contexto](https://docs.langchain.com/oss/python/langchain/runtime) ·
[Graph API: Send e Command](https://docs.langchain.com/oss/python/langgraph/graph-api) ·
[Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) ·
[Persistência](https://docs.langchain.com/oss/python/langgraph/persistence) ·
[Stores](https://docs.langchain.com/oss/python/langgraph/stores) ·
[Subgrafos](https://docs.langchain.com/oss/python/langgraph/use-subgraphs)

AWS:
[Filtro de mensagens do SNS](https://docs.aws.amazon.com/sns/latest/dg/sns-message-filtering.html) ·
[DLQ do SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html) ·
[VPC origins do CloudFront](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html)

Web:
[SSE no FastAPI](https://fastapi.tiangolo.com/tutorial/server-sent-events/) ·
[linkedSignal](https://angular.dev/guide/signals/linked-signal)
