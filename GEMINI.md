# GEMINI.md

Este ficheiro fornece mandatos fundamentais e contexto do projeto para o Gemini CLI ao trabalhar neste repositório.

## Visão Geral do Projeto
**AstroTools** é uma aplicação web Python Flask que fornece um conjunto de ferramentas para astrónomos amadores, incluindo autenticação, uma galeria de imagens com importação do Seestar, resolução astrométrica (plate-solving), cálculos de efemérides, um proxy para o Telescopius, diário de observações, planeador de sessão e funcionalidade de backup via rclone.

**Ambiente Alvo:** Este projeto foi especificamente desenhado para correr num **Raspberry Pi** com uma distribuição **Linux**. As considerações de desenvolvimento e implementação devem ter em conta as características de desempenho do Raspberry Pi (especialmente modelos com menos RAM) e a arquitetura ARM.

## Estado Atual
O projeto encontra-se na fase de **conclusão das funcionalidades core**. A interface está localizada (PT-PT/EN) e o dashboard fornece um resumo funcional do sistema. A **Revisão Técnica (Etapas 1–3)** foi concluída em 20/12/2026: carregamento correto do `.env` e validação efetiva da `SECRET_KEY`, migrações com um único head, administrador criado apenas por credenciais explícitas, API do Astrometry.net em HTTPS configurável, DOM seguro nos templates e dependências fixas em lockfiles. Em **22/12/2026** concluíram-se a **Segurança P0** — headers `Content-Security-Policy`/`Permissions-Policy` configuráveis e aplicados em todas as respostas (`tests/test_security_headers.py`), correção SEC-21 (`db.engine` em vez de `get_engine()` descontinuado em `migrations/env.py`) e reescrita dos testes de thread-safety para o `BackgroundJobService` com lock atómico persistente (`tests/test_thread_safety.py`) — e o **pipeline de backup em duas fases (E1–E6)**: Fase A de importação atómica com verificação SHA-256, Fase B com `rclone copy` verificado via `lsjson`, Fase C de purga local segura, CLI `scripts/backup-sync.py` e cartão de monitorização em `/backup`; o acionamento dos backups é manual (botões em `/backup`), sem agendador. A suite de testes conta com 919 testes (cobertura 99%; apenas ficam ramos defensivos inalcançáveis em `app/astrometry/services.py`, documentados em `docs/COBERTURA.md`). Em 24/12/2026: R2-4 (CSP sem `'unsafe-inline'` em style-src; atributos `style="..."` migrados para classes CSS), R2-5 (plate solving automático com concorrência limitada via `AUTO_SOLVE_MAX_WORKERS`; CLI `scripts/auto-solve-pending.py`), R2-6 (parser nativo MPC de cometas e asteroides em `app/ephemeris/mpc_parser.py`, sem pandas, com download lazy do MPCORB e órbitas keplerianas integradas no cálculo de efemérides; 19 testes em `tests/test_mpc_parser.py`), R2-7 (satélites além da ISS: página `/ephemeris/satellites` com o grupo `stations` da Celestrak e endpoint `/calculate_satellite`; 13 testes em `tests/test_satellites.py`), R4-3 (automação do diário: `app/observations/auto.py` cria observações a partir dos metadados da galeria após o solve automático, com dedup por alvo e janela temporal configurável; CLI `scripts/auto-observations.py`; 17 testes em `tests/test_auto_observations.py`) e a refatoração de Seeing/Transparência (módulo partilhado `app/weather/quality.py`: seeing com vento em altitude 120/180 m e vento do solo com peso reduzido; transparência com nuvens, visibilidade e dispersão ponto de orvalho; stubs duplicados eliminados; 14 testes em `tests/test_weather_quality.py` e 3 em `tests/test_tonight_service.py`) e a centralização da configuração (tabela `app_configs` renomeada para `system_settings` na migração `e5f6a7b8c9d0`, com preservação de dados; modelo `AppConfig` → `SystemSetting`). Em 25/12/2026: auditoria i18n de flash messages concluída — motor `flash_i18n()` em `app/utils.py` (payload `{"key", "vars", "fallback"}` com interpolação segura e tradução no cliente via `data-i18n-vars`), 58 flash convertidas em astrometry/observations/auth/backup/gallery/config e `validate_password_policy_items()` em `app/security.py` como fonte única da política de passwords; títulos de página (tab do navegador) traduzíveis via bloco `title_key` + `data-i18n` no `<title>` (18 chaves `page_title_*` nos 5 locales), validações fixas de `/config` traduzíveis via `_VALIDATION_MESSAGE_PT` + `_flash_validation_errors()` (17 chaves `config_*`) e painel do dashboard traduzível — veredicto "Esta Noite", razões e fases lunares como dicts `{text, key, vars}` via `i18n_reason()` em `app/utils.py`, tabela única `_MOON_PHASES` com `phase_key`, `label_key` nos veredictos, cartão de saúde com rótulo traduzível (corrige o `aria-label` vazio), 30 chaves `tonight_*`/`moon_phase_*`/`health_*` e `data-i18n-vars` em aspas simples na `base.html` (o filtro `tojson` escapa `'` mas não `"`, logo com aspas duplas o atributo partia). A auditoria i18n concluiu-se com os erros JSON traduzíveis (`error_key` nas rotas consumidas por JS + teste `test_error_keys_exist_in_all_locales`), o motor `t(key, vars)` com fallback string (telescopius.js), e os rótulos de seeing/transparência/estado meteorológico traduzíveis via `SEEING_KEYS`/`TRANSPARENCY_KEYS` em `app/weather/quality.py` (payloads com `seeing_key`/`transparency_key`/`status_key`, fallback PT para caches antigos, `.catch()` no `weather.js`) e acessibilidade `role="status" aria-live="polite"` nos contentores de resultados. No mesmo dia: limpeza de 20 chaves de tradução mortas (removidas dos 5 locales), checkbox "Lembrar-me" no login ligado à rota existente (`login_user(..., remember=...)`, teste `test_login_lembrar_me_autentica_sessao_nova`), confirmação traduzível no botão de backup (`data-confirm-i18n="backup_confirm"`) e teste de regressão que proíbe literais Jinja `{{ 'texto' }}` com texto visível. A limpeza de chaves ficou guardada por `test_no_unused_translation_keys` (falha se alguma chave do locale pt ficar sem consumidor em template, JS ou Python) e os campos de edição em lote da galeria ganharam `data-i18n-aria-label` com a guarda `test_accented_attributes_have_i18n_variant`; as datas dos cartões da galeria passaram a usar `localdt` (antes mostravam a data UTC) com a guarda `test_templates_nao_usam_strftime_direto`; os scripts de tradução no `<head>` usam `defer` (sem flash PT na primeira pintura; guarda `test_head_scripts_use_defer`).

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
