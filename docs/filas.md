# Especialistas em workers atrás de filas

No modo padrão, cada especialista (cartões, Pix, conta) roda dentro do nó do grafo, no processo da API. No modo
remoto, o nó só publica o pedido numa fila e espera: quem roda o agente é um worker, que pode escalar sozinho por
assunto. A configuração liga o modo remoto (`ESPECIALISTAS_REMOTOS=true`); na AWS, a stack liga por padrão. Os
testes e o `make dev` não mudam.

Na máquina, o SNS e o SQS são emulados pelo moto. Na AWS, o mesmo desenho roda com os serviços de verdade (veja o
fim deste documento).

## Desenho

```mermaid
flowchart LR
    subgraph api ["API (grafo)"]
        no["no_especialista_remoto<br/>um por assunto"]
    end
    no -- "Publish, atributo assunto" --> topico[["SNS<br/>copiloto-pedidos"]]
    topico -- "filtro assunto=pix, raw" --> fpix[("SQS copiloto-pix")]
    topico -- "assunto=cartoes" --> fcartoes[("SQS copiloto-cartoes")]
    topico -- "assunto=conta" --> fconta[("SQS copiloto-conta")]
    fpix -. "3 falhas" .-> dpix[("DLQ copiloto-pix-dlq")]
    fpix & fcartoes & fconta --> worker["copiloto-worker<br/>long polling, roda responder()"]
    worker -- "SET copiloto:resposta:correlação<br/>PUBLISH copiloto:respostas:correlação" --> redis[("Redis")]
    redis -- "SUBSCRIBE" --> no
    worker <--> pg[("Postgres<br/>checkpointer e store")]
```

- **Pedido:** o nó publica no tópico `copiloto-pedidos` com o atributo `assunto`. Cada especialista tem uma fila
  SQS inscrita com filtro nesse atributo e com entrega raw (a fila recebe o corpo como o nó publicou, sem o
  envelope do SNS). Cada fila tem uma DLQ: depois de 3 recebimentos sem sucesso, a mensagem vai para ela.
- **Worker:** faz long polling nas filas, roda `responder(...)` (o mesmo código do nó local, em
  `copiloto.grafo.nos`), guarda a resposta e publica no Redis. Só depois disso ele apaga a mensagem. Se falhar,
  não apaga: a mensagem volta quando a visibilidade (120 s) vence.
- **Resposta:** o nó assina o canal **antes** de publicar o pedido, espera até `FILA_ESPERA_SEGUNDOS` (120) e
  devolve `{"partes": {assunto: parte}}`, igual ao nó local. O `juntar` não percebe a diferença.

O código fica em `src/copiloto/fila/`:

- `transporte.py`: a publicação, a espera, a criação das filas no emulador e a serialização do pedido;
- `no.py`: `no_especialista_remoto(assunto, transporte)`;
- `worker.py`: o worker e o comando `copiloto-worker`.

### Correlação e idempotência

O LangGraph roda o nó de novo ao retomar depois de uma pausa e numa retentativa, e o SQS entrega pelo menos uma vez.
Por isso, cada pedido tem uma correlação determinística:

```
<thread do atendimento>:<checkpoint_ns da tarefa>:<passo>
```

- O `checkpoint_ns` (por exemplo, `pix:0e78…`) é o mesmo quando o nó roda de novo e muda a cada mensagem. Ele já
  traz o assunto, e com as ondas do despacho cada onda tem a sua tarefa.
- O passo 0 é a resposta. O passo 1 em diante é a retomada depois de cada pausa.
- A thread do agente no worker é a correlação sem o passo (a "conversa"). Ela não é `<atendimento>:<assunto>`: com
  uma thread por atendimento, as mensagens de turnos diferentes se misturariam no agente. No modo local, o subgrafo
  também começa limpo a cada tarefa.

O worker responde cada correlação uma vez só e guarda a resposta em três lugares (antes de rodar o agente, ele
também pega a trava da correlação; veja "Trava por correlação"):

1. **No Redis, por um dia:** o nó lê dali antes de publicar. Numa retomada, as pausas já respondidas voltam na hora,
   sem passar pela fila.
2. **No store do worker (o Postgres):** é a cópia que vale enquanto durar o atendimento. Ela fica no namespace
   `("filas", "respostas")`.
