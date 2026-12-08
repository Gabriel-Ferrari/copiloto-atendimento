import * as fs from 'node:fs';
import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib/core';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as ec2 from 'aws-cdk-lib/aws-ec2';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
import * as cr from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { Api } from './api';

const BUILD_DO_FRONT = path.join(__dirname, '../../web/dist/web/browser');

export interface SiteProps {
    readonly api: Api;
}

/**
 * Um endereço HTTPS só, do CloudFront: o front (Angular, num bucket privado) e a API em /api/*.
 * Mesma origem para os dois, então nada de CORS; e o login do Google exige HTTPS.
 */
export class Site extends Construct {
    readonly distribuicao: cloudfront.Distribution;

    constructor(scope: Construct, id: string, props: SiteProps) {
        super(scope, id);

        if (!fs.existsSync(path.join(BUILD_DO_FRONT, 'index.html'))) {
            throw new Error('Falta o build do front: rode `cd web && npx ng build` antes do synth.');
        }

        // Privado: só o CloudFront lê, pelo Origin Access Control.
        const bucket = new s3.Bucket(this, 'Front', {
            blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
            enforceSSL: true,
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            autoDeleteObjects: true,
        });

        // VPC origin: o CloudFront entra na VPC e fala com o ALB interno, que não tem IP público. O ALB só escuta na
        // 80; o padrão (match-viewer) iria na 443, porque o visitante usa HTTPS. O trecho CloudFront → ALB não sai da
        // VPC. Mudar a origem depois exige uma nova (outro id): o CloudFront não altera VPC origin em uso.
        const origemDaApi = new cloudfront.VpcOrigin(this, 'OrigemDaApi', {
            endpoint: cloudfront.VpcOriginEndpoint.applicationLoadBalancer(props.api.servico.loadBalancer),
            protocolPolicy: cloudfront.OriginProtocolPolicy.HTTP_ONLY,
            httpPort: 80,
        });

        this.distribuicao = new cloudfront.Distribution(this, 'Distribuicao', {
            defaultRootObject: 'index.html',
            defaultBehavior: {
                origin: origins.S3BucketOrigin.withOriginAccessControl(bucket),
                viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            },
            additionalBehaviors: {
                '/api/*': {
                    origin: origins.VpcOrigin.withVpcOrigin(origemDaApi, {
                        // O SSE fica aberto enquanto o agente trabalha; 120 s é o máximo sem pedir aumento de cota.
                        readTimeout: cdk.Duration.seconds(120),
                    }),
                    viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
                    allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
                    compress: false, // compactar faria o CloudFront segurar os eventos do SSE
                    // Cada resposta é de um atendente e de um momento: nada em cache, e o token vai junto.
                    cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
                    originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
                },
            },
        });

        // O CloudFront entra na VPC pelo security group que ele mesmo cria junto com o VPC origin
        // (CloudFront-VPCOrigins-Service-SG); liberar a faixa de IPs da VPC não basta. Como esse grupo só existe
        // depois da origem, o id vem de uma consulta feita no deploy, e o ALB abre a porta 80 só para ele.
        const grupoDoCloudFront = new cr.AwsCustomResource(this, 'GrupoDoVpcOrigin', {
            onUpdate: {
                service: 'EC2',
                action: 'describeSecurityGroups',
                parameters: {
                    Filters: [
                        { Name: 'group-name', Values: ['CloudFront-VPCOrigins-Service-SG'] },
                        { Name: 'vpc-id', Values: [props.api.servico.cluster.vpc.vpcId] },
                    ],
                },
                physicalResourceId: cr.PhysicalResourceId.of('CloudFront-VPCOrigins-Service-SG'),
                outputPaths: ['SecurityGroups.0.GroupId'],
            },
            policy: cr.AwsCustomResourcePolicy.fromSdkCalls({ resources: cr.AwsCustomResourcePolicy.ANY_RESOURCE }),
            installLatestAwsSdk: false,
            logGroup: new logs.LogGroup(this, 'GrupoDoVpcOriginLogs', {
                retention: logs.RetentionDays.ONE_WEEK,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }),
        });
        grupoDoCloudFront.node.addDependency(origemDaApi);
        new ec2.CfnSecurityGroupIngress(this, 'AlbAbertoAoCloudFront', {
            groupId: props.api.servico.loadBalancer.connections.securityGroups[0].securityGroupId,
            ipProtocol: 'tcp',
            fromPort: 80,
            toPort: 80,
            sourceSecurityGroupId: grupoDoCloudFront.getResponseField('SecurityGroups.0.GroupId'),
            description: 'CloudFront (VPC origin)',
        });

        // Publica o build no bucket e limpa o cache do CloudFront a cada deploy.
        new s3deploy.BucketDeployment(this, 'Publicacao', {
            sources: [s3deploy.Source.asset(BUILD_DO_FRONT)],
            destinationBucket: bucket,
            distribution: this.distribuicao,
            distributionPaths: ['/*'],
            logGroup: new logs.LogGroup(this, 'PublicacaoLogs', {
                retention: logs.RetentionDays.ONE_WEEK,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            }),
        });
    }
}
