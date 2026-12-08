#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib/core';
import { CopilotoStack } from '../lib/copiloto-stack';

const app = new cdk.App();

// Opcional: sem ele, só visitantes. Não é segredo (o front mostra o botão do Google com ele), mas é da conta de
// quem publica: vem na linha de comando, não no código.
const googleClientId: string | undefined = app.node.tryGetContext('googleClientId');

// Conta e Região vêm do perfil do AWS CLI (CDK_DEFAULT_*), não do código.
const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: process.env.CDK_DEFAULT_REGION };

new CopilotoStack(app, 'Copiloto', { env, tags: { projeto: 'copiloto-atendimento' }, googleClientId });
