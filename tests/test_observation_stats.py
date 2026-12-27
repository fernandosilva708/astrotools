# SPDX-License-Identifier: GPL-2.0-only
"""Testes da página de estatísticas do diário (/observations/stats)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from app import db
from app.models import GalleryImage, Location, Observation, User
from app.observations.stats import collect_observation_stats
from app.timezone_utils import utc_now_naive
from app.utils import format_exposure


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


def test_format_exposure():
    """A formatação do tempo de exposição é neutra em idioma e lida com None."""
    assert format_exposure(None) == "—"
    assert format_exposure(0) == "—"
    assert format_exposure(-5) == "—"
    assert format_exposure(45) == "45s"
    assert format_exposure(125) == "2m 05s"
    assert format_exposure(3725) == "1h 02m"
    assert format_exposure(3600) == "1h 00m"


def test_stats_page_requires_login(client):
    """A página de estatísticas exige autenticação."""
    resp = client.get("/observations/stats")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers["Location"]
    resp = client.get("/observations/stats.json")
    assert resp.status_code == 302


def test_stats_totals_and_json(client, app):
    """Os totais e o JSON agregam apenas os dados do utilizador autenticado."""
    u_id = create_user(app, "stats_user", "stats@example.com")
    client.post("/auth/login", data={"username": "stats_user", "password": "pass123"})

    now = utc_now_naive()
    with app.app_context():
        # Três observações: M31×2, M42×1 (uma sem data).
        db.session.add_all(
            [
                Observation(target="M31", observed_at=now, user_id=u_id),
                Observation(target="M31", observed_at=now - timedelta(days=1), user_id=u_id),
                Observation(target="M42", observed_at=None, user_id=u_id),
            ]
        )
        # Duas imagens com exposições de 120 s e 60 s.
        db.session.add_all(
            [
                GalleryImage(
                    filename="a.fits", filepath="/tmp/a.fits", user_id=u_id, exposure_time=120.0
                ),
                GalleryImage(
                    filename="b.fits", filepath="/tmp/b.fits", user_id=u_id, exposure_time=60.0
                ),
            ]
        )
        db.session.commit()

    # Página: cartões pintados no servidor com os totais.
    resp = client.get("/observations/stats")
    assert resp.status_code == 200
    assert b"stats_total_observations" in resp.data
    assert b"stats_no_data" in resp.data

    # JSON: agregados correctos e série mensal de 12 meses terminada no mês
    # local corrente.
    resp = client.get("/observations/stats.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["total_observations"] == 3
    assert payload["total_images"] == 2
    assert payload["total_exposure_seconds"] == 180.0
    assert payload["distinct_targets"] == 2
    assert len(payload["monthly"]) == 12
    # A série termina no mês corrente (mais recente por último).
    now_local = datetime.now(ZoneInfo("Europe/Lisbon"))
    assert payload["monthly"][-1]["key"] == f"{now_local.year:04d}-{now_local.month:02d}"
    assert payload["monthly"][0]["count"] == 0
    # Topo de alvos por contagem, empates alfabéticos.
    assert payload["top_targets"] == [
        {"target": "M31", "count": 2},
        {"target": "M42", "count": 1},
    ]


def test_stats_empty_user(client, app):
    """Utilizador sem dados vê totais a zero e a série mensal vazia."""
    create_user(app, "stats_vazio", "vazio@example.com")
    client.post("/auth/login", data={"username": "stats_vazio", "password": "pass123"})

    resp = client.get("/observations/stats.json")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["total_observations"] == 0
    assert payload["total_images"] == 0
    assert payload["total_exposure_seconds"] == 0.0
    assert payload["distinct_targets"] == 0
    assert payload["top_targets"] == []
    assert len(payload["monthly"]) == 12
    assert all(entry["count"] == 0 for entry in payload["monthly"])

    # A página continua a responder 200 com a mensagem "sem dados".
    resp = client.get("/observations/stats")
    assert resp.status_code == 200
    assert b"stats_no_data" in resp.data


def test_stats_isolated_per_user(client, app):
    """As estatísticas de um utilizador não incluem dados de outros."""
    create_user(app, "stats_um", "um@example.com")
    other_id = create_user(app, "stats_outro", "outro@example.com")
    with app.app_context():
        db.session.add(Observation(target="M31", observed_at=utc_now_naive(), user_id=other_id))
        db.session.add(GalleryImage(filename="x.fits", filepath="/tmp/x.fits", user_id=other_id))
        db.session.commit()

    client.post("/auth/login", data={"username": "stats_um", "password": "pass123"})
    resp = client.get("/observations/stats.json")
    payload = resp.get_json()
    assert payload["total_observations"] == 0
    assert payload["total_images"] == 0
    assert payload["top_targets"] == []


def test_stats_monthly_uses_user_timezone(app):
    """A agregação mensal usa o fuso da localização do utilizador.

    A observação é agrupada no mês do fuso local de cada utilizador: o
    instantâneo é o mesmo, mas o mês resultante pode diferir entre fusos.
    """
    tokyo_id = create_user(app, "stats_tokyo", "tokyo@example.com", "Asia/Tokyo")
    lisbon_id = create_user(app, "stats_lisboa", "lisboa@example.com", "Europe/Lisbon")
    moment = utc_now_naive()

    with app.app_context():
        db.session.add_all(
            [
                Observation(target="M31", observed_at=moment, user_id=tokyo_id),
                Observation(target="M31", observed_at=moment, user_id=lisbon_id),
            ]
        )
        db.session.commit()

        tokyo_stats = collect_observation_stats(tokyo_id, ZoneInfo("Asia/Tokyo"))
        lisbon_stats = collect_observation_stats(lisbon_id, ZoneInfo("Europe/Lisbon"))

    def month_key_of(tz_name):
        local_dt = moment.replace(tzinfo=UTC).astimezone(ZoneInfo(tz_name))
        return f"{local_dt.year:04d}-{local_dt.month:02d}"

    def count_for(stats, key):
        return next(entry["count"] for entry in stats["monthly"] if entry["key"] == key)

    # Cada observação conta exactamente uma vez, no mês do fuso local.
    assert count_for(tokyo_stats, month_key_of("Asia/Tokyo")) == 1
    assert count_for(lisbon_stats, month_key_of("Europe/Lisbon")) == 1


def test_stats_top_targets_limit(app):
    """O gráfico de alvos limita ao topo de 10, ordenado por contagem."""
    u_id = create_user(app, "stats_topo", "topo@example.com")
    now = utc_now_naive()
    with app.app_context():
        rows = []
        for i in range(12):
            target = f"Alvo-{i:02d}"
            repeats = i + 1  # Alvo-11 tem 12 observações, Alvo-00 tem 1.
            for _ in range(repeats):
                rows.append(Observation(target=target, observed_at=now, user_id=u_id))
        db.session.add_all(rows)
        db.session.commit()

        stats = collect_observation_stats(u_id, ZoneInfo("Europe/Lisbon"))

    assert len(stats["top_targets"]) == 10
    # Ordem por contagem descendente (mais observado primeiro).
    counts = [entry["count"] for entry in stats["top_targets"]]
    assert counts == sorted(counts, reverse=True)
    assert stats["top_targets"][0]["target"] == "Alvo-11"
    # O total de observações não é limitado pelo topo.
    assert stats["total_observations"] == sum(range(1, 13))
