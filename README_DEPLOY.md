# Teo Vinil — Vercel + Gemini (Multimodal)

## Arquitetura
- `public/`: interface web com upload de 1 ou 2 prints (Top Artistas e/ou Top Álbuns), arrastar/soltar, `Ctrl+V` e compressão automática no navegador.
- `api/review.py`: função Python serverless que valida as imagens e envia o prompt multimodal à API Gemini pela Interactions API.
- `critic.py`: script de terminal que também aceita prints locais (`python critic.py --artists artistas.jpg --albums albuns.jpg`).
- Modelo padrão: `gemini-3.8-flash` (com fallback automático configurado em `GEMINI_MODELS`).

## 1. Criar a chave Gemini
1. Acesse https://aistudio.google.com/apikey.
2. Entre na sua conta Google e crie uma API key.
3. Copie a chave. Não a envie em conversas, não a coloque no frontend e não a publique no GitHub.

## 2. Configurar a Vercel
No projeto `teo-vinil`, abra **Settings → Environment Variables** e adicione:
- `GEMINI_API_KEY` = **obrigatória**. Sua chave do Google AI Studio.
- `GEMINI_MODEL` = `gemini-3.8-flash` (opcional; esse já é o padrão).

Não é mais necessário configurar `LASTFM_API_KEY` (pode removê-la da Vercel). Salve e faça um novo Deploy (Redeploy também funciona depois de salvar as variáveis).

## 3. Gratuidade e limites
A API Gemini oferece uma faixa gratuita para modelos elegíveis, sujeita a limites de requisições e tokens que podem variar por modelo, projeto e região. O serviço pode responder com erro 429 quando a cota for atingida. Não configure faturamento se a intenção é manter o projeto sem cobrança; nesse caso, ao atingir a cota, a geração ficará temporariamente indisponível até a renovação.

Consulte a página oficial de preços e limites: https://ai.google.dev/gemini-api/docs/pricing e https://ai.google.dev/gemini-api/docs/rate-limits.

## 4. Privacidade das imagens
Os prints são redimensionados no navegador antes do envio (para ficarem leves e dentro do limite da Vercel) e enviados diretamente à API do modelo de IA para gerar a review. Nenhuma imagem é gravada em disco ou banco de dados.

## 5. Erros 503 e 429 (como o site se protege)
A função `/api/review`:
1. tenta o mesmo modelo 2 vezes em erros temporários (429, 500, 502, 503, 504);
2. passa para o próximo modelo da lista `GEMINI_MODELS` (padrão: `gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite`);
3. se configurado, usa um provedor de reserva multimodal com API estilo OpenAI (`FALLBACK_BASE_URL`, `FALLBACK_API_KEY`, `FALLBACK_MODEL`);
4. se tudo falhar, devolve o prompt pronto e o site mostra o botão **Copy prompt**, para colar em qualquer chat junto com os prints.

Variáveis opcionais: `GEMINI_MODELS`, `FALLBACK_BASE_URL`, `FALLBACK_API_KEY`, `FALLBACK_MODEL` e `TIME_BUDGET` (segundos, padrão 54, abaixo do limite de 60 da função).
