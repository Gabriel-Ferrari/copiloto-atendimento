import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as elasticache from 'aws-cdk-lib/aws-elasticache';
import { Construct } from 'constructs';

export interface RedisProps {
    readonly vpc: ec2.IVpc;
}

/**
 * Por onde a resposta volta: o worker guarda (SET, por um dia) e publica (PUBLISH) no canal que a API assina.
 *
 * ElastiCache Serverless com Valkey, o mais barato que atende: cobra pelo que guarda, com mínimo de 100 MB
 * (uns US$ 6 por mês), contra uns US$ 9 de um nó cache.t4g.micro ligado o mês todo. Aceita PUBLISH e SUBSCRIBE
 * (não aceita os de padrão, como PSUBSCRIBE, que a app não usa), já vem em duas zonas e só fala TLS.
 */
export class Redis extends Construct {
    readonly cache: elasticache.CfnServerlessCache;
    /** Quem pode entrar: a API e o worker se liberam com `allowDefaultPortFrom`. */
    readonly conexoes: ec2.Connections;
    /** rediss://, com TLS: o Serverless não aceita conexão sem cifra. */
    readonly url: string;

    constructor(scope: Construct, id: string, props: RedisProps) {
        super(scope, id);

        const grupo = new ec2.SecurityGroup(this, 'Acesso', {
            vpc: props.vpc,
            description: 'Redis do copiloto: so a API e o worker', // o EC2 não aceita acento aqui
            allowAllOutbound: false, // o Redis só responde; não abre conexão
        });
        // Só a 6379 (o endpoint principal); a 6380 é a de leitura em réplica, que a app não usa.
        this.conexoes = new ec2.Connections({ securityGroups: [grupo], defaultPort: ec2.Port.tcp(6379) });

        this.cache = new elasticache.CfnServerlessCache(this, 'Valkey', {
            serverlessCacheName: 'copiloto',
            engine: 'valkey',
            majorEngineVersion: '8',
            connectionType: 'vpc', // o padrão, explícito: o Serverless também tem endpoint público
            // Nas subnets sem rota para a internet, como o banco.
            subnetIds: props.vpc.selectSubnets({ subnetType: ec2.SubnetType.PRIVATE_ISOLATED }).subnetIds,
            securityGroupIds: [grupo.securityGroupId],
            // Teto de custo: as respostas são pequenas e vencem em um dia. Passando disso, o Serverless descarta as
            // chaves com prazo mais antigas e segura os comandos, em vez de crescer e cobrar.
            cacheUsageLimits: {
                dataStorage: { maximum: 1, unit: 'GB' },
                ecpuPerSecond: { maximum: 1000 },
            },
        });

        this.url = `rediss://${this.cache.attrEndpointAddress}:${this.cache.attrEndpointPort}`;
    }
}
