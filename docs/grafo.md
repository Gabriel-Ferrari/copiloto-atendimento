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
    triagem{{"triagem<br/>regras primeiro, o modelo só se nenhuma casar<br/>um ou mais assuntos, vai para o primeiro com Command(goto)"}}
    triagem -.-> cartoes & pix & conta & seguranca & fora_escopo & boas_vindas
    cartoes & pix & conta --> proximo{"proximo_assunto<br/>falta algum assunto na fila?"}
    proximo -. "sim: o próximo, que escreve a parte dele depois" .-> cartoes & pix & conta
    proximo -- não --> revisao
    seguranca & fora_escopo & boas_vindas --> revisao
    revisao[["revisao<br/>interrupt(): o atendente aprova, edita ou descarta"]]
    revisao --> fim(["A resposta entra na conversa<br/>e a decisão vira feedback no store"])
```

- O estado (`Estado`) é a conversa mais `destinos`, `fila`, `sugestao`, `alertas` e `consultas`.
- Com mais de um assunto, os especialistas respondem um de cada vez. Cada um recebe o rascunho do anterior e escreve
  só a continuação, juntada no fim; assim o texto que o front mostrou ao vivo não muda. `consultas` junta o que todos
  leram, para os alertas não acusarem o valor que veio de outro.
- O checkpointer salva o estado a cada passo, com `thread_id` igual ao id do atendimento. Por isso a pausa pode durar horas e voltar em outro processo.
- `triagem` e os especialistas têm `RetryPolicy`: um erro passageiro do Gemini roda o nó de novo.

## 2. Dentro de um especialista

O nó `no_especialista` busca o que o copiloto lembra do cliente e chama o agente do `create_agent`. O laço abaixo
é o mesmo para cartões, Pix e conta; só mudam as ferramentas e quais delas são sensíveis.

```mermaid
flowchart TD
    no(["no_especialista"]) --> memoria["Fatos do cliente<br/>busca semântica no store"]
    memoria --> limite{"ModelCallLimit<br/>até 8 chamadas por turno"}
    limite -->|dentro do limite| modelo["model<br/>dynamic_prompt monta o prompt com o cliente e a data<br/>ModelRetry tenta de novo se falhar"]
    limite -->|estourou| saida
    modelo --> hitl{"HumanInTheLoop<br/>a ferramenta pedida é sensível?"}
    hitl -->|não pediu ferramenta| saida
    hitl -->|consulta| tools
    hitl -->|"sensível: bloquear, contestar, MED"| pausa[["interrupt(): o atendente aprova ou recusa"]]
    pausa -->|aprova| tools["tools<br/>dados do banco, base de conhecimento, memória"]
    pausa -->|recusa com motivo| limite
    tools --> limite
    saida(["sugestao<br/>+ alerta se citou fonte que não veio da base"])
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
