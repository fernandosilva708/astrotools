# Cobertura de Testes (R2-1)

## Meta

- **Meta global:** cobertura ≥ **70%** do pacote `app/`, aplicada no CI (`--cov-fail-under=70`) e no `scripts/deploy-rpi.sh`.
- **Meta por módulo (sugestão do roadmap):** ≥ 70% nos serviços críticos `astrometry`, `backup`, `tonight` e `jobs`.

## Como medir

```bash
# Relatório completo com linhas em falta por ficheiro
pytest -q --cov=app --cov-report=term-missing

# HTML navegável (gera htmlcov/)
pytest -q --cov=app --cov-report=html
```

A configuração de cobertura está em `pyproject.toml` (`[tool.coverage.run]`,
`source = ["app"]`) e o `pytest-cov` faz parte de `requirements-dev.lock`.

## Baseline — 23/12/2026

- **Suite:** 188 testes, todos a passar.
- **Cobertura global:** **74,6%** (3061/4105 declarações) — acima da meta de 70%.

### Por módulo (destaques)

| Módulo | Cobertura | Estado vs. meta de 70% |
|---|---|---|
| `app/models.py` | 92% | ✅ |
| `app/security.py` | 91% | ✅ |
| `app/__init__.py` | 89% | ✅ |
| `app/jobs.py` | 82% | ✅ |
| `app/planner/routes.py` | 82% | ✅ |
| `app/observations/routes.py` | 80% | ✅ |
| `app/auth/routes.py` | 80% | ✅ |
| `app/tonight/service.py` | 79% | ✅ |
| `app/catalog.py` | 78% | ✅ |
| `app/telescopius/routes.py` | 77% | ✅ |
| `app/astrometry/solver.py` | 75% | ✅ |
| `app/gallery/ingest.py` | 85% | ✅ |
| `app/gallery/routes.py` | 66% | ⚠️ abaixo da meta |
| `app/ephemeris/service.py` | 69% | ⚠️ quase na meta |
| `app/backup/sync.py` | 84% | ✅ |
| `app/backup/routes.py` | 61% | ⚠️ abaixo da meta |
| `app/config/routes.py` | 63% | ⚠️ abaixo da meta |
| `app/health/service.py` | 61% | ⚠️ abaixo da meta |
| `app/astrometry/services.py` | 62% | ⚠️ abaixo da meta |
| `app/astrometry/routes.py` | 52% | ⚠️ abaixo da meta |

### Pacotes abaixo da meta de 70% (candidatos a melhoria)

- **`astrometry`** (~63% no pacote): sobretudo `routes.py` (52%) e `services.py` (62%) — caminhos de erro do Astrometry.net, fallbacks e validações de configuração.
- **`backup`** (~68% no pacote): `routes.py` (61%) — rotas de estado/diagnóstico e caminhos de erro do rclone.
- **`config`** (63%), **`health`** (61%): rotas de administração e verificações de integridade.

## Estado atual — 31/12/2026

- **Suite:** **1578 testes**, todos a passar também em ordem inversa.
- **Cobertura global:** meta mínima do CI reforçada para **95%** (`--cov-fail-under=95`).
- Melhorias de qualidade do ciclo P1–P5: fallback i18n para locale não suportado (nunca devolve chaves cruas), Chart.js 4.5.0 servido localmente em `app/static/js/vendor/` (CSP `script-src 'self'`, sem CDN), endpoint `/health.json` (loopback para o healthcheck; administradores fora de loopback), cookie de sessão `Secure` e `FERNET_KEY` obrigatória em produção, limpeza automática de `external_cache` expirado, cache persistente de 5 min em `/ephemeris/passes` e `/planner/chart/<obj>`, CLI `scripts/backup-sync.py restore-db --yes`, botão de reparação na consistência disco↔BD (marca como `purged` apenas registos com backup remoto verificado), alertas de falha de backup via healthcheck (dedup por sessão), correlation ID (`X-Request-ID`) nos logs JSON, auditoria estruturada de acções destrutivas, `load_user` tolerante a cookies inválidos, CI com cobertura 95%, Bandit, ESLint e Dependabot; testes de orçamento de performance (varredura vectorizada de passagens e planetas) e guardas de sincronização da documentação/CI.
- **Cobertura global histórica:** **99,87%** (5263/5270 declarações; 7 em falta).
- Todos os módulos do pacote `app/` estão a **100%**, com a única exceção de
  `app/astrometry/services.py` (99%), cujas 7 linhas em falta são ramos
  defensivos **inalcançáveis**:
  - `334-335`, `367`, `472`, `474` — blocos `except` à volta de código cujo
    erro o astropy só levanta durante a construção do cabeçalho/WCS (já
    capturada noutra camada) ou operações de ficheiro já validadas.
  - `497-498` — `except` à volta de `proj_plane_pixel_scales`/
    `pixel_scale_matrix`: aritmética numpy pura sobre um WCS já validado na
    construção (inputs inválidos como `CUNIT="banana"` ou `CDELT=0` fazem
    `WCS()` levantar `InvalidTransformError`/`SingularMatrixError` antes, e
    essa exceção já é capturada mais acima).

