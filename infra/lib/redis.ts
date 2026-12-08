import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as elasticache from 'aws-cdk-lib/aws-elasticache';
import { Construct } from 'constructs';

export interface RedisProps {
    readonly vpc: ec2.IVpc;
}

/**
 * Por onde a resposta volta: o worker guarda (SET, por um dia) e publica (PUBLISH) no canal que a API assina.
 *
 * Um nó cache.t4g.micro com Valkey, sem modo cluster: o cliente comum do redis-py fala com ele, e o pub/sub
 * funciona como no Redis do docker compose. O ElastiCache Serverless foi a primeira escolha (cobra pelo que guarda),
 * mas a criação falhou nesta conta sem motivo registrado; o nó é o caminho mais comum e custa uns US$ 9 por mês.
 * shortcut: um nó numa zona só, sem réplica; uma réplica com failover automático resolve quando a demo precisar.
 */
export class Redis extends Construct {
    readonly cache: elasticache.CfnReplicationGroup;
    /** O nó do grupo, que é a dimensão das métricas no CloudWatch. */
    readonly no: string;
    /** Quem pode entrar: a API e o worker se liberam com `allowDefaultPortFrom`. */
    readonly conexoes: ec2.Connections;
    /** rediss://, com TLS: a conexão é cifrada mesmo dentro da VPC. */
    readonly url: string;

    constructor(scope: Construct, id: string, props: RedisProps) {
        super(scope, id);

        const grupo = new ec2.SecurityGroup(this, 'Acesso', {
            vpc: props.vpc,
            description: 'Redis do copiloto: so a API e o worker', // o EC2 não aceita acento aqui
            allowAllOutbound: false, // o Redis só responde; não abre conexão
        });
        this.conexoes = new ec2.Connections({ securityGroups: [grupo], defaultPort: ec2.Port.tcp(6379) });

        // Nas subnets sem rota para a internet, como o banco.
        const subnets = new elasticache.CfnSubnetGroup(this, 'Subnets', {
            description: 'Subnets isoladas do Redis do copiloto',
            subnetIds: props.vpc.selectSubnets({ subnetType: ec2.SubnetType.PRIVATE_ISOLATED }).subnetIds,
        });

        this.cache = new elasticache.CfnReplicationGroup(this, 'No', {
            replicationGroupId: 'copiloto-respostas', // nome fixo: fácil de achar no console
            replicationGroupDescription: 'Respostas dos workers do copiloto',
            engine: 'valkey',
            engineVersion: '8.0',
            cacheNodeType: 'cache.t4g.micro',
            numCacheClusters: 1,
            automaticFailoverEnabled: false,
            transitEncryptionEnabled: true,
            atRestEncryptionEnabled: true,
            cacheSubnetGroupName: subnets.ref,
            securityGroupIds: [grupo.securityGroupId],
        });

        this.no = 'copiloto-respostas-001';
        this.url = `rediss://${this.cache.attrPrimaryEndPointAddress}:${this.cache.attrPrimaryEndPointPort}`;
    }
}
