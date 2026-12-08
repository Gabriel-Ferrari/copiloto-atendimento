import * as fs from 'node:fs';
import * as path from 'node:path';
import * as cdk from 'aws-cdk-lib/core';
import * as cloudfront from 'aws-cdk-lib/aws-cloudfront';
import * as origins from 'aws-cdk-lib/aws-cloudfront-origins';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3deploy from 'aws-cdk-lib/aws-s3-deployment';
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

        this.distribuicao = new cloudfront.Distribution(this, 'Distribuicao', {
            defaultRootObject: 'index.html',
            defaultBehavior: {
                origin: origins.S3BucketOrigin.withOriginAccessControl(bucket),
                viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
            },
            additionalBehaviors: {
                '/api/*': {
                    // VPC origin: o CloudFront entra na VPC e fala com o ALB interno, que não tem IP público.
                    origin: origins.VpcOrigin.withApplicationLoadBalancer(props.api.servico.loadBalancer, {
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
