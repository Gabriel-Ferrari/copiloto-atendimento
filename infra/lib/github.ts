import * as cdk from 'aws-cdk-lib/core';
import * as iam from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';

/** O ambiente do GitHub que publica: só um job com `environment: producao` recebe a role. */
export const AMBIENTE_DO_GITHUB = 'producao';

const EMISSOR = 'token.actions.githubusercontent.com';
// as roles que o `cdk deploy` assume: ler a conta, subir os arquivos e a imagem e pedir o deploy ao CloudFormation
const ROLES_DO_CDK = ['deploy', 'file-publishing', 'image-publishing', 'lookup'];

export interface GithubStackProps extends cdk.StackProps {
    /**
     * O começo do `sub` que o GitHub põe no token deste repositório (`sub_claim_prefix`), com os IDs do dono e do
     * repositório: `repo:dono@id/nome@id`. Com os IDs, um repositório apagado e recriado com o mesmo nome por outra
     * pessoa não herda a role.
     */
    readonly prefixoDoSub: string;
}

/**
 * O que o GitHub Actions precisa para publicar sem chave da AWS guardada: o provedor OIDC do GitHub e uma role que
 * só um job do ambiente `producao` deste repositório assume, por no máximo uma hora. Sozinha, a role não pode nada:
 * só assume as roles do bootstrap do CDK, as mesmas que o `cdk deploy` local usa.
 *
 * Stack separada porque a role não publica a si mesma: sobe uma vez (`make deploy-github`), e o `destroy` do
 * copiloto não a apaga.
 */
export class GithubStack extends cdk.Stack {
    constructor(scope: Construct, id: string, props: GithubStackProps) {
        super(scope, id, props);

        // um por conta: o GitHub assina o token, e a AWS confere a assinatura pelo provedor
        const provedor = new iam.OidcProviderNative(this, 'Provedor', {
            url: `https://${EMISSOR}`,
            clientIds: ['sts.amazonaws.com'],
        });

        const role = new iam.Role(this, 'Publicacao', {
            description: `Deploy do copiloto pelo GitHub Actions (${props.prefixoDoSub}, ambiente ${AMBIENTE_DO_GITHUB})`,
            assumedBy: new iam.WebIdentityPrincipal(provedor.oidcProviderArn, {
                StringEquals: {
                    [`${EMISSOR}:aud`]: 'sts.amazonaws.com',
                    // sem o ambiente no `sub`, qualquer branch ou pull request do repositório assumiria a role
                    [`${EMISSOR}:sub`]: `${props.prefixoDoSub}:environment:${AMBIENTE_DO_GITHUB}`,
                },
            }),
            maxSessionDuration: cdk.Duration.hours(1),
        });

        const qualificador = cdk.DefaultStackSynthesizer.DEFAULT_QUALIFIER;
        role.addToPolicy(
            new iam.PolicyStatement({
                actions: ['sts:AssumeRole', 'sts:TagSession'],
                resources: ROLES_DO_CDK.map(
                    (nome) =>
                        `arn:${this.partition}:iam::${this.account}:role/cdk-${qualificador}-${nome}-role-${this.account}-${this.region}`,
                ),
            }),
        );

        new cdk.CfnOutput(this, 'RoleDePublicacao', {
            value: role.roleArn,
            description: 'Vai na variável AWS_ROLE_ARN do repositório no GitHub',
        });
    }
}