3. **No checkpointer do agente:** quando o worker caiu antes de guardar a resposta, a mensagem chega de novo. Nesse
   caso, ele lê o estado da thread: devolve a pausa pendente, continua o agente de onde parou ou devolve o resultado
   que já existe. Em nenhum desses casos ele chama o modelo de novo.

### Trava por correlação

A resposta guardada evita repetir o que já terminou, mas não o que ainda está rodando. Se a visibilidade da fila
vencer com o agente no meio, ou se o SQS entregar a mensagem duas vezes, um segundo worker chamaria o modelo de
novo. Por isso, antes de rodar o agente, o worker pega uma trava no Redis:

```
SET copiloto:trava:<correlação> <id do worker> NX EX 300
```

- **Pegou:** roda o agente, guarda e publica a resposta, e solta a trava no `finally`.
- **Não pegou:** outro worker está rodando o mesmo pedido. Esta cópia sai da fila, e quem pegou primeiro responde no
  canal da correlação, onde o nó espera.
- **300 s:** a visibilidade da fila na AWS, bem mais que os 120 s que o nó espera. Se o worker cair sem soltar, a
  trava vence sozinha.
- **Soltar** lê o dono e apaga em dois passos. Se a trava vencer bem no meio e outro worker a pegar, o certo é um
  script Lua (comparar e apagar numa operação só). Isso está marcado no código.

### Desligamento com SIGTERM

O ECS manda SIGTERM ao parar uma tarefa (deploy ou autoscaling) e SIGKILL depois do `stopTimeout`, que no worker é
120 s (o máximo do Fargate; o padrão é 30 s). Ao receber o SIGTERM, o worker:

1. para de começar leituras novas;
2. termina os pedidos que já pegou, porque cada rodada espera os pedidos dela;
3. devolve na hora (`ChangeMessageVisibility` com zero) o que chegar na leitura que estava em andamento (o long
   polling de até 20 s), para outro worker pegar sem esperar a visibilidade.

O Ctrl+C (SIGINT) continua parando o worker na hora, como no uso local.

### Registro de ações no DynamoDB

As ferramentas sensíveis gravam no registro de ações antes de responder. Com dois workers, a mesma ação pode chegar
duas vezes ao mesmo tempo. Na AWS (`TABELA_ACOES`), o registro é uma tabela do DynamoDB:
- **Chaves:** `cliente_id` é a de partição e `tipo#referencia` é a de ordenação.
- **Gravação:** a ação é gravada com `ConditionExpression="attribute_not_exists(acao)"`. Das duas chamadas, uma grava
  e a outra recebe `ConditionalCheckFailedException` e devolve o protocolo da primeira.

No emulador, a tabela nasce no moto quando a API ou o worker sobem com `TABELA_ACOES`. Sem a variável, o registro
fica no store, com busca e gravação em dois passos.

### Aprovação humana entre processos

O agente do worker tem checkpointer próprio (o mesmo Postgres do `DATABASE_URL`), então a pausa dele sobrevive
entre processos.

```mermaid
sequenceDiagram
    autonumber
    participant G as Grafo (nó cartoes)
    participant R as Redis
    participant Q as SNS → SQS cartoes
    participant W as Worker
    participant A as Agente (checkpointer)

    G->>R: SUBSCRIBE canal …:0 e GET …:0 (vazio)
    G->>Q: pedido, passo 0
    Q->>W: ReceiveMessage (long polling)
    W->>A: ainvoke, thread = conversa
    A-->>W: interrupt: bloquear_cartao
    W->>R: SET + PUBLISH {"pausa": action_requests}
    W->>Q: DeleteMessage
    R-->>G: {"pausa": …}
    G->>G: interrupt(pausa): a API mostra a ação ao atendente
    Note over G: o atendente aprova, e o nó roda de novo
    G->>R: GET …:0 (guardada: a mesma pausa, sem fila)
    G->>G: interrupt devolve {"decisions": […]}
    G->>Q: pedido, passo 1, com as decisões
    Q->>W: ReceiveMessage
    W->>A: Command(resume=decisões)
    A-->>W: resposta final
    W->>R: SET + PUBLISH {"parte": …}
    R-->>G: {"parte": …} vira partes[cartoes]
```

