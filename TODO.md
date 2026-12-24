# TODO List - AstroTools

## ✅ Revisão Técnica — Etapa 1 (Quick Wins) — concluída em 20/12/2026
- [x] **C-01:** `load_dotenv()` executado antes de importar `config.py`; `SECRET_KEY` efetiva reavaliada em `create_app()` e validada em `ProductionConfig.init_app` (teste de regressão adicionado).
- [x] **C-02:** Migração de merge Alembic `9f4b2c7d1e0a` converge os dois heads; `setup.sh` e `setup.ps1` aplicam `flask db upgrade` sem fallback silencioso; `scripts/init-db.py` deixou de usar `db.create_all()`.
- [x] **C-03:** Removido o utilizador fixo `xx2/xx2`; `seed_db.py` cria administrador apenas com `ADMIN_USERNAME`/`ADMIN_PASSWORD`/`ADMIN_EMAIL` explícitos (`--create-admin`), com validação de palavra-passe e atualização apenas com `--update-admin`.
- [x] **A-01:** API do Astrometry.net passou a HTTPS; `ASTROMETRY_URL` é respeitado em `AstrometrySettingsService`, `AstrometryNetPlateSolver` e `solve_online`, normalizado com `/api` e rejeitando HTTP em produção; `.env.example` e documentação atualizados.
- [x] **A-03 (mitigação):** Gunicorn com `WORKERS=1` por defeito enquanto o estado de tarefas estiver em memória.
- [x] **A-06 (mitigação):** `rclone copy` em vez de `sync`, timeouts nos subprocessos e `sudo -n` em `mount`/`umount`; desmontagem USB garantida em `finally`; documentado no guia de backup.
- [x] **M-03 (parcial):** `MAX_CONTENT_LENGTH` configurável (32 MiB por defeito) e resposta 413 semântica.
- [x] **M-13 (parcial):** Dependências diretas fixadas e lockfiles completos com versões e hashes SHA-256 (`requirements.lock`, `requirements-dev.lock` incluindo runtime); setup e README atualizados.
- [x] **M-16/M-18:** Removidos `innerHTML`/`insertAdjacentHTML` em `config`, `ephemeris` (index/ISS) e `weather`; corrigida a tradução de estado na página de backup e removido o context processor `t()` que devolvia a chave.

## ✅ Etapa 2 — Médio Prazo (correção científica, dados, autorização) — concluída em 20/12/2026
- [x] **C-05:** Carregamento lazy thread-safe do kernel `de440.bsp`, ausência de I/O no import de `app.ephemeris.service`, falha controlada (`HTTP 503` nas rotas) e script `scripts/download_ephemeris.py`.
- [x] **C-06/A-07:** Imagens importadas (pasta Seestar e USB) são copiadas para a pasta da galeria com nomes únicos; os originais só são apagados após `commit` bem-sucedido na BD; `serve_image` indexado por `image_id` com verificação de proprietário (`403`).
- [x] **C-04/A-05:** Papel `User.is_admin` (com migração Alembic `b7e4c2a9d1f3`), restrição das definições globais a administradores, validação de caminhos/diretórios e leitura dinâmica via `get_runtime_config()` entre workers.
- [x] **A-02:** `/ephemeris/calculate` usa e valida `lat`/`lon`/`elevation` do pedido; `/ephemeris/calculate_iss` calcula a distância 3D no frame geocêntrico (`body - earth`), com testes numéricos Skyfield.
- [x] **M-07/M-08:** Atualização atómica e validada do kernel em `/ephemeris/update_ephemeris` (sem silenciar falhas) e mapeamento explícito `PLANET_KEYS` para as chaves do DE440 (`mars barycenter`, `mercury barycenter`, etc.).
- [x] **A-08:** Suporte a timezone IANA validado em `Location`, armazenamento em UTC (`observations`, `WEATHER_LAST_UPDATE`) e conversão para exibição local (meteorologia, planeador, observações, dashboard e galeria).
- [x] **M-01:** `AstapPlateSolver.parse_wcs_file` e `extract_solution_from_wcs` migrados para `astropy.io.fits` e `astropy.wcs.WCS` com testes de orientação, escala e FOV.
- [x] **M-06:** `run_rclone_task` atualiza `GalleryImage.backup_status = True` apenas para as imagens dentro do caminho salvaguardado após `returncode == 0`.

