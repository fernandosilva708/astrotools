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

## Histórico

| Data | Suite | Cobertura global | Notas |
|---|---|---|---|
| 23/12/2026 | 188 testes | 74,6% | Baseline inicial (R2-1): `pytest-cov` 7.1.0 instalado, meta de 70% aplicada no CI e no `deploy-rpi.sh`. |

*Actualize esta tabela sempre que a meta ou a baseline mudarem de forma relevante.*