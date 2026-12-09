import * as cdk from 'aws-cdk-lib/core';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Construct } from 'constructs';
import { SEGREDO_CHAVES } from './api';

/** Prefixo do domínio da página de login (`<prefixo>.auth.<região>.amazoncognito.com`); único na Região. */
export const PREFIXO_DO_DOMINIO = 'copiloto-atendimento';

export interface LoginProps {
    /** O OAuth Client do Google ("Aplicativo da Web"). O segredo dele fica em `GOOGLE_CLIENT_SECRET`, no segredo das chaves. */
    readonly googleClientId: string;
    /** Para onde o Cognito volta depois do login e da saída: o site publicado e o front local. */
    readonly enderecos: string[];
}

/**
 * O login dos atendentes: um user pool do Cognito com o Google federado. Ninguém cria conta nem senha aqui; quem
 * entra pelo Google vira usuário do pool na primeira vez. O front usa o authorization code com PKCE, sem segredo, e a
 * API confere o token de identidade que o pool assina.
 */
export class Login extends Construct {
    readonly pool: cognito.UserPool;
    readonly cliente: cognito.UserPoolClient;
    readonly dominio: cognito.UserPoolDomain;

    constructor(scope: Construct, id: string, props: LoginProps) {
        super(scope, id);

        this.pool = new cognito.UserPool(this, 'Atendentes', {
            featurePlan: cognito.FeaturePlan.LITE, // até 10 mil usuários ativos por mês sem custo
            selfSignUpEnabled: false, // só pelo Google
            signInAliases: { email: true },
            accountRecovery: cognito.AccountRecovery.NONE, // não há senha para recuperar
            removalPolicy: cdk.RemovalPolicy.DESTROY, // os atendimentos ficam no Postgres, pelo ID do Google
        });

        const google = new cognito.UserPoolIdentityProviderGoogle(this, 'Google', {
            userPool: this.pool,
            clientId: props.googleClientId,
            // referência dinâmica: o CloudFormation lê o segredo no deploy, e o valor não entra no template
            clientSecretValue: cdk.SecretValue.secretsManager(SEGREDO_CHAVES, { jsonField: 'GOOGLE_CLIENT_SECRET' }),
            scopes: ['openid', 'email', 'profile'],
            attributeMapping: {
                email: cognito.ProviderAttribute.GOOGLE_EMAIL,
                fullname: cognito.ProviderAttribute.GOOGLE_NAME,
            },
        });

        this.dominio = this.pool.addDomain('Dominio', { cognitoDomain: { domainPrefix: PREFIXO_DO_DOMINIO } });

        this.cliente = this.pool.addClient('Front', {
            generateSecret: false, // app no navegador: o PKCE prova que quem troca o código é quem pediu
            authFlows: {}, // nada de usuário e senha pela API do Cognito
            oAuth: {
                flows: { authorizationCodeGrant: true },
                scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
                callbackUrls: props.enderecos,
                logoutUrls: props.enderecos,
            },
            supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.GOOGLE],
            idTokenValidity: cdk.Duration.hours(1),
            accessTokenValidity: cdk.Duration.hours(1),
            refreshTokenValidity: cdk.Duration.days(1), // o front não usa: ao vencer, o atendente entra de novo
            preventUserExistenceErrors: true,
        });
        this.cliente.node.addDependency(google); // o app só aceita o Google depois que ele existe no pool
    }

    /** `https://<prefixo>.auth.<região>.amazoncognito.com`, onde ficam o login, a troca do código e a saída. */
    get url(): string {
        return this.dominio.baseUrl();
    }
}
