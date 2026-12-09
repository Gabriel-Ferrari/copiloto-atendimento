import * as cdk from 'aws-cdk-lib/core';

/**
 * As filas de modelos do Bedrock, do melhor para o pior: quando um falha (limite por minuto, alta demanda, saída fora
 * do formato), o próximo responde. As duas são medidas pelos evals, não escolhidas no olho (09/12/2026).
 *
 * Atendimento (`MODELO` e `MODELOS_RESERVA`; os padrões de config.py são os mesmos, e um teste confere): o fluxo
 * inteiro, em 8 conversas julgadas (evals/avaliar_modelos.py), e a triagem, em 64 casos (evals/avaliar_triagem.py).
 *   Mistral Large 3: 5 de 8 sem falha, triagem 62, 10 s por conversa;
 *   Nova Pro: 3 de 8, triagem 60, 4 s;
 *   GLM 5: 2 de 8, triagem 62, 14 s;
 *   GLM 4.7: 2 de 8, triagem 62, 10 s;
 *   DeepSeek v3.2: 1 de 8, triagem 62, 16 s;
 *   Nova 2 Lite: 1 de 8, triagem 59, 4 s.
 * Os que devolveram a saída estruturada vazia na triagem ficaram de fora.
 */
export const MODELOS_DO_ATENDIMENTO = [
    'mistral.mistral-large-3-675b-instruct',
    'us.amazon.nova-pro-v1:0',
    'zai.glm-5',
    'zai.glm-4.7',
    'deepseek.v3.2',
    'global.amazon.nova-2-lite-v1:0',
];

/**
 * O juiz da Lambda (`MODELO_JUIZ` e `RESERVAS_JUIZ`): casos sem erro nos 12 rotulados (evals/juiz_casos.jsonl), somados
 * em 3 rodadas. Ergo 1.0: 30 de 36, com o veredito certo em todos; GLM 5: 29; MiniMax M2.5: 24; Qwen3 235B: 22; GLM
 * 4.7: 21. O Ergo é de outra família que o principal do atendimento (o Mistral), para o juiz não favorecer o próprio
 * estilo.
 */
export const MODELOS_DO_JUIZ = [
    'global.amazon.ergo-1.0',
    'zai.glm-5',
    'minimax.minimax-m2.5',
    'qwen.qwen3-235b-a22b-2507-v1:0',
    'zai.glm-4.7',
];

/** Os embeddings da memória e da base (`modelo_embeddings` em config.py), na Região da stack. */
export const MODELO_EMBEDDINGS = 'amazon.titan-embed-text-v2:0';

/** Como a app nomeia um modelo do Bedrock (`init_chat_model`). */
export const doBedrock = (modelo: string): string => `bedrock_converse:${modelo}`;

/**
 * O que a IAM libera para chamar estes modelos. Sem prefixo, o modelo na Região da stack. Com perfil de inferência
 * (`us.`, `global.`), o perfil e o modelo base em qualquer Região, porque o perfil pode mandar o pedido para outra.
 */
export function arnsDosModelos(stack: cdk.Stack, modelos: string[]): string[] {
    return modelos.flatMap((modelo) => {
        const [prefixo, ...resto] = modelo.split('.');
        if (prefixo !== 'us' && prefixo !== 'global') {
            return [`arn:aws:bedrock:${stack.region}::foundation-model/${modelo}`];
        }
        return [
            `arn:aws:bedrock:${stack.region}:${stack.account}:inference-profile/${modelo}`,
            `arn:aws:bedrock:*::foundation-model/${resto.join('.')}`,
        ];
    });
}
