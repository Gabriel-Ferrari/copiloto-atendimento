import * as cdk from 'aws-cdk-lib/core';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import { Construct } from 'constructs';
import { Acoes } from './acoes';
import { Api } from './api';
import { Auditoria } from './auditoria';
import { Banco } from './banco';
import { Filas } from './filas';
import { Painel } from './painel';
import { Redis } from './redis';
import { Site } from './site';
import { Worker } from './worker';

export interface CopilotoStackProps extends cdk.StackProps {
    readonly googleClientId?: string;
}

/**
 * O copiloto inteiro numa stack: tudo aqui cobra por hora (RDS, Fargate, ALB, ElastiCache), então
 * `npx cdk destroy Copiloto` apaga tudo de uma vez quando não estiver em uso.
 */
export class CopilotoStack extends cdk.Stack {
    constructor(scope: Construct, id: string, props: CopilotoStackProps) {
        super(scope, id, props);

        // Sem NAT Gateway (o item mais caro de uma VPC, cobrado por hora).
        // Pública: só as tarefas do Fargate, que saem para a internet (Bedrock, busca na web, Google) pelo IP público.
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
        const acoes = new Acoes(this, 'Acoes');
        // Os especialistas rodam no worker: o pedido vai pelo SNS até a fila do assunto e a resposta volta pelo Redis.
        // Com `-c filas=false`, eles rodam dentro da API, sem filas, Redis nem worker.
        const comFilas = this.node.tryGetContext('filas') !== 'false';
        const filas = comFilas ? new Filas(this, 'Filas') : undefined;
        const redis = comFilas ? new Redis(this, 'Redis', { vpc }) : undefined;
        const remoto = filas && redis ? { filas, redis } : undefined;
        const api = new Api(this, 'Api', { vpc, banco, acoes, remoto, googleClientId: props.googleClientId });
        const site = new Site(this, 'Site', { api });
        const worker =
            remoto && new Worker(this, 'Worker', { api, acoes, banco, filas: remoto.filas, redis: remoto.redis });
        const auditoria = new Auditoria(this, 'Auditoria', { api });
        const painel = new Painel(this, 'Painel', {
            api,
            banco,
            acoes,
            auditoria,
            remoto: remoto && worker && { ...remoto, worker },
        });

        new cdk.CfnOutput(this, 'Endereco', {
            value: `https://${site.distribuicao.distributionDomainName}`,
            description: 'O copiloto publicado. Com o login do Google, cadastre-o nas origens do OAuth Client.',
        });
        new cdk.CfnOutput(this, 'PainelUrl', {
            value: `https://${this.region}.console.aws.amazon.com/cloudwatch/home#dashboards/dashboard/${painel.painel.dashboardName}`,
        });
        new cdk.CfnOutput(this, 'Barramento', {
            value: auditoria.barramento.eventBusName,
            description: 'Os eventos de auditoria. Com EVENTOS_BARRAMENTO no .env, a API local publica aqui também.',
        });
        new cdk.CfnOutput(this, 'Trilha', {
            value: auditoria.tabela.tableName,
            description: 'A trilha de auditoria, por atendimento (DynamoDB).',
        });
    }
}
