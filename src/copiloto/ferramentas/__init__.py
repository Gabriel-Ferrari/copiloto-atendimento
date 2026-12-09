"""Ferramentas do banco, servidas por MCP (`servidor`) e consumidas pelos especialistas (`conexao`).

Cada ferramenta recebe o `cliente_id` como primeiro argumento, mas o modelo nunca o vê nem o escolhe: a conexão tira o
campo do esquema e põe o cliente da sessão em toda chamada. Ferramentas que mudam algo consultam o registro de ações
antes, para não repetir."""
