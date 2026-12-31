# SPDX-License-Identifier: GPL-2.0-only
"""Testes da housekeeping da base de dados (app/maintenance.py + CLI).

Cobre:
* purga de cache expirada (só remove o que expirou);
* purga global de eventos do rate limiter (ramos SQLite e memória);
* retenção de sessões de backup (só terminadas e antigas);
* retenção de jobs (só jobs por recurso terminados e antigos; singletons e
  jobs em execução preservados);
* modo dry-run (conta sem apagar);
* relatório do orquestrador e idempotência;
* CLI scripts/maintenance.py.
"""

import importlib.util
import time
from datetime import timedelta
from pathlib import Path

import pytest

from app import db
from app.jobs import ExternalCacheService, utc_now_naive
from app.maintenance import (
    DEFAULT_JOB_RETENTION_DAYS,
    checkpoint_wal,
    prune_expired_cache,
    prune_finished_jobs,
    prune_old_sessions,
    prune_rate_limit_events,
    run_maintenance,
    vacuum_database,
)
from app.models import BackgroundJob, BackupSession, ExternalCache
from app.security import SlidingWindowRateLimiter

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "maintenance.py"


@pytest.fixture
def mem_limiter(monkeypatch):
    """Rate limiter fresco em memória, injetado no módulo de manutenção.

    O singleton global pode estar ligado a um ficheiro SQLite por outros
    testes da suite (o limiter é partilhado entre apps); este fixture torna
    os testes de manutenção independentes da ordem de execução.
    """
    limiter = SlidingWindowRateLimiter()  # sem init_app: caminho em memória
    monkeypatch.setattr("app.maintenance.rate_limiter", limiter)
    return limiter


# ---------------------------------------------------------------------------
# Cache externa
# ---------------------------------------------------------------------------


def test_prune_cache_remove_apenas_expiradas(app):
    """Entradas expiradas são apagadas; entradas válidas permanecem."""
    agora = utc_now_naive()
    with app.app_context():
        db.session.add_all(
            [
                ExternalCache(
                    cache_key="cache:expirada-1",
                    payload="{}",
                    fetched_at=agora - timedelta(days=2),
                    expires_at=agora - timedelta(days=1),
                ),
                ExternalCache(
                    cache_key="cache:expirada-2",
                    payload="{}",
                    fetched_at=agora - timedelta(days=2),
                    expires_at=agora - timedelta(hours=1),
                ),
                ExternalCache(
                    cache_key="cache:valida",
                    payload="{}",
                    fetched_at=agora,
                    expires_at=agora + timedelta(hours=1),
                ),
            ]
        )
        db.session.commit()

        removidas = prune_expired_cache()
        assert removidas == 2
        restantes = {row[0] for row in db.session.query(ExternalCache.cache_key).all()}
        assert restantes == {"cache:valida"}

        # Segunda execução: nada a apagar (idempotente).
        assert prune_expired_cache() == 0


def test_prune_cache_dry_run_nao_apaga(app):
    """Em dry-run a contagem é devolvida mas as linhas ficam na BD."""
    agora = utc_now_naive()
    with app.app_context():
        db.session.add(
            ExternalCache(
                cache_key="cache:dry",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(days=1),
            )
        )
        db.session.commit()

        assert prune_expired_cache(dry_run=True) == 1
        assert ExternalCache.query.filter_by(cache_key="cache:dry").count() == 1


def test_prune_cache_sem_contexto_devolve_zero():
    """Fora de contexto de aplicação, o serviço não rebenta (devolve 0)."""
    assert ExternalCacheService.prune_expired() == 0


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------


def test_rate_prune_sqlite_remove_eventos_antigos(tmp_path):
    """No caminho SQLite, só os eventos mais antigos que a retenção são apagados."""
    db_path = tmp_path / "rate_maintenance.db"
    limiter = SlidingWindowRateLimiter()
    from flask import Flask

    limiter.init_app(Flask(__name__), f"sqlite:///{db_path}")
    # O init_app liga a BD; o assert ajuda o verificador de tipos (o atributo
    # é declarado como Connection | None).
    assert limiter._db_conn is not None
    conn = limiter._db_conn
    try:
        # Dois eventos recentes (através do caminho real de verificação).
        assert limiter.check("chave-a", limit=10, window_seconds=60)[0] is True
        assert limiter.check("chave-b", limit=10, window_seconds=60)[0] is True

        # Um evento antigo inserido diretamente (ts de 30 dias atrás).
        antigo = time.time() - 30 * 86400
        with limiter._lock:
            conn.execute(
                "INSERT INTO rate_limit_events (key, ts) VALUES (?, ?)",
                ("chave-antiga", antigo),
            )
            conn.commit()

        # Retenção de 7 dias: apaga o evento antigo, mantém os recentes.
        removidos = limiter.prune_events(7 * 86400)
        assert removidos == 1
        with limiter._lock:
            total = conn.execute("SELECT COUNT(*) FROM rate_limit_events").fetchone()[0]
        assert total == 2

        # Idempotente: nova purga não apaga nada.
        assert limiter.prune_events(7 * 86400) == 0
    finally:
        limiter.close()


