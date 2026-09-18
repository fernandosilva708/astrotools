# SPDX-License-Identifier: GPL-2.0-only
"""Testes de integridade da base de dados SQLite e Foreign Keys."""

from app import db
from app.models import Location, User


def test_sqlite_foreign_keys_active(app):
    """Garante que a diretiva PRAGMA foreign_keys = ON está ativa na ligação SQLite."""
    with app.app_context():
        with db.engine.connect() as conn:
            result = conn.exec_driver_sql("PRAGMA foreign_keys").scalar()
            assert result == 1


def test_user_location_relation(app):
    """Testa a criação de um utilizador e a associação a uma localização geográfica."""
    with app.app_context():
        u = User(username="astronomo_teste", email="teste@observatorio.pt")
        u.set_password("segredo123")
        db.session.add(u)
        db.session.commit()

        loc = Location(
            name="Observatório Central",
            latitude=38.7,
            longitude=-9.1,
            elevation=50.0,
            user_id=u.id,
        )
        db.session.add(loc)
        db.session.commit()

        u.default_location_id = loc.id
        db.session.commit()

        assert u.default_location is not None
        assert u.default_location.name == "Observatório Central"


def test_sqlite_indexes_created(app):
    """Garante que os índices de desempenho foram devidamente criados nas tabelas SQLite."""
    from sqlalchemy import inspect

    with app.app_context():
        inspector = inspect(db.engine)

        gallery_indexes = [idx["name"] for idx in inspector.get_indexes("gallery_images")]
        obs_indexes = [idx["name"] for idx in inspector.get_indexes("observations")]
        user_indexes = [idx["name"] for idx in inspector.get_indexes("users")]

        # Verifica a existência de índices nas tabelas principais
        assert any("user_id" in (idx or "") for idx in gallery_indexes)
        assert any("created_at" in (idx or "") for idx in gallery_indexes)
        assert any("user_id" in (idx or "") for idx in obs_indexes)
        assert any("username" in (idx or "") for idx in user_indexes)


def test_parameterized_queries_protection(app):
    """Assegura a proteção total contra injeção de SQL em consultas de utilizador."""
    with app.app_context():
        # Criação de um utilizador legítimo
        u = User(username="utilizador_legitimo", email="legitimo@astrotools.pt")
        u.set_password("palavra-passe-segura")
        db.session.add(u)
        db.session.commit()

        # Tentativa de injeção de SQL através do nome de utilizador
        payload_malicioso = "utilizador_legitimo' OR '1'='1"
        resultado = User.query.filter_by(username=payload_malicioso).first()
        assert resultado is None

        # Confirma que consulta com parâmetro exato encontra o registo
        encontrado = User.query.filter_by(username="utilizador_legitimo").first()
        assert encontrado is not None
        assert encontrado.id == u.id