## Histórico

| Data | Suite | Cobertura global | Notas |
|---|---|---|---|
| 23/12/2026 | 188 testes | 74,6% | Baseline inicial (R2-1): `pytest-cov` 7.1.0 instalado, meta de 70% aplicada no CI e no `deploy-rpi.sh`. |
| 25/12/2026 | 894 testes | 99% | Cobertura concluída: todos os módulos a 100%, excepto ramos defensivos inalcançáveis em `astrometry/services.py` (7 linhas). |
| 25/12/2026 | 899 testes | 99% | Auditoria i18n: +5 testes de regressão (`tests/test_i18n_consistency.py`) que garantem chaves iguais nos 5 locales, sem valores vazios, e que todas as chaves `data-i18n`/`data-confirm-i18n`/`t()` existem em pt/en/fr/it/de. |
| 25/12/2026 | 901 testes | 99% | i18n de flash messages: motor `flash_i18n()` (payload `{key, vars, fallback}` com interpolação segura) + `validate_password_policy_items()` como fonte única da política de passwords; 58 flash convertidas em astrometry/observations/auth/backup/gallery/config; +2 testes de regressão (render da flash em dict com vars+fallback). |
| 25/12/2026 | 903 testes | 99,87% | i18n dos títulos de página (tab do navegador): bloco `title_key` + `data-i18n` no `<title>` da `base.html`; 18 chaves `page_title_*` nos 5 locales; +2 testes (interpolação da fallback em `flash_i18n()` e fase "Gibosa Minguante"). |
| 25/12/2026 | 904 testes | 99,87% | i18n das validações fixas de `/config` (catálogo, coordenadas, fuso, host Seestar): `_VALIDATION_MESSAGE_PT` + `_flash_validation_errors()`; 17 chaves `config_*` nos 5 locales; +1 teste (chaves dos dicionários de fallback PT). |
| 25/12/2026 | 907 testes | 99,87% | i18n do painel do dashboard: veredicto "Esta Noite", razões e fases lunares com chaves i18n (`i18n_reason()`, `_MOON_PHASES`, `phase_key`/`label_key`); cartão de saúde com rótulo traduzível (corrige `aria-label` vazio); `base.html` com `data-i18n-vars` em aspas simples (tojson não escapa `"`); 30 chaves `tonight_*`/`moon_phase_*`/`health_*`; +3 testes. |
| 25/12/2026 | 910 testes | 99,87% | Melhorias pós-auditoria i18n: aria-label do gráfico de altitude traduzível (`dash_chart_aria`); erro meteorológico com `error_key` traduzível (+1 teste); labels acessíveis nos filtros do astrometry e seleção em lote da galeria (corrige opção "Selecionar Observação" que mostrava "Objeto Alvo" com JS); paginação unificada no diário de observações (+1 teste); eliminação em lote da galeria com query única. |
| 25/12/2026 | 912 testes | 99,87% | Conclusão da auditoria i18n: erros JSON com `error_key` (rotas consumidas por JS) + teste `test_error_keys_exist_in_all_locales`; motor `t(key, vars)` com fallback string; rótulos de seeing/transparência e estado meteorológico traduzíveis (`SEEING_KEYS`/`TRANSPARENCY_KEYS`, payloads com `*_key`, `.catch()` no `weather.js`, +1 teste de chaves); acessibilidade `role="status" aria-live="polite"` nos contentores de resultados; +1 teste de cache antigo do dashboard. |
| 25/12/2026 | 913 testes | 99,87% | Reforço da completude do mapeamento rótulo→chave: `test_quality_label_keys_mapping_is_complete` garante que todo rótulo devolvido por `estimate_seeing`/`estimate_transparency` tem chave i18n (falha se um rótulo novo for adicionado sem registo). |
| 25/12/2026 | 914 testes | 99,87% | i18n do rótulo "ficheiros verificados" na última sessão de backup (chave `backup_verified_files` já existia); +1 teste de regressão `test_no_jinja_string_literals_with_visible_text` (literais Jinja `{{ 'texto' }}` com texto visível ficam invisíveis ao scanner HTML). |
| 25/12/2026 | 915 testes | 99,87% | Limpeza de chaves de tradução mortas (20 chaves × 5 locales removidas, p. ex. `weather_clear`/`obs_target`/`dash_*` de designs antigos); funcionalidade "Lembrar-me" no login ligada à rota (checkbox `name="remember"` já suportado por `login_user`) com teste de regressão `test_login_lembrar_me_autentica_sessao_nova`; botão de backup ganhou `data-confirm-i18n="backup_confirm"` (chave já existente nos 5 locales). |
| 25/12/2026 | 916 testes | 99,87% | Guarda `test_no_unused_translation_keys`: falha se alguma chave do locale pt ficar sem consumidor (template, `t()` em JS ou constante Python); validada com chave injetada. |
| 25/12/2026 | 917 testes | 99,87% | `data-i18n-aria-label` nos três campos de edição em lote da galeria (aria-labels PT ficavam em PT em qualquer idioma) + guarda `test_accented_attributes_have_i18n_variant` (atributo placeholder/aria-label/title/alt com acentuação PT exige variante i18n). |
| 25/12/2026 | 918 testes | 99,87% | Datas dos cartões da galeria passam por `localdt` (antes mostravam a data UTC em vez da local) + guarda `test_templates_nao_usam_strftime_direto` (templates só apresentam datas via filtro `localdt`). |
| 25/12/2026 | 919 testes | 99,87% | Scripts de tradução (translations.js/i18n.js) no `<head>` com `defer` (a página deixava de pintar em PT antes da primeira pintura) + guarda `test_head_scripts_use_defer`. |
| 25/12/2026 | 922 testes | 99,87% | Lote de acessibilidade: `scope="col"` em 54 `<th>` + guarda `test_templates_th_exigem_scope`; remoção de `role="grid"` (boilerplate); `aria-current="page"` nas ligações da nav + guarda `test_nav_links_tem_aria_current`; `autocomplete` em campos de credenciais (login/registo/config) + guarda `test_campos_password_tem_autocomplete`; `loading="lazy"` nas miniaturas da galeria; aria-labels de paginação/trilho/fechar traduzíveis (`nav_aria_pagination`/`nav_aria_breadcrumb`/`planner_close_chart`); `lang` nos 5 links do seletor de idioma. |
| 25/12/2026 | 929 testes | 99,85% | Modo escuro (R2-8): `theme.js` (pré-pintura sem flash como 1.º script `defer`, escolha manual em `localStorage` com precedência sobre `prefers-color-scheme`); tokens dark em `pico.custom.css` (paleta da marca, coerente com o azul do tema claro); botão `#themeToggle` com `aria-pressed` e rótulo i18n (`nav_aria_theme`); CSP mantida sem `unsafe-inline`/`unsafe-hashes` (o tema não requer relaxamento); gráfico do planeador adapta texto/grelha ao tema; +7 testes em `tests/test_theme_js.py` (harness Node com DOM simulado, cross-platform via ficheiro temporário). |
| 25/12/2026 | 930 testes | 99,87% | `tonight/service.py` atinge 100%: teste determinístico do filtro de altitude mínima em `_build_targets` (alvo nunca observável é excluído via `continue`, linha 489). Restam apenas as 7 linhas defensivas de `astrometry/services.py`. |
| 25/12/2026 | 960 testes | 99,87% | Testes comportamentais de JS via harness Node (DOM simulado, ficheiro temporário cross-platform): motor i18n `t()`/variantes de atributo/delegação (11), `forms.js` aria-busy+confirmações i18n (10), `layout.js` menu móvel acessível (4), `catalog.js` eliminação com interpolação (5). Harnesses determinísticos: `Object.defineProperty` para `navigator`/`localStorage` (Node ≥21 tem acessores getter-only que faziam a atribuição direta falhar silenciosamente — os runners Windows/EN liam o locale do sistema). |
| 25/12/2026 | 971 testes | 99,87% | `weather.js` (11 testes): arranque via DOMContentLoaded, construção segura da tabela, célula de nuvens com `<progress>`, regressão PT de caches antigos sem chave i18n, erro da API com/sem `error_key`, `.catch()` de falha de rede, alerta de céu limpo interpolado, recarga ao mudar o select. |
| 25/12/2026 | 989 testes | 99,87% | `iss.js`+`satellites.js` (18 testes parametrizados): CSRF do `<meta>` (vazio sem ele), payload por script, tradução via `error_key` com fallback `message`→`generic_error_unknown`, `.catch()` de rede, `aria-busy` activo pendente e removido no `finally`. |
| 25/12/2026 | 1011 testes | 99,87% | `config-page.js` (10 testes: teste da API Astrometry.net com DOM seguro, cores de sucesso/erro, aria-busy+CSRF) e `planner.js` (11 testes: modal de gráfico, cores conformes ao tema escuro R2-8, erro do servidor, destruição do gráfico anterior, fecho acessível). Teste determinístico do ramo `except` de `solve_pipeline_background` (antes coberto apenas por corrida de threads nos testes de upload — a cobertura tinha-volatilidade de 99,79%↔99,87%). |
| 25/12/2026 | 1041 testes | 99,87% | `ephemeris.js` (12 testes: data de hoje pré-preenchida, campos numéricos vazios convertem para 0, tabela segura com rótulos traduzidos e "—" para null, alerta "sem efemérides" em erro/rede/sem motor t(), botão .bsp opcional com alerta traduzido) e `telescopius.js` (18 testes: pathname de URLs completas, renderização por content-type — imagem/JSON formatado/HTML com excerto ≤2000, DOMParser simulado, t() local com fallbacks, aria-busy, limpeza entre pedidos). |
| 25/12/2026 | 1046 testes | 99,87% | Auditoria de acessibilidade concluída (templates conformes: `img` com alt, `button` com nome acessível, `th` com scope, campos em label/aria-label, selects com `data-i18n-aria-label`) e fixada por `tests/test_accessibility_guards.py` (5 guards: alt/nome/scope/labels via `HTMLParser` com pilha de tags, validados por mutação; guarda de aspas malformadas — corrigido typo `method="post""` em `gallery/details.html`). |
| 25/12/2026 | 1047 testes | 99,87% | Independência de ordem da suite: `importlib.reload` em `app.ephemeris.service` (em `test_etapa2.py`) poluía as referências de classe ligadas em `routes`/`tonight`/`planner` (503 → 500 consoante a ordem); substituído por carregamento isolado via `spec_from_file_location` + guarda `test_no_module_reload`; CI ganha o passo "suite em ordem inversa" no job Ubuntu. |
| 25/12/2026 | 1049 testes | 99,87% | i18n das mensagens de erro do painel "Esta Noite" (`tonight_error` passou a `i18n_reason()` com chaves `tonight_error_no_kernel`/`tonight_error_generic` nos 5 locales; o template renderiza o texto PT visível e traduz via `data-i18n`) e performance das listas de dropdown (galeria e `/observations/add` passaram a consultar apenas as colunas necessárias em vez da linha completa — `notes`/`description` deixam de ser carregadas em cada visita). |
| 25/12/2026 | 1051 testes | 99,87% | i18n do contador do catálogo: o "(N)" em `config/catalog.html` estava dentro do heading `data-i18n` e era apagado pela tradução (o motor substitui o primeiro nó de texto pelo valor da chave); passou a irmão do span. Guarda nova `test_no_dynamic_content_in_simple_i18n_elements` (HTMLParser) deteta conteúdo Jinja em elementos com chave `data-i18n` simples — validada por mutação. |
| 25/12/2026 | 1056 testes | 99,87% | Performance e i18n: export CSV do diário passou de `obs.images.count()` (N+1) para uma consulta agrupada por `observation_id`; as miniaturas recentes do painel consultam só `id/title/filename` (evita `description`); a rota `/ephemeris/calculate` ganhou `error_key` nos erros fixos (data inválida, objeto não suportado, erro interno — 3 chaves nos 5 locales) e o `ephemeris.js` passa a mostrar a mensagem específica traduzida em vez do aviso genérico. |
| 25/12/2026 | 1058 testes | 99,87% | Página de erro 403 traduzível (handler em `app/__init__.py` com HTML via template `errors/403.html` e JSON com `error_key` para `/api`; 4 chaves `page_title_403`/`error_403_*` nos 5 locales) +2 testes; i18n do título do separador em `/telescopius` (`page_title_telescopius` nos 5 locales + `title_key` no template, asserção no teste existente; `gallery/details.html` fica sem `title_key` por desenho — o título é dinâmico do utilizador). |
| 25/12/2026 | 1059 testes | 99,87% | Corrigido bug em `config/index.html`: `{% block scripts %}` aninhado dentro de `content` duplicava `config-page.js` (dois listeners de click → dois POSTs por clique no "Testar Ligação"); bloco movido para nível superior e fixado pela guarda `test_extension_blocks_not_nested_in_content` (+1 teste). |
| 25/12/2026 | 1060 testes | 99,87% | Acessibilidade: `alt` e `<title>`/breadcrumb da galeria e as miniaturas do painel recorrem a `title or filename` quando `GalleryImage.title` (nullable) falta — antes renderizariam a string "None" (+1 teste). |
| 25/12/2026 | 1071 testes | 99,87% | UI de controlo remoto do Seestar (TODO: "integrá-lo com a UI" — os endpoints `/backup/seestar/status` e `/backup/seestar/action` existiam testados mas órfãos): cartão em `/backup` (só admin) com verificar estado, Park, Abort, Capturar (exposição) e Apontar (AR/Dec); `app/static/js/seestar_remote.js` (fetch com CSRF do `<meta>`, tradução via `error_key`, aria-busy, early-return sem cartão); 9 chaves `error_key` nos endpoints + 15 chaves de UI nos 5 locales; +1 teste de template e +10 comportamentais do JS (Node); asserções de `error_key` nos testes de endpoint existentes. |
| 25/12/2026 | 1071 testes | 99,87% | Descobribilidade da página das efemérides da ISS (sem item na nav nem ligações): o índice de efemérides liga à página ISS (chave `eph_iss_link` nos 5 locales) e o cabeçalho "Passes da ISS" do painel tornou-se link; guarda de regressão reforçada em `test_ephemeris_pages_load`. |
| 25/12/2026 | 1074 testes | 99,87% | Cartão de controlo remoto do Seestar: linha de detalhes do estado (Em movimento / A rastrear / Sem rastreamento / AR {ra} h · Dec {dec}°) consumindo `tracking`/`slewing`/`ra`/`dec` que o endpoint já devolvia; +4 chaves nos 5 locales, +3 testes Node do JS (interpolação no stub `t()`), teste de template reforçado. |
| 25/12/2026 | 1070 testes | 99,87% | Limpeza: removido o endpoint órfão `POST /astrometry/test-key` (sem consumidor na UI; duplicava `/config` com `error_key` traduzível) e os 4 testes correspondentes; `AstrometrySettingsService.test_connection` mantém-se (usado em `/config`). |
| 25/12/2026 | 1071 testes | 99,87% | Endurecimento do proxy Telescopius: `set-cookie` adicionado aos headers excluídos (um cookie "session" do serviço remoto podia sobrescrever o cookie de sessão local e desligar o utilizador) + teste de regressão; `test_seestar_remote_status_success` passou a usar a forma real do payload consumido pela UI. |
| 25/12/2026 | 1082 testes | 99,87% | Testes comportamentais de `iss.js`/`satellites.js` (9 testes Node: early return sem botão, CSRF do meta, aria-busy com fetch em gate, error_key/message/rede) — últimos módulos JS sem testes. |
| 25/12/2026 | 1084 testes | 99,87% | Guarda de sintaxe `bash -n` para os `*.sh` do repositório + SPDX (skip se bash indisponível); `setup-cachyos.sh` ganha cabeçalho SPDX. |
| 25/12/2026 | 1100 testes | 99,70% | Pré-visualizações FITS/TIFF na galeria (`app/gallery/thumbs.py` + rota `/gallery/thumb/<id>`): browsers não renderizam FITS (capturas Seestar apareciam partidas no índice, detalhes e painel); miniaturas JPEG com stretch percentil 2,5–99,5, cache em `thumbs/<id>.jpg`, fallback para o original, limpeza ao eliminar; fallback memmap=False para FITS com BZERO/BSCALE (convenção de inteiros sem sinal do Seestar — apanhado pelos testes); +16 testes. |
| 25/12/2026 | 1120 testes | 99,69% | Ligações diário↔galeria↔efemérides: coluna "Imagens" do diário com contagem (consulta agrupada, sem N+1) e filtro `?obs=` na galeria com indicador e input hidden de preservação; pré-preenchimento `?target=` nas efemérides a partir do alvo do diário; resumo da observação associada (alvo/data/notas) na página de detalhes da imagem; pesquisa `?q=` no diário (alvo+notas, ilike) com mensagem própria; edição de observações (`/observations/edit/<id>`, antes só adicionar/eliminar — corrigir um erro exigia apagar e recriar, perdendo as associações). Pré-visualização sobrevive ao purge com selo "Original no backup" e placeholder estático. A guarda `test_no_dynamic_content_in_simple_i18n_elements` passou a exceptionar `textarea` com placeholder (o motor i18n traduz só o placeholder, ramo TEXTAREA em i18n.js), com testes unitários dos dois ramos. +20 testes nesta série. |
| 25/12/2026 | 1129 testes | 99,69% | Polling automático do estado na página de backup (`app/static/js/backup_status.js`): antes o estado só era reflectido no carregamento e o endpoint `/backup/status.json` não tinha consumidor no frontend. Polling de 5 s enquanto o separador está visível (pausa em `visibilitychange`, guarda `inFlight` contra sobreposição de pedidos), actualizando os três cartões de tarefa (rclone, Seestar USB, Seestar WiFi) e o cartão do pipeline (contagens, disco, última sessão) com DOM seguro (só `textContent`); botões desactivados durante a execução. O endpoint passou a incluir o estado USB/WiFi (`background_jobs`) e continua restrito a administradores — o script só é carregado para eles. Sem chaves i18n novas (reutiliza `backup_running`/`backup_stopped`/`backup_seestar_*`/`backup_never`/`backup_session_none`/`backup_verified_files`). 8 testes JS via harness Node + 2 de rota/template. |
| 25/12/2026 | 1146 testes | 99,69% | Série de coerência UI↔servidor: o gráfico de altitude do planeador passa a ancorar a janela de 12 h no instante pesquisado (`data`/`hora` partilhados com o índice via `_parse_search_datetime`; antes começava sempre em "agora", incoerente com a lista) — o template transmite o instante ao botão e o `planner.js` anexa-o ao fetch; a exportação CSV do diário respeita o filtro de pesquisa activo (o botão transmite `?q=`); a acção "Associar a Observação" da galeria deixa de ser um no-op silencioso quando não há observação seleccionada (flash traduzível); nova rota `/gallery/unlink/<id>` para desassociar uma imagem da observação (antes só era possível reassociar). 8 chaves i18n novas nos 5 locales; +9 testes (rota+JS+template). |
| 25/12/2026 | 1150 testes | 99,69% | Ordenação da galeria por data de captura (`?sort=captured`): para astrofotografia a data relevante é a da captura, não a do upload — o select de ordenação no formulário de filtros ordena pela mais recente primeiro, com `coalesce(captured_at, created_at)` para que importações antigas sem metadados caiam na data de upload; a navegação anterior/seguinte da página de detalhes reinterpreta a mesma chave (`_gallery_order_key` partilhada), e o filtro viaja nos links de paginação e detalhes. O cartão do índice passa a mostrar a data da chave de ordenação activa (captura quando `sort=captured`, upload por omissão), para não contradizer a ordem da lista. Valores inválidos degradam para a ordenação por omissão. 3 chaves i18n novas nos 5 locales; +4 testes. |
| 25/12/2026 | 1152 testes | 99,69% | Correção do alerta de céu limpo na meteorologia (`weather.js`): o loop da previsão sobrescrevia o alerta a cada horário limpo, exibindo o **último** em vez do primeiro — passa a mostrar o primeiro horário limpo (o mais próximo, útil para planear) via guarda `alertShown`; e o alerta era re-aplicado ao trocar de localidade (ficava o "céu limpo" da anterior sobre dados nublados) — passa a ser escondido em cada carregamento. +2 testes JS (primeiro horário; reset ao trocar localidade, com `extra_vars` no harness). |
| 25/12/2026 | 1156 testes | 99,69% | Fluxo planeador→diário completado: o botão "Registar" de cada cartão do planeador liga a `/observations/add?target=…`, mas a rota só tratava `?from_image=` e ignorava o alvo — passa a pré-preencher o alvo via `?target=`. Além disso o link passa as coordenadas do objeto (`ra`/`dec`): o planeador converte o RA do catálogo de horas para graus decimais (×15, coerente com `Observation.ra`/`GalleryImage.ra` em graus) e a rota normaliza-as com `_prefill_coord` (ignora valores não numéricos). O caso `?from_image=` continua a sobrepor com os dados da imagem. +3 testes (alvo, coordenadas, coordenada inválida) e 1 teste do link do planeador. |

