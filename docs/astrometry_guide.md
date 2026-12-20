# Guia de Configuração da API do Astrometry.net

O **Astrometry.net** é utilizado pelo AstroTools como solução remota de recurso (*fallback*). É acionado apenas quando o ASTAP local não conseguir resolver a imagem e existir uma ligação à Internet ativa.

---

## 1. Como Obter a Chave de API
1. Aceda ao portal [nova.astrometry.net](https://nova.astrometry.net).
2. Crie uma conta gratuita ou inicie sessão.
3. No menu superior ou página de perfil, clique em **My Account** / **API Key**.
4. Copie a sequência de caracteres da sua chave de API (ex: `vldbwyzpxabcdef123`).

---

## 2. Como Configurar na Aplicação AstroTools
Existem duas formas suportadas para configurar a chave de API:

### Opção A: Pela Interface Web (Recomendado por Utilizador)
1. Inicie sessão no AstroTools.
2. Aceda ao menu **Configurações** (`/config`).
3. Na secção **APIs & Integrações**, localize o campo **Astrometry.net API Key**.
4. Cole a sua chave de API no campo de texto e clique em **Guardar**.
5. A chave será guardada de forma **encriptada** na base de dados e passará a surgir com máscara de segurança (`vld********123`).

### Opção B: Globalmente através do Ficheiro `.env`
No ficheiro `.env` do servidor:
```env
ASTROMETRY_API_KEY=vldbwyzpxabcdef123
ASTROMETRY_URL=https://nova.astrometry.net/api/
```
> [!NOTE]
> A partir desta versão, todos os pedidos à API do Astrometry.net usam HTTPS e respeitam o valor de `ASTROMETRY_URL` (predefinição: `https://nova.astrometry.net/api/`). Pode indicar apenas o host (é adicionado `/api`) ou o URL completo da API; em produção, URLs `http://` são rejeitados para evitar a exposição da chave de API e das imagens em texto claro. Se tiver um `ASTROMETRY_URL` antigo no `.env`, atualize-o para `https://`.

---

## 3. Como Testar a Ligação
Na página de **Configurações**:
1. Clique no botão **Testar Ligação** junto ao campo da chave de API.
2. O sistema executará uma validação rápida e segura contra os servidores do Astrometry.net:
   - Se a chave for válida, surge a mensagem: `✔ Autenticação no Astrometry.net efetuada com sucesso.`
   - Se houver falha de rede ou chave incorreta, surge o detalhe sem expor o segredo.

---

## 4. Limitações e Resolução de Problemas
- **Dependência de Internet**: Se o Raspberry Pi estiver no campo sem acesso à Internet, o sistema não aciona o Astrometry.net, preservando a bateria e informando `SEM_INTERNET`.
- **Fila de Espera (Queue)**: O Astrometry.net é um serviço partilhado globalmente. Em horários de grande afluência, uma resolução pode demorar entre 30 segundos a alguns minutos.
- **Limite de Taxa (Rate Limits)**: Evite submeter dezenas de imagens em simultâneo para não atingir quotas da API pública.
