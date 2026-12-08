# Como o grafo funciona

Os diagramas seguem o grafo compilado (`montar_grafo(...).get_graph()` e `criar_agente(...).get_graph()`).
Linha tracejada é decisão em tempo de execução; caixa dupla é pausa (`interrupt`) esperando o atendente.

## 1. O atendimento

```mermaid
flowchart TD
    subgraph especialistas ["Especialistas: agente com ferramentas"]
        cartoes[cartoes]
        pix[pix]
        conta[conta]
    end
    subgraph fixas ["Respostas fixas: sem modelo"]
        seguranca[seguranca]
        fora_escopo[fora_escopo]
        boas_vindas[boas_vindas]
    end

    inicio(["Mensagem do cliente<br/>(a API já mascarou CPF e cartão)"]) --> triagem
    triagem{{"triagem<br/>regras primeiro, o modelo só se nenhuma casar<br/>um ou mais assuntos e quem espera quem"}}
    triagem -.-> despachar & seguranca & fora_escopo & boas_vindas
    despachar{{"despachar<br/>manda a próxima onda: Command(goto=[Send(...)])<br/>os assuntos que não esperam mais ninguém, todos ao mesmo tempo"}}
    despachar -.-> cartoes & pix & conta
    cartoes & pix & conta --> despachar
    despachar -.->|sem onda a mandar| juntar["juntar<br/>uma vez só: redige uma resposta só, na ordem da triagem"]
    juntar --> revisao
    seguranca & fora_escopo & boas_vindas --> revisao
    revisao[["revisao<br/>interrupt(): o atendente aprova, edita ou descarta"]]
    revisao --> fim(["A resposta entra na conversa<br/>e a decisão vira feedback no store"])
```

- O estado (`Estado`) é a conversa mais `destinos`, `espera`, `partes`, `sugestao`, `alertas` e `consultas`.
- Com mais de um assunto, a triagem diz também quem espera o resultado de quem, em `espera`. Em "cancela o Pix
  agendado e me diz como fica meu saldo", `{"conta": ["pix"]}`: o saldo muda com o cancelamento. Em "limite do Pix e
  meus cartões", nada espera. A saída do modelo é saneada: some a dependência de assunto fora da mensagem e a de um
  assunto com ele mesmo, e num ciclo nenhuma dependência fica. Os destinos são reordenados para quem espera vir depois,
  que é a ordem da resposta. Decisão por regra fixa não tem dependência.
- O `despachar` manda as ondas. Ele roda depois da triagem e depois de cada onda, e manda um `Send` para cada assunto
  que ainda não respondeu e não espera mais ninguém. Todos esses rodam no mesmo passo (superstep), e cada um devolve
  a sua parte em `partes`, que tem um reducer para juntar escritas paralelas. Quem esperava recebe no `Pedido` o que
  os anteriores responderam (`anteriores`), e o prompt diz que aquilo já foi feito nesta mensagem.
- O LangGraph só passa ao passo seguinte quando todos os nós do passo terminam, pausas incluídas. Por isso uma
  aprovação pendente na primeira onda segura a segunda, que consulta o saldo já com a ação feita. Com dependência, os
  passos ficam `triagem → despachar → pix → despachar → conta → despachar → juntar`; sem ela,
  `triagem → despachar → (pix ‖ cartoes) → despachar → juntar`. Nenhum especialista roda duas vezes: o `despachar` só
  manda quem ainda não tem parte.
- O `juntar` roda uma vez só, quando não há mais onda. Com mais de uma resposta, uma chamada ao modelo (a redação) escreve uma
  mensagem só: uma saudação, a ordem da triagem, nenhuma menção a especialistas. Ela não consulta nada; os alertas
  (fonte, prazo, valor e pedido de senha ou código) olham o texto final contra tudo o que os especialistas
  consultaram, então o que a redação inventar vira alerta. Se a redação falhar, seguem as respostas coladas.
- Se dois especialistas da mesma onda pausam ao mesmo tempo para aprovação, o estado tem duas pausas (`interrupts`). A API mostra as
  ações numa lista só e, na volta, agrupa as decisões pelo id de cada pausa: `Command(resume={id: {"decisions": ...}})`.
  O especialista que já tinha terminado não roda de novo.
- O checkpointer salva o estado a cada passo, com `thread_id` igual ao id do atendimento. Por isso a pausa pode durar horas e voltar em outro processo.
- `triagem` e os especialistas têm `RetryPolicy`: um erro passageiro do provedor do modelo roda o nó de novo.

## 2. Dentro de um especialista

O nó `no_especialista` chama `responder()`, que busca o que o copiloto lembra do cliente e chama o agente do
`create_agent`. No modo com filas, o worker roda o mesmo `responder()` ([filas.md](filas.md)). O laço abaixo é o
mesmo para cartões, Pix e conta; só mudam as ferramentas e quais delas são sensíveis.

```mermaid
flowchart TD
    no(["no_especialista"]) --> memoria["Fatos do cliente<br/>busca semântica no store"]
    memoria --> limite{"ModelCallLimit<br/>até 8 chamadas por execução"}
    limite -->|dentro do limite| modelo["model<br/>dynamic_prompt monta o prompt com o cliente e a data<br/>ModelRetry tenta de novo, ModelFallback passa a vez ao próximo modelo"]
    limite -->|estourou| saida
    modelo --> hitl{"HumanInTheLoop<br/>a ferramenta pedida é sensível?"}
    hitl -->|não pediu ferramenta| saida
    hitl -->|consulta| tools
    hitl -->|"sensível: bloquear, contestar, MED"| pausa[["interrupt(): o atendente aprova, corrige ou recusa"]]
    pausa -->|aprova ou corrige os dados| tools["tools<br/>dados do banco, base de conhecimento, memória"]
    pausa -->|recusa com motivo| limite
    tools --> limite
    saida(["parte do assunto<br/>texto, consultas e contexto do cliente<br/>os alertas saem depois, no juntar"])
```

- A ferramenta sensível olha o registro de ações antes de agir. Se o mesmo pedido já foi feito, devolve o protocolo antigo em vez de repetir.
- O id do cliente vem do `Contexto` da sessão (`runtime.context`), nunca de um argumento que o modelo escolhe.

## 3. Uma conversa de ponta a ponta

Caso do golpe com Pix: duas pausas, cada uma retomada por uma chamada da tela.

```mermaid
sequenceDiagram
    actor A as Atendente (tela)
    participant API as FastAPI (SSE)
    participant G as Grafo + checkpointer
    A->>API: POST /mensagens "Caí num golpe e fiz um Pix de 1500"
    API->>G: astream(mensagem, thread_id)
    G--)API: triagem Pix (regra), ultimos_pix, buscar_conhecimento, pausa em solicitar_devolucao_med
    API-->>A: SSE: passos e pendente (ação)
    A->>API: POST /acoes (approve)
    API->>G: Command(resume=approve)
    G--)API: MED registrado, rascunho pronto, pausa na revisão
    API-->>A: SSE: passos, rascunho em pedaços e pendente (revisão)
    A->>API: POST /revisao (aprovar ou editar)
    API->>G: Command(resume=decisão)
    G--)API: resposta aprovada entra no estado
    API-->>A: SSE: mensagem enviada ao cliente
```
