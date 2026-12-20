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

## ⏳ Etapa 2 — Médio Prazo (correção científica, dados, autorização)
- [ ] **C-05:** Carregamento lazy do kernel `de440.bsp` e script de pré-download; remover download/`mkdir` no import de `app.ephemeris.service`.
- [ ] **C-06/A-07:** Copiar imagens importadas do Seestar para `uploads/gallery`; só apagar originais após commit; `serve_image` por ID com verificação de dono.
- [ ] **C-04/A-05:** Papel `is_admin`, proteção das configurações globais, validação de caminhos e configuração dinâmica entre workers.
- [ ] **A-02:** Corrigir coordenadas do pedido, frames geocêntricos/baricêntricos em efemérides/ISS e testes numéricos Skyfield.
- [ ] **M-07/M-08:** Validar/atualizar endpoint de atualização de kernels e chaves de planetas do kernel DE440.
- [ ] **A-08:** Suporte a timezone IANA em `Location`, armazenamento em UTC e conversão para exibição (meteorologia, planeador, observações).
- [ ] **M-01:** Migrar parser WCS para `astropy.wcs` com testes de orientação/FOV.
- [ ] **M-06:** Atualizar `GalleryImage.backup_status` após backups bem-sucedidos.

## 🏗️ Etapa 3 — Estrutural (arquitetura, operação e testes)
- [ ] **A-03/A-04:** Estado de tarefas partilhado (tabela `BackgroundJob`/fila) para backup, ingestão, Seestar USB e plate solving; locks atómicos com recuperação de stale locks.
- [ ] **M-04/M-05/M-19:** Política de palavras-passe e rate limiting; validação de perfil/localizações; corrigir IDOR em associações/avatares.
- [ ] **M-02/M-09/M-10/M-11/M-17:** Paginação/filtros eficientes em plate solving; cache de TLE/MPC/weather; integração ou remoção do `SeestarController`; logging estruturado e erros genéricos ao cliente.
- [ ] **M-12/M-15:** HTTPS/checksums nos instaladores; validar `Type=notify` do systemd e substituir `sudo` por `udisks2`/udev.
- [ ] **M-13/M-14:** CI (ruff/pyrefly/pytest), testes offline de efemérides, rotas críticas, migrações e regressões de segurança; remover código morto (`solve_online`, `thumb_path`).

## 🚀 Planeamento de Expansão (Features)
### 1. Efemérides & Catálogos
- [ ] Finalizar o parser detalhado para elementos orbitais (formato Soft00) para suporte completo de Cometas e Asteroides.
- [ ] Implementar a gestão dinâmica de catálogos (migrar `target_map` de hardcoded para Base de Dados/JSON).
- [ ] Expandir o suporte a busca de satélites além da ISS.

### 2. Galeria e Imagens
- [x] Implementar *background workers* (ex: Celery ou threads dedicadas) para Plate Solving automático após ingestão.
- [ ] Adicionar suporte a edição de metadados em lote.

### 3. Diário de Observações
- [ ] Automatizar a criação de logs de observação a partir de metadados FITS/EXIF extraídos da Galeria.
- [ ] Adicionar exportação de observações (ex: formato CSV ou PDF).

### 4. Integrações
- [ ] Concluir implementação do proxy Telescopius (frontend).
- [ ] Implementar alertas automáticos (push/email) para condições de céu limpo (integrar com worker externo).

## 🛠 Dívida Técnica
- [ ] **Setup Windows**: Investigar falha persistente na instalação de dependências e ativação do venv no Windows (módulos como `skyfield.orbits` e `cryptography` não são encontrados após setup).
- [ ] Centralizar toda a configuração em uma única tabela `system_settings` em vez de múltiplos ficheiros `.env` e chaves individuais.
- [ ] Melhorar a cobertura de testes unitários (atualmente muito baixa).
- [x] Implementar gestão de perfis de utilizador (avatar, alteração de password robusta).
- [ ] Refatorar os cálculos de Seeing/Transparência para usar modelos meteorológicos mais precisos em vez de stubs baseados em nuvens/vento.
- [ ] Verificar se os ficheiros em falta na galeria precisam de ser importados manualmente ou se a ingestão do Seestar precisa de ser revista para garantir que todos os ficheiros são lidos.
- [x] **Localização Dinâmica no Planeador**: Alterar o planeador de sessões (`app/planner/routes.py`) para utilizar o `LocationService.get_current_location()` em vez de coordenadas de latitude/longitude hardcoded.

## 🔴 Correções Críticas & Stubs Pendentes
- [x] **Criar Módulo de Efemérides (routes.py)**: O ficheiro `app/ephemeris/routes.py` está em falta no repositório, impedindo o arranque da aplicação. É urgente criar o blueprint `ephemeris_bp` e as rotas necessárias para a interface (`/`, `/iss`, `/update_ephemeris`, `/calculate`, `/calculate_iss`).
- [x] **Leitura de coordenadas .wcs no ASTAP**: Em `app/astrometry/routes.py`, implementar a extração e leitura das coordenadas RA/Dec reais do ficheiro `.wcs` gerado pelo ASTAP após a resolução astrométrica com sucesso.
- [x] **Controlo Remoto do Seestar S50**: Implementar o protocolo real REST/Alpaca em `app/seestar.py` (atualmente apenas um stub com `pass` no `capture_image` e endpoint hipotético no `get_status`) e integrá-lo com a UI.

---
*Estado: Revisão Técnica — Etapa 1 concluída em 20/12/2026. Itens pendentes das Etapas 2 e 3 registados acima.*
