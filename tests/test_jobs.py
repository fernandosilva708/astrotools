# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos serviços de tarefas em segundo plano e cache externo (app/jobs.py).

Cobre os caminhos de tolerância a falhas: ausência de contexto de aplicação,
falhas de BD engolidas com rollback, recuperação de jobs obsoletos e cache
expirado/corrompido.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from app import db
from app.jobs import BackgroundJobService, ExternalCacheService
from app.models import BackgroundJob, ExternalCache

JOB_KEY = "jobs-test:key"


def test_update_progress_sem_contexto_devolve_silenciosamente():
    """Fora de contexto de aplicação, update_progress não faz nada nem rebenta.

    Nota: este teste não usa a fixture ``app`` porque ela corre dentro de um
    contexto de aplicação ativo — precisamente o que se quer excluir.
    """
    assert BackgroundJobService.update_progress("chave-qualquer") is None


def test_finish_sem_contexto_devolve_silenciosamente():
    """Fora de contexto de aplicação, finish não faz nada nem rebenta."""
    assert BackgroundJobService.finish("chave-qualquer") is None


def test_acquire_com_integrity_error_de_corrida_devolve_none(app):
    """Duas inserções simultâneas: a segunda (IntegrityError) faz rollback e devolve None.

    O caminho de corrida (linhas do ``except IntegrityError`` em ``acquire``)
    depende do agendamento dos threads nos testes de concorrência, por isso é
    forçado de forma determinística aqui.
    """
    from sqlalchemy.exc import IntegrityError

    with app.app_context():
        # O primeiro commit (INSERT) falha como se outro processo tivesse
        # inserido a linha primeiro; o commit subsequente (UPDATE) é aceite.
        with patch.object(
            db.session,
            "commit",
            side_effect=[
                IntegrityError("dup", None, RuntimeError("unicidade violada")),
                None,
            ],
        ):
            job = BackgroundJobService.acquire(job_type="corrida", resource_key="jobs-test:corrida")
        # Sem linha na BD (o INSERT foi revertido), o UPDATE não apanha nada.
        assert job is None
        assert BackgroundJob.query.filter_by(resource_key="jobs-test:corrida").first() is None


def test_update_progress_actualiza_heartbeat_mensagem_e_contador(app):
    """Com um job activo, o heartbeat, a mensagem (truncada) e o contador são gravados."""
    with app.app_context():
        job = BackgroundJobService.acquire(
            job_type="teste", resource_key=JOB_KEY, initial_result="Em curso..."
        )
        assert job is not None
        BackgroundJobService.update_progress(JOB_KEY, last_result="x" * 600, last_count=7)
        db.session.refresh(job)
        assert job.last_count == 7
        assert job.last_result == "x" * 512
        assert job.running is True


def test_update_progress_sem_job_nao_commita(app):
    """Se o job não existe, rowcount é 0 e não há commit (nem erro)."""
    with app.app_context():
        BackgroundJobService.update_progress("chave-inexistente", last_count=1)
        assert BackgroundJob.query.filter_by(resource_key="chave-inexistente").first() is None


def test_update_progress_falha_de_bd_rollback_e_engolida(app):
    """Uma falha na execução é registada e faz rollback, sem propagar."""
    with app.app_context():
        job = BackgroundJobService.acquire(
            job_type="teste", resource_key=JOB_KEY, initial_result="Em curso..."
        )
        assert job is not None

        fake_db = MagicMock()
        fake_db.session.execute.side_effect = RuntimeError("BD indisponível")
        with patch("app.jobs.db", fake_db):
            BackgroundJobService.update_progress(JOB_KEY, last_result="progresso")
        fake_db.session.rollback.assert_called_once()

        # O job real continua activo (o mock nunca chegou à BD).
        db.session.refresh(job)
        assert job.running is True


def test_finish_falha_de_bd_rollback_e_engolida(app):
    """Uma falha ao finalizar é registada e faz rollback, sem propagar."""
    with app.app_context():
        fake_db = MagicMock()
        fake_db.session.execute.side_effect = RuntimeError("BD indisponível")
        with patch("app.jobs.db", fake_db):
            BackgroundJobService.finish(JOB_KEY, status="completed")
        fake_db.session.rollback.assert_called_once()


def test_get_status_recupera_job_obsoleto(app):
    """Um job com heartbeat antigo é recuperado e o estado devolvido já é o novo."""
    with app.app_context():
        job = BackgroundJobService.acquire(
            job_type="teste", resource_key=JOB_KEY, initial_result="Em curso..."
        )
        assert job is not None
        antigo = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
        job.heartbeat_at = antigo
        db.session.commit()

        estado = BackgroundJobService.get_status(
            JOB_KEY,
            default_result="Por defeito",
            stale_after_seconds=3600,
        )
        assert estado["running"] is False
        assert estado["status"] == "stale_recovered"
        assert "interrompida" in (estado["last_result"] or "")


def test_external_cache_expirado_devolve_none(app):
    """Uma entrada com TTL negativo (já expirada) devolve None."""
    with app.app_context():
        ExternalCacheService.set("cache:expirado", {"dados": 1}, ttl_seconds=-10)
        assert ExternalCacheService.get("cache:expirado") is None


def test_external_cache_payload_corrompido_devolve_none(app):
    """Payload não-JSON na BD devolve None em vez de rebentar."""
    agora = datetime.now(UTC).replace(tzinfo=None)
    with app.app_context():
        db.session.add(
            ExternalCache(
                cache_key="cache:corrompido",
                payload="{{{não é json}}}",
                fetched_at=agora,
                expires_at=agora + timedelta(hours=1),
            )
        )
        db.session.commit()
        assert ExternalCacheService.get("cache:corrompido") is None


def test_external_cache_roundtrip_e_actualizacao(app):
    """Set/get fazem roundtrip; uma segunda escrita actualiza a mesma chave."""
    with app.app_context():
        ExternalCacheService.set("cache:ok", {"version": 1}, ttl_seconds=900)
        assert ExternalCacheService.get("cache:ok") == {"version": 1}
        ExternalCacheService.set("cache:ok", {"version": 2}, ttl_seconds=900)
        assert ExternalCacheService.get("cache:ok") == {"version": 2}
        # Não criou uma segunda linha.
        assert ExternalCache.query.filter_by(cache_key="cache:ok").count() == 1


def test_external_cache_limpeza_de_expirados(app):
    """Entradas expiradas são apagadas automaticamente; válidas permanecem."""
    agora = datetime.now(UTC).replace(tzinfo=None)
    with app.app_context():
        db.session.add(
            ExternalCache(
                cache_key="cache:antigo",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(days=1),
            )
        )
        db.session.commit()
        ExternalCacheService.set("cache:valido", {"ok": True}, ttl_seconds=900)
        assert ExternalCache.query.filter_by(cache_key="cache:antigo").count() == 0
        assert ExternalCacheService.get("cache:valido") == {"ok": True}
        # Limpeza explícita também devolve a contagem de removidos.
        db.session.add(
            ExternalCache(
                cache_key="cache:outro-antigo",
                payload="{}",
                fetched_at=agora - timedelta(days=2),
                expires_at=agora - timedelta(seconds=1),
            )
        )
        db.session.commit()
        assert ExternalCacheService.cleanup_expired() == 1