- A pausa do agente vira pausa do grafo com o mesmo valor do `HumanInTheLoopMiddleware` (`action_requests`). Por
  isso, `pendencia()` e `retomada()` da API funcionam sem mudança.
- Com duas pausas seguidas (bloquear e depois contestar), o nó refaz as pausas em ordem. O `interrupt()` devolve a
  decisão de cada uma, e as respostas guardadas evitam pedir ao worker o que ele já respondeu.
- Se o nó rodar de novo antes da decisão, a pausa volta do Redis em milissegundos, sem chamar o modelo.

## Como rodar

```bash
make filas        # moto (SNS e SQS, porta 5000) e Redis (6379), no perfil `filas` do docker compose
make worker       # sobe os dois, se preciso, e o worker de todos os assuntos; ele cria as filas no emulador
make worker ASSUNTOS=pix,cartoes   # só alguns assuntos (outro terminal pode rodar o resto)
ESPECIALISTAS_REMOTOS=true make api
```

- Os padrões da configuração apontam para o emulador. Só a chave `ESPECIALISTAS_REMOTOS` muda.
- Rode o worker antes da primeira mensagem: antes de as filas existirem, o tópico não entrega para ninguém e o nó
  desiste depois de `FILA_ESPERA_SEGUNDOS`.
- O `make banco` e o `make dev` continuam subindo só o Postgres. O `make parar` para os três.
- O Ctrl+C no worker leva até 20 s, o tempo de o long polling em curso voltar. Um pedido que estava no meio não é
  apagado e volta para a fila.
- Variáveis (todas opcionais): `REDIS_URL`, `FILA_ENDPOINT` (vazio é a AWS de verdade), `FILA_TOPICO`,
  `FILA_PREFIXO`, `FILA_ESPERA_SEGUNDOS`.

Para ver as filas no emulador, abra `http://localhost:5000/moto-api/`. Os testes (`tests/test_fila.py`) usam o
`mock_aws` do moto e o fakeredis, sem rede nem Docker.

### Passos ao vivo e consumo

Enquanto o agente roda, o worker publica no canal da correlação os mesmos eventos que o subgrafo gera no modo local:
`{"passo": {...}}` (ferramenta e resultado), `{"texto": {...}}` (pedaço do rascunho) e, no fim, `{"consumo": {modelo:
uso}}`. Só depois vem a `parte` ou a `pausa`.

- O nó repassa cada aviso com `langgraph.config.get_stream_writer()` e continua esperando a resposta.
- O `eventos.py` lê o modo `custom`: passo e texto viram o mesmo evento SSE de hoje, e o consumo entra no total do
  atendimento. O front não muda.
- Os avisos só são publicados, nunca guardados. A pausa que volta do Redis na retomada, a resposta do store e a do
  checkpointer chegam sem avisos: nada se repete no painel nem no consumo.

### Rastreio pela fila

O pedido leva o contexto do trace da API no campo `rastreio` (o `traceparent` do W3C), posto no `publicar`. O worker
abre o span `especialista <assunto>` como filho dele, e as chamadas ao Bedrock dentro do agente ficam debaixo desse
span. Sem `OTEL_EXPORTER_OTLP_ENDPOINT`, o campo vai vazio e nada muda. No worker, a amostragem só aceita span com pai:
a leitura das filas, a cada 20 s, não vira trace.

## Limitações

- **Banco fictício compartilhado só com Postgres:** com `DATABASE_URL`, o banco fica numa tabela (`BancoPostgres`) que
  a API e os workers dividem: o cliente criado na tela existe no worker, e o cartão bloqueado pelo worker aparece
  bloqueado na API. Sem `DATABASE_URL`, cada processo tem o seu `BancoEmMemoria`, e o cliente criado na tela não
  existe no worker (o pedido falha 3 vezes e vai para a DLQ).
- **Consumo de quem desistiu:** os tokens que o worker gasta depois de o nó desistir (120 s) não entram no
  consumo do atendimento: ninguém está ouvindo o canal.
- **Sem `DATABASE_URL`:** o checkpointer e o store do worker ficam em memória. Uma pausa some se o worker
  reiniciar, e a memória do cliente fica separada da memória da API.
