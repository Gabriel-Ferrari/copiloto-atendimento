# Front do copiloto

Angular 22 com componentes standalone, signals, zoneless e `OnPush`.

- `atendimento.service.ts`: estado em signals e chamadas à API.
- `sse.ts`: SSE sobre `POST`, com `fetch` + `getReader`, porque o `EventSource` só faz `GET`.
- `conversa/`: a conversa com o cliente. O atendente digita como se fosse o cliente.
- `painel/`: passos do copiloto, aprovação de ações, revisão da resposta e memória do cliente.

`npm start` sobe em http://localhost:4200 e repassa `/api` para a API em `127.0.0.1:8000` (`proxy.conf.json`).
