#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib/core';
import { CopilotoStack } from '../lib/copiloto-stack';
import { GithubStack } from '../lib/github';

const app = new cdk.App();

// Opcional: sem ele, só visitantes. Com ele, o login pelo Cognito, com o Google federado. O ID não é segredo, mas é
// da conta de quem publica: vem na linha de comando, não no código. O segredo do client fica no Secrets Manager.
const googleClientId: string | undefined = app.node.tryGetContext('googleClientId');

// Conta e Região vêm do perfil do AWS CLI (CDK_DEFAULT_*), não do código.
const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: process.env.CDK_DEFAULT_REGION };

const tags = { projeto: 'copiloto-atendimento' };

new CopilotoStack(app, 'Copiloto', { env, tags, googleClientId });

// A role que o GitHub Actions assume para publicar a stack acima. Sobe uma vez (make deploy-github). O padrão é o
// começo do `sub` do token deste repositório, com os IDs do dono e do repositório; um fork passa o dele com
// -c githubSub=$(gh api repos/dono/nome/actions/oidc/customization/sub --jq .sub_claim_prefix)
const prefixoDoSub: string =
    app.node.tryGetContext('githubSub') ?? 'repo:Gabriel-Ferrari@54036147/copiloto-atendimento@1487646270';
new GithubStack(app, 'CopilotoGithub', { env, tags, prefixoDoSub });