## ✅ Etapa 3 — Estrutural (arquitetura, operação e testes) — concluída em 20/12/2026
- [x] **A-03/A-04:** Tabela `BackgroundJob` (`app/jobs.py`, migração `c3d8e1a4b902`) para backup, ingestão, Seestar USB e plate solving com locks atómicos e recuperação de *stale locks* (no `acquire`, `get_status` e arranque da aplicação).
- [x] **M-04/M-05/M-19:** Política de palavras-passe e *rate limiting* em janela deslizante (`app/security.py`); validação de perfil, Telescopius URL e gestão completa de localizações; corrigidos IDORs na associação de imagens a observações e em `serve_avatar`.
- [x] **M-02/M-09/M-10/M-11/M-17:** Paginação de imagens pendentes/resolvidas e subquery SQL em `astrometry`; cache persistente TTL em meteorologia (`ExternalCacheService`) e ficheiros TLE/MPC; logging estruturado (`LOG_FORMAT=text|json`) em `app` e `SeestarController`, com mensagens genéricas em erros 500/502.
- [x] **M-12/M-15:** `setup.ps1` com HTTPS obrigatório e verificação SHA-256; `Type=notify`/`NotifyAccess=main` validados para Gunicorn (`sd_notify`); `udisksctl` (`udisks2`) com regras `udev`/Polkit em `systemd/` e `setup.sh`.
- [x] **M-13/M-14:** Pipeline de CI ativo em `.github/workflows/ci.yml` (`ruff`, `ruff format`, `pyrefly`, `flask db heads`, `pytest`, pré-descarrega do kernel `de440.bsp`) com job de CD por SSH (rsync + `flask db upgrade` + restart do serviço, condicional aos secrets `SSH_DEPLOY_*`); modelo de referência mantido em `docs/ci.yml.example`; testes estruturais/segurança/migração em `tests/test_etapa3.py` e remoção de código morto (`solve_online`, `GalleryImage.thumb_path`).

## ✅ Segurança P0 & Pipeline de Backup — concluída em 22/12/2026
- [x] **Headers de segurança HTTP:** `Content-Security-Policy` e `Permissions-Policy` configuráveis por ambiente (`CONTENT_SECURITY_POLICY`/`PERMISSIONS_POLICY` em `config.py`, lidas do `.env`) e aplicadas em `set_security_headers()` (`app/__init__.py`), para além de `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` e HSTS em HTTPS; 7 testes em `tests/test_security_headers.py` (commit `b3cb8f2`).
- [x] **SEC-21:** `migrations/env.py` usa `db.engine` em vez de `get_engine()` descontinuado (avaliação deprecada no Flask-SQLAlchemy 3.2) (commit `6ce896d`).
- [x] **Testes de thread-safety reescritos:** `tests/test_thread_safety.py` migrado do estado em memória antigo para a arquitetura atual (`BackgroundJobService` com lock atómico persistente): um único vencedor sob 8 threads concorrentes, escritas/leituras concorrentes de backup e Seestar USB em BD partilhada (WAL) e espelho em memória da galeria protegido por lock (commit `5c5967f`).
- [x] **Pipeline de backup E1–E6 concluído:** modelo `BackupSession` e colunas de pipeline em `GalleryImage` (`4eef10b`), integridade da Fase A na ingestão USB do Seestar com escrita atómica `.part`+fsync e verificação SHA-256 (`49d8d12`), Fase B/C com `rclone copy` verificado via `lsjson` e purga local segura (`bc6c9ba`), CLI `scripts/backup-sync.py` com timers systemd (`d84672a`), cartão do pipeline na página `/backup` (`5a3a975`), testes do pipeline (`96249a4`) e documentação/guia (`e47fd75`, `6f753ea`). Suite completa: 182 testes.
  - **Nota 23/12/2026:** os timers systemd de agendamento foram removidos a pedido do utilizador — os backups (Seestar→Pi e Pi→Cloud) são despachados manualmente pelos botões da página `/backup`; o CLI `scripts/backup-sync.py` mantém-se para diagnóstico/recuperação manual.