def test_rate_prune_memoria_remove_buckets_antigos(mem_limiter):
    """No caminho em memória, os timestamps antigos são removidos dos deques."""
    bucket = mem_limiter._events["chave-manutencao"]
    bucket.append(time.monotonic() - 30 * 86400)  # antigo
    bucket.append(time.monotonic() - 20 * 86400)  # antigo
    bucket.append(time.monotonic())  # recente

    removidos = mem_limiter.prune_events(7 * 86400)
    assert removidos == 2
    assert len(bucket) == 1


def test_prune_rate_limit_events_via_modulo_memoria(app, mem_limiter):
    """O helper de manutenção conta (dry-run) e apaga no modo memória."""
    with app.app_context():
        bucket = mem_limiter._events["chave-modulo"]
        bucket.append(time.monotonic() - 30 * 86400)
        bucket.append(time.monotonic())

        assert prune_rate_limit_events(retention_days=7, dry_run=True) == 1
        # Dry-run não altera nada.
        assert len(bucket) == 2

        assert prune_rate_limit_events(retention_days=7) == 1
        assert len(bucket) == 1


def test_prune_rate_limit_events_retencao_zero_desliga(app):
    """Retenção 0 desliga a purga (devolve 0 sem tocar nos dados)."""
    with app.app_context():
        assert prune_rate_limit_events(retention_days=0) == 0


# ---------------------------------------------------------------------------
# Sessões de backup
# ---------------------------------------------------------------------------


def _add_session(status: str, *, finished_at, started_at=None) -> BackupSession:
    sessao = BackupSession(
        status=status,
        triggered_by="test",
        source_path="/tmp/origem",
        remote_dest="remote:dest",
        finished_at=finished_at,
        started_at=started_at or utc_now_naive(),
    )
    db.session.add(sessao)
    return sessao


def test_prune_sessions_remove_terminadas_antigas(app):
    """Só sessões terminadas e mais antigas que a retenção são removidas."""
    agora = utc_now_naive()
    with app.app_context():
        _add_session("completed", finished_at=agora - timedelta(days=200))
        _add_session("failed", finished_at=agora - timedelta(days=190))
        _add_session("completed", finished_at=agora - timedelta(days=10))  # recente
        _add_session("running", finished_at=None)  # nunca termina

        db.session.commit()

        removidas = prune_old_sessions(retention_days=180)
        assert removidas == 2
        restantes = BackupSession.query.order_by(BackupSession.id).all()
        assert len(restantes) == 2
        assert {s.status for s in restantes} == {"completed", "running"}
        # A sessão recente é a completed que sobrou.
        assert all(
            s.finished_at is None or s.finished_at > agora - timedelta(days=180) for s in restantes
        )


def test_prune_sessions_dry_run(app):
    agora = utc_now_naive()
    with app.app_context():
        _add_session("completed", finished_at=agora - timedelta(days=300))
        db.session.commit()
        assert prune_old_sessions(retention_days=180, dry_run=True) == 1
        assert BackupSession.query.count() == 1


def test_prune_sessions_retencao_zero_nao_apaga(app):
    agora = utc_now_naive()
    with app.app_context():
        _add_session("completed", finished_at=agora - timedelta(days=9999))
        db.session.commit()
        assert prune_old_sessions(retention_days=0) == 0
        assert BackupSession.query.count() == 1


# ---------------------------------------------------------------------------
# Jobs em background
# ---------------------------------------------------------------------------


def _add_job(resource_key: str, *, running: bool, finished_at) -> BackgroundJob:
    job = BackgroundJob(
        job_type="teste",
        resource_key=resource_key,
        running=running,
        status="completed" if not running else "running",
        finished_at=finished_at,
    )
    db.session.add(job)
    return job


def test_prune_jobs_preserva_singletons_e_running(app):
    """Jobs por recurso antigos são apagados; singletons e activos ficam."""
    agora = utc_now_naive()
    antigo = agora - timedelta(days=DEFAULT_JOB_RETENTION_DAYS + 30)
    recente = agora - timedelta(days=2)
    with app.app_context():
        _add_job("plate_solve:101", running=False, finished_at=antigo)  # apagar
        _add_job("plate_solve:102", running=False, finished_at=recente)  # manter (recente)
        _add_job("plate_solve:103", running=True, finished_at=None)  # manter (activo)
        _add_job("rclone_backup", running=False, finished_at=antigo)  # singleton: manter
        _add_job("backup_database", running=False, finished_at=antigo)  # singleton: manter
        db.session.commit()

        removidos = prune_finished_jobs(retention_days=90)
        assert removidos == 1
        chaves = {j.resource_key for j in BackgroundJob.query.all()}
        assert chaves == {
            "plate_solve:102",
            "plate_solve:103",
            "rclone_backup",
            "backup_database",
        }


