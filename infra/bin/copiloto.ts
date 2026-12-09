#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib/core';
import { CopilotoStack } from '../lib/copiloto-stack';
import { GithubStack } from '../lib/github';

const app = new cdk.App();

// Opcional: sem ele, só visitantes. Não é segredo (o front mostra o botão do Google com ele), mas é da conta de
// quem publica: vem na linha de comando, não no código.
const googleClientId: string | undefined = app.node.tryGetContext('googleClientId');

// Conta e Região vêm do perfil do AWS CLI (CDK_DEFAULT_*), não do código.
const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: process.env.CDK_DEFAULT_REGION };

const tags = { projeto: 'copiloto-atendimento' };

new CopilotoStack(app, 'Copiloto', { env, tags, googleClientId });

// A role que o GitHub Actions assume para publicar a stack acima. Sobe uma vez (make deploy-github); um fork passa o
// repositório dele com -c githubRepo=dono/nome.
const repositorio: string = app.node.tryGetContext('githubRepo') ?? 'Gabriel-Ferrari/copiloto-atendimento';
new GithubStack(app, 'CopilotoGithub', { env, tags, repositorio });
