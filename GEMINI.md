# GEMINI.md

Este ficheiro fornece mandatos fundamentais e contexto do projeto para o Gemini CLI ao trabalhar neste repositório.

## Visão Geral do Projeto
**AstroTools** é uma aplicação web Python Flask que fornece um conjunto de ferramentas para astrónomos amadores, incluindo autenticação, uma galeria de imagens com importação do Seestar, resolução astrométrica (plate-solving), cálculos de efemérides, um proxy para o Telescopius, diário de observações, planeador de sessão e funcionalidade de backup via rclone.

**Ambiente Alvo:** Este projeto foi especificamente desenhado para correr num **Raspberry Pi** com uma distribuição **Linux**. As considerações de desenvolvimento e implementação devem ter em conta as características de desempenho do Raspberry Pi (especialmente modelos com menos RAM) e a arquitetura ARM.

## Estado Atual
O projeto encontra-se na fase de **conclusão das funcionalidades core**. A interface está localizada (PT-PT/EN) e o dashboard fornece um resumo funcional do sistema. A **Revisão Técnica (Etapas 1–3)** foi concluída em 20/12/2026: carregamento correto do `.env` e validação efetiva da `SECRET_KEY`, migrações com um único head, administrador criado apenas por credenciais explícitas, API do Astrometry.net em HTTPS configurável, DOM seguro nos templates e dependências fixas em lockfiles. Em **22/12/2026** concluíram-se a **Segurança P0** — headers `Content-Security-Policy`/`Permissions-Policy` configuráveis e aplicados em todas as respostas (`tests/test_security_headers.py`), correção SEC-21 (`db.engine` em vez de `get_engine()` descontinuado em `migrations/env.py`) e reescrita dos testes de thread-safety para o `BackgroundJobService` com lock atómico persistente (`tests/test_thread_safety.py`) — e o **pipeline de backup em duas fases (E1–E6)**: Fase A de importação atómica com verificação SHA-256, Fase B com `rclone copy` verificado via `lsjson`, Fase C de purga local segura, CLI `scripts/backup-sync.py` e cartão de monitorização em `/backup`; o acionamento dos backups é manual (botões em `/backup`), sem agendador. Em **23/12/2026** adicionou-se a **importação WiFi do Seestar** (`app/seestar_wifi.py`): cliente JSON-RPC (porta 4700) com handshake RSA e sessão AES-128-GCM, download HTTP (porta 80), pré-filtro por nome antes do download, staging atómico com dedupe por conteúdo na ingestão, tarefa `run_seestar_wifi_task` com plate solve automático (`tests/test_seestar_wifi.py`); o endereço do telescópio configura-se em `SEESTAR_HOST` (formulário global, lido dinamicamente da tabela `system_settings`) e a chave PEM privada é fornecida pelo utilizador via `SEESTAR_KEY_PATH` ou autodetecção (`seestar.pem` no cwd → `~/.seestarpy/seestar.pem`). O CI passou a incluir um **job de validação em runner Windows** (`validacao-windows`) com lockfiles universais compilados com `uv pip compile --universal`; o código deve evitar ramificações constantes de plataforma (ex.: `os.name == "nt"`) que o pyrefly reduz a inalcançáveis. A suite de testes conta com 919 testes (cobertura 99%; apenas ficam ramos defensivos inalcançáveis em `app/astrometry/services.py`, documentados em `docs/COBERTURA.md`). Em **24/12/2026** concluíram-se a **R2-4** (todos os atributos `style="..."` migrados para classes CSS em `app/static/css/pico.custom.css`; CSP sem `'unsafe-inline'` nem em `script-src` nem em `style-src`; guardas em `tests/test_no_inline_handlers.py` e `tests/test_security_headers.py`) e a **R2-5** (plate solving automático com pool limitado por `AUTO_SOLVE_MAX_WORKERS`, predefinição 2 — a versão anterior criava uma thread por imagem e bloqueou o Raspberry Pi; ingestão WiFi sem limite artificial; CLI `scripts/auto-solve-pending.py` para resolver backlog). No mesmo dia concluiu-se a **R2-6**: parser nativo de elementos orbitais MPC em `app/ephemeris/mpc_parser.py` (sem pandas) para `CometEls.txt` (cometas) e `MPCORB.DAT.gz` (asteroides, ~91 MB, download lazy e atómico), com epoch empacotado, matching de designações com fronteira de token e órbitas keplerianas heliocêntricas (NAIF 10) integradas no cálculo de efemérides (`get_mpc_body`/`get_mpc_minor_planet` em `service.py`); 19 testes em `tests/test_mpc_parser.py` com linhas reais do MPC e placeholder i18n no campo de alvo da efemérides. Concluiu-se também a **R2-7** (satélites além da ISS): página `/ephemeris/satellites` com os satélites do grupo `stations` da Celestrak, endpoint `/calculate_satellite`, `list_satellites`/`get_satellite` em `service.py` (cache TLE de 12 h), 13 testes em `tests/test_satellites.py`. A **R4-3** completou a automação do diário: `app/observations/auto.py` cria observações a partir dos metadados da galeria após o solve automático (`solve_pipeline_background`), com deduplicação por alvo e janela temporal (`AUTO_OBSERVATION_DEDUP_HOURS`, predefinição 6 h), flag `AUTO_OBSERVATIONS` e CLI `scripts/auto-observations.py`; 17 testes em `tests/test_auto_observations.py`. A dívida técnica de **Seeing/Transparência** ficou resolvida com o módulo partilhado `app/weather/quality.py`: seeing baseado em vento em altitude (120/180 m, proxy da corrente de jacto) e vento ao nível do solo com peso reduzido; transparência combinando nuvens, visibilidade horizontal (antes pedida à API mas inutilizada) e dispersão ponto de orvalho; os stubs duplicados em `app/weather/routes.py` e `app/tonight/service.py` foram eliminados, com degradação graciosa para caches antigos; 14 testes em `tests/test_weather_quality.py` e 3 em `tests/test_tonight_service.py`. Ficou também concluída a centralização da configuração: a tabela `app_configs` foi renomeada para `system_settings` (migração `e5f6a7b8c9d0`, rename com preservação de dados; modelo `AppConfig` → `SystemSetting`), mantendo o `.env` apenas para configuração estática/segredos e a página `/config` para as chaves de runtime. Em **25/12/2026** concluiu-se a **auditoria i18n de flash messages**: motor `flash_i18n()` em `app/utils.py` (payload `{"key", "vars", "fallback"` na sessão, com interpolação segura de `{nome}` na fallback e tradução no cliente via `data-i18n-vars`; `base.html` renderiza a fallback PT visível sem JS), 58 flash convertidas nos módulos astrometry/observations/auth/backup/gallery/config e `validate_password_policy_items()` em `app/security.py` como fonte única das violações da política de passwords (chave i18n + variáveis, com `validate_password_policy()`/`password_policy_message()` a derivar as strings PT). Mensagens dinâmicas (`str(exc)` e listas de validação de caminhos/coordenadas) mantêm-se em PT por desenho. Os títulos de página (tab do navegador) passaram a ser traduzíveis: bloco `title_key` em cada template + `data-i18n` no `<title>` da `base.html`, com 18 chaves `page_title_*` nos 5 locales. A auditoria i18n continuou no mesmo dia: as validações fixas de `/config` (catálogo, coordenadas, fuso IANA, host Seestar) tornaram-se traduzíveis via `_VALIDATION_MESSAGE_PT` + `_flash_validation_errors()` em `app/config/routes.py` (17 chaves `config_*`; as mensagens de validação de caminhos mantêm-se em PT por terem rótulos fornecidos pelo chamador), e o painel do dashboard passou a ter veredicto "Esta Noite", razões e fases lunares traduzíveis — razões como dicts `{text, key, vars}` via `i18n_reason()` em `app/utils.py`, tabela única `_MOON_PHASES` com `phase_key`, `label_key` nos veredictos, cartão de saúde com rótulo traduzível (corrige o `aria-label` vazio) e 30 chaves `tonight_*`/`moon_phase_*`/`health_*` nos 5 locales; a `base.html` passou a usar aspas simples em `data-i18n-vars` (o filtro `tojson` escapa `'` mas não `"`, logo com aspas duplas o atributo partia e as flashes com variáveis ficavam por traduzir). A auditoria i18n concluiu-se com os **erros JSON traduzíveis**: as rotas que devolvem `{"error": ...}` para consumo por JS passaram a incluir `error_key` (meteorologia, `/planner/chart`, `/ephemeris/calculate_iss` e `/calculate_satellite`, `/config/test-astrometry`), com os clientes JS a traduzirem a chave quando disponível e o teste `test_error_keys_exist_in_all_locales` a varrer todos os `error_key` em `app/*.py`; os endpoints sem consumidor no frontend (estado/ação Seestar em `/backup`, teste de chave) mantêm-se em PT. O motor `t(key, vars)` em `app/static/js/i18n.js` passou a aceitar um **fallback string** como segundo argumento (telescopius.js já o usava, era código morto). Os **rótulos de seeing/transparência e o estado meteorológico** tornaram-se traduzíveis: `app/weather/quality.py` ganhou as tabelas `SEEING_KEYS`/`TRANSPARENCY_KEYS` (rótulo PT → chave i18n), os payloads de `weather/routes.py` e `tonight/service.py` emitem `seeing_key`/`transparency_key` (e o resumo meteorológico `status_key`, 4 estados), a interface traduz a chave mantendo o rótulo PT como fallback (caches antigos sem chave degradam graciosamente), `weather.js` traduz as células e ganhou `.catch()` para falhas de rede, e o teste `test_quality_label_keys_exist_in_all_locales` garante as 6 chaves. Em matéria de acessibilidade, os contentores de resultados dinâmicos (ISS, satélites, efemérides, teste de chave, loading do weather) receberam `role="status" aria-live="polite"`. Testes de regressão: chaves `t("literal")` dos JS, cache antigo do dashboard sem as chaves i18n, asserções reforçadas em `test_weather`/`test_tonight_service`/`test_dashboard`, e `test_no_jinja_string_literals_with_visible_text` que proíbe literais Jinja `{{ 'texto' }}` com texto visível (ficavam invisíveis ao scanner HTML e saíam em PT a todos os idiomas). No mesmo dia: limpeza de 20 chaves de tradução mortas (removidas dos 5 locales — designs antigos como `weather_clear`/`obs_target`/`dash_upload_image`), o checkbox "Lembrar-me" no login passou a existir no template (a rota `login_user(..., remember=...)` já o suportava) com teste de regressão, e o botão de backup ganhou confirmação traduzível (`data-confirm-i18n="backup_confirm"`, chave já existente). A limpeza ficou guardada por `test_no_unused_translation_keys`, que falha se alguma chave definida no locale pt ficar sem consumidor (template, `t()` em JS ou constante Python). No mesmo dia, os três campos de edição em lote da galeria ganharam `data-i18n-aria-label` (aria-labels em PT ficavam em PT em qualquer idioma) e a guarda `test_accented_attributes_have_i18n_variant` proíbe atributos placeholder/aria-label/title/alt com acentuação PT sem variante i18n. As datas dos cartões da galeria passaram a usar o filtro `localdt` (antes mostravam a data UTC em vez da local do utilizador), com a guarda `test_templates_nao_usam_strftime_direto` a proibir `strftime` direto nos templates. Os scripts de tradução no `<head>` passaram a `defer` (a página deixava de pintar em PT antes da primeira pintura; guarda `test_head_scripts_use_defer`). Em **26/12/2026** a infraestrutura de backup migrou do Google Drive (remoto `gd-drive` eliminado do rclone em VM e RPi) para dois destinos verificados: partilha CIFS `//192.168.88.1/disco` montada em `/mnt/disco` (fstab com `_netdev,nofail`, credenciais em `~/.smb-astrotools.cred` modo 600) e **Proton Drive** via backend nativo `protondrive` do rclone (exige rclone ≥ 1.64; a versão de sistema era 1.60 e foi atualizada com o instalador oficial; a password fica obscurecida no `rclone.conf` com modo 600). O destino do backup de produção é `proton:AstroTools/gallery`, lido dinamicamente de `system_settings` (sem reinício); o texto do cartão da pipeline nos 5 locales, no template e na documentação deixou de mencionar OneDrive e passou a "Cloud". As capturas de ecrã da documentação (41 ficheiros, tema escuro + PT, 1280×800) foram recriadas contra a app do RPi com o estado Proton; o cartão de pipeline mostra o remote configurado e a sessão de cópia em curso. O **backup completo para o Proton ficou concluído no mesmo dia**: as 2195 imagens da galeria foram todas verificadas no remoto (`backup_status=1`, sessão `completed` via `scripts/backup-sync.py sync`). As falhas intermédias deviam-se a *drafts* órfãos deixados por uploads interrompidos no Proton Drive (o servidor respondia 422 Code=2500 "already exists" mesmo sem o ficheiro aparecer no listing — bug conhecido `rclone/rclone#9132`); a correção em `app/backup/sync.py` faz com que `build_rclone_copy_command()` acrescente `--protondrive-replace-existing-draft=true` **apenas quando o remoto é Proton** (outros backends, como CIFS, rejeitam flags desconhecidas), com teste de regressão `test_rclone_command_adds_draft_flag_only_for_proton`. O `docs/BACKUP_GUIDE.md` ganhou a secção "Drafts órfãos no Proton Drive" com o procedimento de recuperação manual. A suite de testes subiu para ~1170 testes (cobertura mantida em 99%). No mesmo dia ficou também formalizado o registo de ficheiros já presentes na pasta da galeria (cenário: cópias manuais de discos externos/recuperações de backup que ficavam invisíveis na galeria e fora do pipeline de backup): módulo `app/gallery/register.py` com deduplicação sha256, extração de metadados FITS/EXIF e commit parcial a cada 10 registos, CLI `scripts/register-gallery.py` (`--dry-run`, `--solve` para enfileirar plate solving automático; ignora `thumbs/`, `.ini`, `.wcs` e `*.part`) e 9 testes em `tests/test_register_gallery.py`; secção correspondente no README. No mesmo dia ficou também concluído o **histórico de sessões de backup**: `list_sessions()` paginado em `app/backup/sync.py` (filtro opcional por estado — `running`/`completed`/`partial`/`failed`/`timeout`) e tabela na página `/backup` com data/hora local (`localdt`), origem (interface/CLI/timer) e ficheiros copiados/verificados/total; estados e origens traduzíveis nos 5 locales (7 testes em `tests/test_backup_sessions_ui.py`). Completou ainda a **consistência disco↔BD da galeria**: `check_gallery_consistency()` em `app/gallery/register.py` (ficheiros no disco sem registo e registos sem ficheiro, listas truncadas a 200 itens com totais completos) com página admin `/gallery/consistency` e registo POST explícito que reusa `register_existing_images` (8 testes em `tests/test_gallery_consistency.py`). A suite de testes subiu para 1194.

