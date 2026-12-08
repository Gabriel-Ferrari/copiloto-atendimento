import * as cdk from 'aws-cdk-lib/core';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';
import { Api } from './api';
import { Banco } from './banco';
import { Painel } from './painel';
import { Site } from './site';

export interface CopilotoStackProps extends cdk.StackProps {
    readonly googleClientId?: string;
}

/**
 * O copiloto inteiro numa stack: tudo aqui cobra por hora (RDS, Fargate, ALB), então
 * `npx cdk destroy Copiloto` apaga tudo de uma vez quando não estiver em uso.
 */
export class CopilotoStack extends cdk.Stack {
    constructor(scope: Construct, id: string, props: CopilotoStackProps) {
        super(scope, id, props);

        // Sem NAT Gateway (o item mais caro de uma VPC, cobrado por hora).
        // Pública: só as tarefas do Fargate, que saem para a internet (Bedrock, Gemini, Google) pelo IP público.
        // Privada, sem rota para a internet: o banco e o load balancer, que só o CloudFront alcança.
        const vpc = new ec2.Vpc(this, 'Vpc', {
            maxAzs: 2, // o ALB e o RDS exigem duas zonas de disponibilidade
            natGateways: 0,
            subnetConfiguration: [
                { name: 'publica', subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 },
                { name: 'privada', subnetType: ec2.SubnetType.PRIVATE_ISOLATED, cidrMask: 24 },
            ],
        });

        const banco = new Banco(this, 'Banco', { vpc });
        const api = new Api(this, 'Api', { vpc, banco, googleClientId: props.googleClientId });
        const site = new Site(this, 'Site', { api });
        const painel = new Painel(this, 'Painel', { api, banco });

        new cdk.CfnOutput(this, 'Endereco', {
            value: `https://${site.distribuicao.distributionDomainName}`,
            description: 'O copiloto publicado. Com o login do Google, cadastre-o nas origens do OAuth Client.',
        });
        new cdk.CfnOutput(this, 'PainelUrl', {
            value: `https://${this.region}.console.aws.amazon.com/cloudwatch/home#dashboards/dashboard/${painel.painel.dashboardName}`,
        });
    }
}
