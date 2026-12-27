# SPDX-License-Identifier: GPL-2.0-only
"""Testes da página de estatísticas da galeria (/gallery/stats)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app import db
from app.gallery.stats import collect_gallery_stats
from app.models import GalleryImage, Location, User
from app.timezone_utils import utc_now_naive


def create_user(app, username, email, timezone_name=None):
    """Cria um utilizador de teste com localização opcional (fuso horário)."""
    with app.app_context():
        u = User(username=username, email=email)
        u.set_password("pass123")
        if timezone_name:
            loc = Location(
                name=f"Local-{username}",
                latitude=38.7,
                longitude=-9.1,
                timezone=timezone_name,
            )
            db.session.add(loc)
            db.session.flush()
            u.default_location_id = loc.id
        db.session.add(u)
        db.session.commit()
        return u.id


def test_stats_page_requires_login(client):
    """A página de estatísticas da galeria exige autenticação."""
    resp = client.get("/gallery/stats")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers["Location"]
    resp = client.get("/gallery/stats.json")
    assert resp.status_code == 302


def test_stats_totals_and_json(client, app):
    """Os totais e o JSON agregam apenas os dados do utilizador autenticado."""
    u_id = create_user(app, "gstats_user", "gstats@example.com")
    client.post("/auth/login", data={"username": "gstats_user", "password": "pass123"})

    now = utc_now_naive()
    with app.app_context():
        db.session.add_all(
            [
                # Duas imagens resolvidas com alvo nomeado e exposições.
                GalleryImage(
                    filename="a.fits",
                    filepath="/tmp/a.fits",
                    user_id=u_id,
                    target_name="M31",
                    exposure_time=300.0,
                    plate_solved=True,
                    backup_status=True,
                    captured_at=now,
                ),
                GalleryImage(
                    filename="b.fits",
                    filepath="/tmp/b.fits",
                    user_id=u_id,
                    target_name="M31",
                    exposure_time=120.0,
                    plate_solved=True,
                    captured_at=now - timedelta(days=1),
                ),
                # Imagem sem solve, sem backup e sem alvo (conta só no total).
                GalleryImage(
                    filename="c.fits",
                    filepath="/tmp/c.fits",
                    user_id=u_id,
                    plate_solved=False,
                    backup_status=False,
                ),
            ]
        )
        db.session.commit()

    resp = client.get("/gallery/stats")
    assert resp.status_code == 200
    assert b"stats_total_images" in resp.data
    assert b"stats_no_images" in resp.data

    resp = client.get("/gallery/stats.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["total_images"] == 3
    assert payload["plate_solved"] == 2
    assert payload["solved_pct"] == 66.7
    assert payload["backed_up"] == 1
    assert payload["total_exposure_seconds"] == 420.0
    assert len(payload["monthly"]) == 12
    now_local = datetime.now(ZoneInfo("Europe/Lisbon"))
    assert payload["monthly"][-1]["key"] == f"{now_local.year:04d}-{now_local.month:02d}"
    # Topo de alvos por contagem (a imagem sem alvo fica de fora).
    assert payload["top_targets"] == [{"target": "M31", "count": 2}]


def test_stats_empty_user(client, app):
    """Utilizador sem imagens vê totais a zero e a série mensal vazia."""
    create_user(app, "gstats_vazio", "gvazio@example.com")
    client.post("/auth/login", data={"username": "gstats_vazio", "password": "pass123"})

    resp = client.get("/gallery/stats.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["total_images"] == 0
    assert payload["plate_solved"] == 0
    assert payload["solved_pct"] == 0.0
    assert payload["backed_up"] == 0
    assert payload["total_exposure_seconds"] == 0.0
    assert payload["top_targets"] == []
    assert len(payload["monthly"]) == 12
    assert all(entry["count"] == 0 for entry in payload["monthly"])

    resp = client.get("/gallery/stats")
    assert resp.status_code == 200
    assert b"stats_no_images" in resp.data


def test_stats_isolated_per_user(client, app):
    """As estatísticas de um utilizador não incluem dados de outros."""
    create_user(app, "gstats_um", "gum@example.com")
    other_id = create_user(app, "gstats_outro", "goutro@example.com")
    with app.app_context():
        db.session.add(
            GalleryImage(
                filename="x.fits",
                filepath="/tmp/x.fits",
                user_id=other_id,
                target_name="M42",
                plate_solved=True,
            )
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "gstats_um", "password": "pass123"})
    resp = client.get("/gallery/stats.json")
    payload = resp.get_json()
    assert payload["total_images"] == 0
    assert payload["top_targets"] == []


def test_stats_monthly_uses_captured_at_with_created_at_fallback(app):
    """A série mensal usa ``captured_at``; sem ele, recorre a ``created_at``."""
    u_id = create_user(app, "gstats_datas", "gdatas@example.com")
    # Data de captura dentro da janela dos últimos 12 meses (robusto à data
    # de execução dos testes).
    moment = utc_now_naive() - timedelta(days=30)
    with app.app_context():
        db.session.add_all(
            [
                # Com captured_at: conta pelo mês da captura.
                GalleryImage(
                    filename="t.fits",
                    filepath="/tmp/t.fits",
                    user_id=u_id,
                    captured_at=moment,
                ),
                # Sem captured_at: created_at (agora) é o recurso.
                GalleryImage(filename="c.fits", filepath="/tmp/c.fits", user_id=u_id),
            ]
        )
        db.session.commit()

        stats = collect_gallery_stats(u_id, ZoneInfo("Asia/Tokyo"))

    # As duas imagens contam na série (nenhuma fica fora por falta de data):
    # o coalesce(captured_at, created_at) cobre todo o histórico.
    assert sum(entry["count"] for entry in stats["monthly"]) == 2


def test_stats_top_targets_limit_and_order(app):
    """O gráfico de alvos limita ao topo de 10, ordenado por contagem."""
    u_id = create_user(app, "gstats_topo", "gtopo@example.com")
    now = utc_now_naive()
    with app.app_context():
        rows = []
        for i in range(12):
            target = f"Alvo-{i:02d}"
            for _ in range(i + 1):  # Alvo-11 tem 12 imagens, Alvo-00 tem 1.
                rows.append(
                    GalleryImage(
                        filename=f"{target}-{i}.fits",
                        filepath=f"/tmp/{target}-{i}.fits",
                        user_id=u_id,
                        target_name=target,
                        captured_at=now,
                    )
                )
        db.session.add_all(rows)
        db.session.commit()

        stats = collect_gallery_stats(u_id, ZoneInfo("Europe/Lisbon"))

    assert len(stats["top_targets"]) == 10
    counts = [entry["count"] for entry in stats["top_targets"]]
    assert counts == sorted(counts, reverse=True)
    assert stats["top_targets"][0]["target"] == "Alvo-11"
    # O total de imagens não é limitado pelo topo.
    assert stats["total_images"] == sum(range(1, 13))


def test_stats_solved_pct_zero_when_no_images(app):
    """Sem imagens o percentagem resolvida é 0.0 (sem divisão por zero)."""
    u_id = create_user(app, "gstats_pct", "gpct@example.com")
    stats = collect_gallery_stats(u_id, ZoneInfo("Europe/Lisbon"))
    assert stats["solved_pct"] == 0.0