def test_prune_jobs_dry_run(app):
    agora = utc_now_naive()
    with app.app_context():
        _add_job("plate_solve:201", running=False, finished_at=agora - timedelta(days=400))
        db.session.commit()
        assert prune_finished_jobs(retention_days=90, dry_run=True) == 1
        assert BackgroundJob.query.filter_by(resource_key="plate_solve:201").count() == 1


def test_prune_jobs_retencao_zero_desliga(app):
    agora = utc_now_naive()
    with app.app_context():
        _add_job("plate_solve:301", running=False, finished_at=agora - timedelta(days=9999))
        db.session.commit()
        assert prune_finished_jobs(retention_days=0) == 0


# ---------------------------------------------------------------------------
# Orquestrador + WAL/VACUUM
# ---------------------------------------------------------------------------


def test_run_maintenance_relatorio_e_idempotencia(app, mem_limiter):
    """O relatório agrega todas as categorias e uma 2.ª execução apaga 0."""
    agora = utc_now_naive()
    with app.app_context():
        db.session.add(
            ExternalCache(
                cache_key="cache:run",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(days=1),
            )
        )
        _add_session("completed", finished_at=agora - timedelta(days=400))
        _add_job("plate_solve:401", running=False, finished_at=agora - timedelta(days=400))
        db.session.commit()

        relatorio = run_maintenance(checkpoint=False)
        assert relatorio["dry_run"] is False
        assert relatorio["checkpoint"] is None
        assert relatorio["deleted"]["external_cache"] == 1
        assert relatorio["deleted"]["backup_sessions"] == 1
        assert relatorio["deleted"]["background_jobs"] == 1
        # Sem eventos de rate limit no modo memória limpo.
        assert relatorio["deleted"]["rate_limit_events"] == 0

        segundo = run_maintenance(checkpoint=False)
        assert all(valor == 0 for valor in segundo["deleted"].values())


def test_run_maintenance_dry_run_nao_escreve(app, mem_limiter):
    agora = utc_now_naive()
    with app.app_context():
        db.session.add(
            ExternalCache(
                cache_key="cache:dry-run",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(days=1),
            )
        )
        _add_session("completed", finished_at=agora - timedelta(days=400))
        db.session.commit()

        relatorio = run_maintenance(dry_run=True, checkpoint=False)
        assert relatorio["dry_run"] is True
        assert relatorio["checkpoint"] is None
        assert relatorio["deleted"]["external_cache"] == 1
        assert relatorio["deleted"]["backup_sessions"] == 1
        # Nada foi apagado.
        assert ExternalCache.query.count() == 1
        assert BackupSession.query.count() == 1


def test_run_maintenance_categorias_selecionadas(app):
    """Flags desligadas excluem categorias do relatório."""
    with app.app_context():
        relatorio = run_maintenance(
            cache=False,
            rate_limits=False,
            sessions=False,
            jobs=False,
            checkpoint=False,
        )
        assert relatorio["deleted"] == {}


def test_checkpoint_wal_devolve_estado(app):
    """O checkpoint WAL é best-effort e devolve sempre um dict com ok."""
    with app.app_context():
        resultado = checkpoint_wal()
        assert "ok" in resultado
        # Em SQLite (incl. :memory:) o PRAGMA não deve falhar.
        assert resultado["ok"] is True


def test_vacuum_database_funciona(app):
    """VACUUM corre em modo autocommit sem rebentar a sessão."""
    with app.app_context():
        assert vacuum_database() is True
        # A sessão continua utilizável após o VACUUM.
        assert db.session.execute(db.text("SELECT 1")).scalar() == 1


# ---------------------------------------------------------------------------
# CLI scripts/maintenance.py
# ---------------------------------------------------------------------------


@pytest.fixture
def maintenance_cli():
    spec = importlib.util.spec_from_file_location("maintenance_script", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_prune_dry_run(maintenance_cli, app, mem_limiter, capsys):
    with app.app_context():
        agora = utc_now_naive()
        db.session.add(
            ExternalCache(
                cache_key="cache:cli",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(days=1),
            )
        )
        db.session.commit()

    # O script cria a sua própria app; injeta-se a app de teste.
    maintenance_cli.create_app = lambda *_a, **_k: app
    codigo = maintenance_cli.main(["prune", "--dry-run", "--no-checkpoint"])
    assert codigo == 0
    saida = capsys.readouterr().out
    assert "dry-run" in saida
    assert "cache expirada: 1" in saida

    # Dry-run: a entrada continua lá.
    with app.app_context():
        assert ExternalCache.query.filter_by(cache_key="cache:cli").count() == 1


def test_cli_checkpoint(maintenance_cli, app, capsys):
    maintenance_cli.create_app = lambda *_a, **_k: app
    codigo = maintenance_cli.main(["checkpoint"])
    assert codigo == 0
    assert "checkpoint" in capsys.readouterr().out.lower()


def test_cli_json(maintenance_cli, app, mem_limiter, capsys):
    maintenance_cli.create_app = lambda *_a, **_k: app
    codigo = maintenance_cli.main(["prune", "--dry-run", "--json", "--no-checkpoint"])
    assert codigo == 0
    import json

    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert "deleted" in payload