## Arquitetura e Stack Tecnológica
- **Framework:** Flask (padrão Application Factory em `create_app()`).
- **Base de Dados:** SQLAlchemy com Flask-Migrate. SQLite.
- **Autenticação:** Flask-Login.
- **Frontend:** Templates Jinja2, Pico.css, Vanilla JS para i18n.
- **Integrações Externas:**
  - **Astrometria:** ASTAP (local) e API do `nova.astrometry.net`.
  - **Cálculos:** Biblioteca `skyfield`.
  - **Backup:** `rclone`.
  - **Telescopius:** Proxy para evitar CORS.

## Mandatos e Convenções de Desenvolvimento
- **Comentários:** Devem ser sempre em **Português Europeu (PT-PT)**.
- **Configuração:** O `.env` é carregado antes de importar `config.py`; em produção a `SECRET_KEY` efetiva de `app.config` é validada em `ProductionConfig.init_app`. Não criar utilizadores ou palavras-passe predefinidas em scripts; o administrador inicial usa `ADMIN_USERNAME`/`ADMIN_PASSWORD`/`ADMIN_EMAIL` através de `scripts/init-db.py --create-admin` e só é atualizado com `--update-admin` explícito. Em produção, `ASTROMETRY_URL` tem de usar HTTPS.
- **Base de Dados:** Aplicar sempre `flask db upgrade`; existe uma migração de convergência de heads (`9f4b2c7d1e0a`). `scripts/init-db.py` já não usa `db.create_all()` e falha se o esquema não estiver migrado.
- **Gunicorn:** O valor predefinido é `WORKERS=1`, mas os locks de tarefas em segundo plano são agora persistidos em SQLite (`background_jobs` via `BackgroundJobService`), permitindo aumentar `WORKERS=2..4` quando necessário.
- **Astrometria remota:** Usar sempre HTTPS e `ASTROMETRY_URL` configurável através de `get_astrometry_base_url()` em `app/astrometry/services.py`; nunca codificar URLs `http://` da API.
- **Frontend seguro:** Evitar `innerHTML`/`insertAdjacentHTML` com dados externos; construir DOM com `textContent`/`createElement`.
- **Headers de segurança:** `set_security_headers()` em `app/__init__.py` aplica `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, HSTS (em HTTPS) e, quando definidas, `Content-Security-Policy` e `Permissions-Policy` (configuráveis via `CONTENT_SECURITY_POLICY`/`PERMISSIONS_POLICY` no `.env`). Desde a R2-4 (24/12/2026) a CSP não inclui `'unsafe-inline'` em `script-src` nem em `style-src` — todos os atributos `style="..."` foram migrados para classes CSS em `app/static/css/pico.custom.css` (guardas de regressão: `tests/test_no_inline_handlers.py` e `tests/test_security_headers.py`).
- **Traduções:** Novas funcionalidades devem incluir chaves em `app/static/js/translations.js` para PT e EN.
- **UI:** Usar componentes semânticos do Pico.css. Botões que executam ações lentas devem ser marcados com `aria-busy` — desde a R2-2 (23/12/2026) isso é feito automaticamente por `app/static/js/forms.js` (delegação de submit), sem handlers inline nos templates.
- **Modelos:** Relações devem ser explícitas (ex: Imagens ligadas a Observações).
- **Cálculos Skyfield:** Quando utilizar o ficheiro de efemérides local `de440.bsp` para obter a posição de planetas, mapear os alvos para os seus respetivos baricentros (ex: `'mars barycenter'`, `'jupiter barycenter'`, `'venus barycenter'`), uma vez que os nomes simples dos planetas não constam desse kernel.

## Estrutura da Base de Dados
A base de dados utiliza **SQLite** gerido pelo **SQLAlchemy**. Abaixo descreve-se a estrutura das tabelas principais:

### 1. `users` (Utilizadores)
Armazena as informações de autenticação e preferências.
- `id`: Identificador único (Primary Key).
- `username`: Nome de utilizador único.
- `email`: Endereço de correio eletrónico.
- `password_hash`: Palavra-passe encriptada.
- `astrometry_api_key`: Chave API encriptada para serviços de resolução astrométrica.
- `telescopius_base_url`: URL base personalizada para o proxy.

### 2. `gallery_images` (Imagens da Galeria)
Regista todas as astrofotografias importadas ou carregadas.
- `id`: Identificador único.
- `filename`: Nome original do ficheiro.
- `title`: Título atribuído pelo utilizador.
- `description`: Notas sobre a captura.
- `filepath`: Caminho no sistema de ficheiros (Raspberry Pi).
- `ra` / `dec`: Coordenadas celestes após resolução astrométrica.
- `plate_solved`: Booleano, indica se a imagem foi resolvida.
- `observation_id`: Foreign Key para a tabela `observations`.
- `backup_status`: Booleano, indica sucesso da sincronização via rclone.

### 3. `observations` (Diário de Observações)
Regista sessões de observação no diário.
- `id`: Identificador único.
- `target`: Nome do objeto alvo.
- `notes`: Observações detalhadas da sessão.
- `observed_at`: Data e hora da observação.
- `ra` / `dec`: Coordenadas do alvo.
- `user_id`: Foreign Key para o `users` (autor).
- `images`: Relação (One-to-Many) com `gallery_images`.

### 4. `plate_solve_attempts` (Histórico e Auditoria de Plate Solving)
Regista todas as tentativas de resolução astrométrica (ASTAP e Astrometry.net) para auditoria e diagnóstico.
- `id`: Identificador único (Primary Key).
- `image_id`: Foreign Key opcional para `gallery_images` (ON DELETE SET NULL).
- `observation_id`: Foreign Key opcional para `observations` (ON DELETE SET NULL).
- `user_id`: Foreign Key opcional para `users` (ON DELETE SET NULL).
- `image_path` / `filename`: Metadados do ficheiro de imagem.
- `method`: `ASTAP` ou `ASTROMETRY_NET`.
- `attempt_order`: Ordem sequencial (1 = ASTAP, 2 = Astrometry.net).
- `status`: Estado semântico (`SUCESSO`, `FALHOU`, `TIMEOUT`, `SEM_INTERNET`, `ASTAP_INDISPONIVEL`, `API_NAO_CONFIGURADA`, `FALHA_AUTENTICACAO`, etc.).
- `message` / `error_detail`: Mensagem de utilizador e detalhe técnico (sem segredos).
- `started_at` / `finished_at` / `duration_ms`: Métricas temporais.
- `ra` / `dec`: Coordenadas celestes normalizadas em graus decimais.
- `scale_arcsec_per_pixel` / `orientation_deg` / `fov_width_deg` / `fov_height_deg`: Metadados astronómicos extraídos.
- `wcs_file` / `result_metadata`: Ficheiro WCS e dados estruturados adicionais em JSON.

---
## Plano de Implementação (Estado do Projeto)

### 2. Frontend e Localização
- [x] Sistema de i18n funcional no lado do cliente.
- [x] Estilização de alertas (Flash Messages) integrada com Pico.css.
- [x] Refatoração do Dashboard para estado "5 Estrelas" (Resumo funcional).
- [x] Termos de sessão: "Iniciar Sessão" e "Terminar Sessão".

### 3. Módulos e Integrações
- [x] Proxy Telescopius funcional.
- [x] Diário de Observações (Módulo 1).
- [x] Planeador de Sessão (Módulo 2).
- [x] Página de detalhes da imagem com edição e eliminação.
- [x] **Sistema Avançado de Plate Solving:** ASTAP prioritário, fallback Astrometry.net sob conectividade e chave cifrada, auditoria completa (`plate_solve_attempts`), mascaramento de chave e documentação em PT-PT.

### 4. Próximos Passos
- [x] **Módulo de Meteorologia:** Previsões específicas para astronomia via Open-Meteo.
- [x] **Gráficos de visibilidade no Planeador:** Gráfico de altitude dinâmica via Chart.js.
- [x] **Módulo de Efemérides:** Implementar o blueprint e rotas em `app/ephemeris/routes.py` que estão em falta e impedem o arranque da aplicação.
- [x] **Integração de Coordenadas ASTAP:** Extrair dados do ficheiro `.wcs` para atualizar `image.ra` e `image.dec` na base de dados após o solve.
- [x] **Controlo Remoto do Seestar S50:** Substituir os stubs em `app/seestar.py` por lógica real do protocolo REST/Alpaca e integrar com a interface.
- [x] **Localização Dinâmica no Planeador:** Corrigir as coordenadas de latitude/longitude hardcoded no planeador de sessões para utilizar o `LocationService`.
- [x] Melhorar a UI da Galeria (filtros, paginação) — Filtros avançados e paginação unificada implementados.
- [x] Integração avançada entre Observações e Imagens.

Trabalho de equipa. 🚀