| 25/12/2026 | 1162 testes | 99,69% | Página de detalhes de observação (`/observations/details/<id>`): fecha a lacuna do diário — antes só havia lista/edição/eliminação e o link "ver no diário" da galeria não tinha para onde ir. Mostra metadados (alvo, data/hora no fuso local, RA/Dec, notas) e as imagens associadas com miniaturas; a lista do diário ganha o botão "Detalhes" e a ficha da galeria liga directamente à página da observação. 4 chaves i18n novas nos 5 locales; +6 testes. |
| 26/12/2026 | 1162 testes | 99,69% | Correção das efemérides: para estrelas fixas e objetos de céu profundo (M31, M42…) o Skyfield não tem distância real e devolvia um valor sem sentido (~10¹⁴ "AU"); a rota `/ephemeris/calculate` passa a omitir o campo `distance` para `body_type == "star"` e o cliente esconde a linha da tabela. 2 testes actualizados (rota + harness JS). |
| 31/12/2026 | 1578 testes | meta 95% | Ciclo de melhoramentos P1–P5 e endurecimento de qualidade: fallback i18n, Chart.js local (CSP `script-src 'self'`), `/health.json`, cookie `Secure` e `FERNET_KEY` em produção, limpeza de `external_cache`, cache de passagens/gráfico, CLI `restore-db`, reparação da consistência da galeria, alertas de falha de backup, correlation/audit logs, CI com cobertura 95% + Bandit + ESLint + Dependabot, testes de orçamento vectorizado e guardas de sincronização de docs/CI. |

*Actualize esta tabela sempre que a meta ou a baseline mudarem de forma relevante.*