- **Sem retentativa no nó:** quando o worker não responde a tempo, o nó falha com `TimeoutError`. Como é um
  `OSError`, a `RetryPolicy` padrão não repete, e o atendente vê o erro depois de 120 s.
- **Worker que cai sem SIGTERM:** por falta de memória, por exemplo, a trava do pedido fica até vencer (300 s). Até
  lá, uma nova tentativa do mesmo pedido é descartada, e o atendente vê o erro do nó depois de 120 s.
- **Mensagem de até 256 KB:** é o limite do SNS. Uma conversa muito longa precisaria do padrão claim-check (o corpo
  no S3, a referência na fila).
- **boto3 síncrono:** ele roda numa thread (`asyncio.to_thread`). Com muito volume, a troca é o aiobotocore.
- **Respostas guardadas sem prazo no store:** elas acumulam no Postgres. A limpeza pode usar o TTL do store do
  LangGraph.
- **Repetição no `montar_grafo`:** o worker repete a lista de ferramentas comuns do `montar_grafo`. Uma função só
  vai servir aos dois quando o `montagem.py` puder mudar.

## Na AWS (em CDK: `infra/lib/filas.ts`, `redis.ts`, `worker.ts` e `acoes.ts`)

- **Filas:** o CDK cria o tópico, as filas, as DLQs e as inscrições. Na inscrição,
  `SqsSubscription(fila, filterPolicy, rawMessageDelivery: true)` já cria a policy da fila para o SNS. A app não
  cria nada: `FILA_ENDPOINT` vazio e `FILA_TOPICO` com o ARN. O worker acha as filas pelo nome
  (`<prefixo><assunto>`).
- **IAM:** a task da API recebe `sns:Publish` só nesse tópico. A do worker recebe o consumo das filas (receive,
  delete, `GetQueueUrl`) e o Bedrock. O tópico é a fronteira de confiança: quem publica nele escolhe o `cliente_id`
  do contexto.
- **Redis:** um nó do ElastiCache (`copiloto-respostas`), com Valkey 8.0 em `cache.t4g.micro`, nas subnets
  isoladas, com TLS (`rediss://`), criptografia em repouso e a 6379 aberta só para a API e o worker. Sem modo
  cluster, o `Redis` comum do redis-py fala com ele, e a stack não passa `REDIS_CLUSTER`. Custa uns US$ 9 por mês.
- **Por que não o Serverless:** ele foi a primeira escolha (uns US$ 6 por mês, cobra pelo que guarda), mas a criação
  falhou nesta conta sem motivo registrado: ficou em `create-failed`, sem criar o endpoint. O nó é o caminho mais
  comum. A opção continua na app: o Serverless só aceita cliente de cluster, e `REDIS_CLUSTER=true` troca o `Redis`
  pelo `RedisCluster`.
- **Sem filas:** com `npx cdk deploy -c filas=false`, a stack sobe sem SNS, SQS, Redis e worker, e os especialistas
  rodam dentro da API.
- **Worker no Fargate:** um serviço só, com a mesma imagem da API e o comando `copiloto-worker`, sem load balancer.
  Ele escala de 1 a 3 tarefas pela soma de `ApproximateNumberOfMessagesVisible` das filas.
- **Visibilidade de 300 s** na AWS (120 s no emulador): a API espera 120 s, e sobra folga para os modelos de reserva.
- **Desligamento:** o contêiner do worker tem `stopTimeout` de 120 s: depois do SIGTERM, ele termina o que pegou
  antes do SIGKILL.
- **Registro de ações:** a tabela do DynamoDB (`infra/lib/acoes.ts`), sob demanda. As roles da API e do worker só
  têm `GetItem`, `PutItem` e `Query` nela, e a variável `TABELA_ACOES` leva o nome às duas.
- **Painel e alarme:** o painel "Copiloto" mostra, por fila, as mensagens visíveis, a idade da mais antiga e as em
  processamento. Mostra também o SNS (publicados, entregues e falhas), as DLQs, o worker e o Redis (CPU do Valkey,
  memória usada e conexões). Esses gráficos só existem com filas. O alarme `copiloto-dlq-com-pedido` dispara com
  uma mensagem em qualquer DLQ, porque ela é um atendimento que o atendente viu falhar.