## 🚀 Planeamento de Expansão (Features)
### 1. Efemérides & Catálogos
- [ ] Finalizar o parser detalhado para elementos orbitais (formato Soft00) para suporte completo de Cometas e Asteroides.
- [x] Implementar a gestão dinâmica de catálogos (R1-3, 23/12/2026: CRUD admin em `/config/catalog` — lista/criar/editar/eliminar alvos com ra/dec/magnitude/tamanho; i18n nos 5 locales e 7 testes em `tests/test_catalog_ui.py`).
- [ ] Expandir o suporte a busca de satélites além da ISS.

### 2. Galeria e Imagens
- [x] Implementar *background workers* para Plate Solving automático após ingestão/upload (R1-4, 23/12/2026: `schedule_auto_solve()` em `app/astrometry/solver.py`, ligado à ingestão USB e ao upload manual; flag `AUTO_SOLVE_AFTER_INGEST`).
- [x] Adicionar suporte a edição de metadados em lote (R1-5, 23/12/2026: acção `update` no POST de lote da galeria — título/alvo/descrição apenas aos campos preenchidos).

### 3. Diário de Observações
- [~] Automatizar a criação de logs de observação a partir de metadados FITS/EXIF extraídos da Galeria (semi-automático concluído: R1-6, 23/12/2026 — botão "Criar Observação" na página de detalhes pré-preenche alvo/data/coordenadas e associa a imagem via `/observations/add?from_image=<id>`; automação total com dedup fica para R4-3).
- [x] Adicionar exportação de observações (R1-1, 23/12/2026: `GET /observations/export.csv` — PDF descartado por ser pesado para o Raspberry Pi).

### 4. Integrações
- [x] Concluir implementação do proxy Telescopius (frontend) (R1-2, 23/12/2026: página `/telescopius` com campo de caminho/URL e JS dedicado `telescopius.js` — apresentação segura via DOM, URL base do utilizador tem prioridade sobre a global, ligação no menu; 5 testes em `tests/test_telescopius_ui.py`).
- [x] Implementar alertas automáticos (push/email) para condições de céu limpo (R1-7, 23/12/2026: `app/tonight/alerts.py` + CLI `scripts/clean-sky-alert.py` com lock atómico e dedup por dia; notificação ntfy.sh ou SMTP; timer systemd `astrotools-clean-sky-alert.timer` às 18:00; 10 testes em `tests/test_clean_sky_alert.py`).

## 🛠 Dívida Técnica
- [ ] Centralizar toda a configuração em uma única tabela `system_settings` em vez de múltiplos ficheiros `.env` e chaves individuais.
- [x] Medir e melhorar a cobertura de testes (R2-1, 23/12/2026): `pytest-cov` 7.1.0 instalado (lockfile com hash), baseline de 74,6% medida e meta de 70% aplicada no CI e no `deploy-rpi.sh`; relatório por módulo em `docs/COBERTURA.md`. Melhoria contínua dos módulos abaixo de 70% (`astrometry`, `backup`, `config`, `health`) fica como tarefa futura.
- [x] Implementar gestão de perfis de utilizador (avatar, alteração de password robusta).
- [x] **Limitar concorrência do plate solving automático** (R2-5, 24/12/2026): `schedule_auto_solve` passou a usar `ThreadPoolExecutor` com `AUTO_SOLVE_MAX_WORKERS` (predefinição 2) — a versão anterior criava uma thread e um subprocesso ASTAP por imagem e bloqueou o Raspberry Pi numa importação de 1000 imagens; ingestão WiFi sem limite artificial de 1000; CLI `scripts/auto-solve-pending.py` para backlog; 4 testes em `tests/test_auto_solve_queue.py`.
- [ ] Refatorar os cálculos de Seeing/Transparência para usar modelos meteorológicos mais precisos em vez de stubs baseados em nuvens/vento.
- [x] Verificar se os ficheiros em falta na galeria precisam de ser importados manualmente ou se a ingestão do Seestar precisa de ser revista para garantir que todos os ficheiros são lidos. (Resolvido em 24/12/2026: a ingestão WiFi tinha um limite artificial de 1000 imagens por execução — corrigido para sem limite; as 1193 imagens órfãs de um reinício da RPi foram recuperadas do staging com verificação sha256; galeria completa com 2195 imagens. Novo CLI `scripts/auto-solve-pending.py` para resolver backlog.)
- [x] **Remover `'unsafe-inline'` da CSP:** ~~migrar os handlers `onclick` e os blocos `<script>`/`<style>` internos dos templates para JS/CSS dedicado~~ (R2-2 concluído em 23/12/2026: zero handlers/scripts/styles inline em `app/templates/`, JS dedicado em `app/static/js/` com delegação de eventos, guarda de regressão em `tests/test_no_inline_handlers.py`). **R2-3 concluída em 23/12/2026:** `'unsafe-inline'` removido de `script-src` na CSP (`config.py`). **R2-4 concluída em 24/12/2026:** os 167 atributos `style="..."` migrados para classes CSS em `app/static/css/pico.custom.css`; `'unsafe-inline'` removido de `style-src` — CSP totalmente sem inline. Guardas de regressão: `tests/test_no_inline_handlers.py` (novo teste de atributos `style=`) e `tests/test_security_headers.py`.
- [x] **Monitorização mínima** (R3-3, 23/12/2026): `scripts/healthcheck.py` (estado systemd + HTTP `/auth/login`) com timer `systemd/astrotools-healthcheck.timer` de 2 em 2 minutos — falha detetada em <5 min; notificação ntfy/SMTP com dedup de 1 h e aviso de recuperação; procedimento em `docs/MONITORizacao.md` (instalação, hook `OnFailure=` opcional e uptime externo); 7 testes em `tests/test_healthcheck.py`.
- [x] **Localização Dinâmica no Planeador**: Alterar o planeador de sessões (`app/planner/routes.py`) para utilizar o `LocationService.get_current_location()` em vez de coordenadas de latitude/longitude hardcoded.

## 🔴 Correções Críticas & Stubs Pendentes
- [x] **Criar Módulo de Efemérides (routes.py)**: O ficheiro `app/ephemeris/routes.py` está em falta no repositório, impedindo o arranque da aplicação. É urgente criar o blueprint `ephemeris_bp` e as rotas necessárias para a interface (`/`, `/iss`, `/update_ephemeris`, `/calculate`, `/calculate_iss`).
- [x] **Leitura de coordenadas .wcs no ASTAP**: Em `app/astrometry/routes.py`, implementar a extração e leitura das coordenadas RA/Dec reais do ficheiro `.wcs` gerado pelo ASTAP após a resolução astrométrica com sucesso.
- [x] **Controlo Remoto do Seestar S50**: Implementar o protocolo real REST/Alpaca em `app/seestar.py` (atualmente apenas um stub com `pass` no `capture_image` e endpoint hipotético no `get_status`) e integrá-lo com a UI.

---
*Estado: Revisão Técnica — Etapas 1, 2 e 3 concluídas em 20/12/2026; Segurança P0 (headers CSP/Permissions-Policy, SEC-21, thread-safety) e pipeline de backup E1–E6 concluídos em 22/12/2026. 23/12/2026: roadmap R0/R1/R3 concluído (exportação CSV, solve automático pós-ingestão, edição em lote, catálogo celestial admin, observação a partir de imagem, CD via self-hosted runner, backups manuais), R2-1 concluído (pytest-cov com meta de 70% — ver `docs/COBERTURA.md`), R1-2/R1-7 concluídas (proxy Telescopius, alerta de céu limpo), R2-2/R2-3 concluídas (zero JS/CSS inline nos templates; CSP sem `'unsafe-inline'` em script-src) e R3-3 concluída (healthcheck com timer systemd de 2 em 2 min — ver `docs/MONITORizacao.md`). 24/12/2026: R2-4 concluída (atributos `style="..."` migrados para classes CSS; CSP sem `'unsafe-inline'` em style-src) e R2-5 concluída (concorrência do plate solving automático limitada a `AUTO_SOLVE_MAX_WORKERS=2`; ingestão WiFi sem limite de 1000; recuperação do incidentes de reinício da RPi; CLI `scripts/auto-solve-pending.py`).*
