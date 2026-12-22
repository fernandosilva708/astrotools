# SPDX-License-Identifier: GPL-2.0-only
"""Dados base do AstroTools e criação explícita do utilizador administrador.

Este módulo nunca cria credenciais predefinidas. O administrador inicial é
criado apenas quando ADMIN_USERNAME e ADMIN_PASSWORD são fornecidos
explicitamente (ambiente ou ficheiro .env).
"""

import argparse
import os

from sqlalchemy.exc import IntegrityError

from app import create_app, db
from app.models import CelestialObject, Location, User

MIN_ADMIN_PASSWORD_LENGTH = 8

DEFAULT_LOCATIONS = [
    {
        "name": "Lisboa",
        "lat": 38.7223,
        "lon": -9.1393,
        "elev": 45,
        "is_default": True,
        "timezone": "Europe/Lisbon",
    },
    {"name": "Glasgow", "lat": 55.8642, "lon": -4.2518, "elev": 40, "timezone": "Europe/London"},
    {
        "name": "Ilha do Corvo",
        "lat": 39.6728,
        "lon": -31.1144,
        "elev": 36,
        "timezone": "Atlantic/Azores",
    },
    {
        "name": "Sydney",
        "lat": -33.8678,
        "lon": 151.2073,
        "elev": 37,
        "timezone": "Australia/Sydney",
    },
    {
        "name": "Buenos Aires",
        "lat": -34.6037,
        "lon": -58.3816,
        "elev": 25,
        "timezone": "America/Argentina/Buenos_Aires",
    },
    {"name": "Luanda", "lat": -8.8368, "lon": 13.2343, "elev": 73, "timezone": "Africa/Luanda"},
    {
        "name": "Póvoa de Santa Iria",
        "lat": 38.8610,
        "lon": -9.0645,
        "elev": 20,
        "timezone": "Europe/Lisbon",
    },
    {
        "name": "Moimenta da Beira",
        "lat": 40.9851,
        "lon": -7.6177,
        "elev": 697,
        "timezone": "Europe/Lisbon",
    },
    {"name": "Porto", "lat": 41.1579, "lon": -8.6291, "elev": 83, "timezone": "Europe/Lisbon"},
    {"name": "Coimbra", "lat": 40.2033, "lon": -8.4103, "elev": 100, "timezone": "Europe/Lisbon"},
    {"name": "Faro", "lat": 37.0179, "lon": -7.9308, "elev": 8, "timezone": "Europe/Lisbon"},
    {"name": "Évora", "lat": 38.5714, "lon": -7.9096, "elev": 279, "timezone": "Europe/Lisbon"},
    {
        "name": "Funchal (Madeira)",
        "lat": 32.6500,
        "lon": -16.9080,
        "elev": 98,
        "timezone": "Atlantic/Madeira",
    },
    {
        "name": "Ponta Delgada (Açores)",
        "lat": 37.7412,
        "lon": -25.6756,
        "elev": 45,
        "timezone": "Atlantic/Azores",
    },
    {
        "name": "Observatório Alqueva",
        "lat": 38.2667,
        "lon": -7.5333,
        "elev": 200,
        "timezone": "Europe/Lisbon",
    },
    {
        "name": "Serra da Estrela (Torre)",
        "lat": 40.3218,
        "lon": -7.6129,
        "elev": 1993,
        "timezone": "Europe/Lisbon",
    },
]

DEFAULT_OBJECTS = [
    {
        "name": "M31",
        "ra": 0.712,
        "dec": 41.269,
        "category": "DSO",
        "description": "Galáxia de Andromeda",
    },
    {
        "name": "M42",
        "ra": 5.588,
        "dec": -5.391,
        "category": "DSO",
        "description": "Nebulosa de Orion",
    },
    {
        "name": "M45",
        "ra": 3.790,
        "dec": 24.117,
        "category": "DSO",
        "description": "Pleiades",
    },
    {
        "name": "M13",
        "ra": 16.695,
        "dec": 36.460,
        "category": "DSO",
        "description": "Enxame de Hércules",
    },
    {
        "name": "M51",
        "ra": 13.498,
        "dec": 47.195,
        "category": "DSO",
        "description": "Galáxia do Remoinho",
    },
    {
        "name": "M81",
        "ra": 9.926,
        "dec": 69.065,
        "category": "DSO",
        "description": "Galáxia de Bode",
    },
    {
        "name": "M27",
        "ra": 19.993,
        "dec": 22.721,
        "category": "DSO",
        "description": "Nebulosa do Haltere",
    },
    {
        "name": "M57",
        "ra": 18.885,
        "dec": 33.029,
        "category": "DSO",
        "description": "Nebulosa do Anel",
    },
    {
        "name": "M44",
        "ra": 8.667,
        "dec": 19.667,
        "category": "DSO",
        "description": "Enxame da Colmeia",
    },
    {
        "name": "Polaris",
        "ra": 2.530,
        "dec": 89.264,
        "category": "Star",
        "description": "Estrela Polar",
    },
]


def seed_catalog() -> None:
    """Cria ou atualiza os objetos celestes do catálogo base (idempotente)."""
    for obj_info in DEFAULT_OBJECTS:
        obj = CelestialObject.query.filter_by(name=obj_info["name"]).first()
        if not obj:
            obj = CelestialObject(
                name=obj_info["name"],
                ra=obj_info["ra"],
                dec=obj_info["dec"],
                category=obj_info["category"],
                description=obj_info["description"],
            )
            db.session.add(obj)
            db.session.commit()
            print(f"Objeto {obj.name} adicionado ao catálogo.")
        else:
            obj.ra = obj_info["ra"]
            obj.dec = obj_info["dec"]
            obj.category = obj_info["category"]
            obj.description = obj_info["description"]
            db.session.commit()
            print(f"Objeto {obj.name} atualizado.")


def seed_messier_catalog() -> None:
    """Carrega os 110 objetos Messier com magnitude e tamanho (idempotente).

    Os dados vêm de ``app.catalog.messier_entries()`` e são usados pelo
    painel "Esta Noite" para triar alvos por meio de observação e medir o
    progresso do catálogo Messier.
    """
    from app.catalog import messier_entries

    added = 0
    updated = 0
    for entry in messier_entries():
        obj = CelestialObject.query.filter_by(name=entry["name"]).first()
        if not obj:
            obj = CelestialObject(
                name=entry["name"],
                ra=entry["ra"],
                dec=entry["dec"],
                category=entry["category"],
                description=entry["description"],
                magnitude=entry["magnitude"],
                size_arcmin=entry["size_arcmin"],
            )
            db.session.add(obj)
            added += 1
        else:
            obj.ra = entry["ra"]
            obj.dec = entry["dec"]
            obj.category = entry["category"]
            obj.description = entry["description"]
            obj.magnitude = entry["magnitude"]
            obj.size_arcmin = entry["size_arcmin"]
            updated += 1
    db.session.commit()
    print(f"Catálogo Messier: {added} adicionados, {updated} atualizados.")


def seed_locations(user: User) -> None:
    """Cria ou atualiza as localizações predefinidas para um utilizador."""
    default_loc = None
    for loc_info in DEFAULT_LOCATIONS:
        loc = Location.query.filter_by(name=loc_info["name"], user_id=user.id).first()
        if not loc:
            loc = Location(
                name=loc_info["name"],
                latitude=loc_info["lat"],
                longitude=loc_info["lon"],
                elevation=loc_info["elev"],
                timezone=loc_info.get("timezone", "Europe/Lisbon"),
                user_id=user.id,
            )
            db.session.add(loc)
            db.session.commit()
            print(f"Localização {loc.name} adicionada.")
        else:
            loc.latitude = loc_info["lat"]
            loc.longitude = loc_info["lon"]
            loc.elevation = loc_info["elev"]
            loc.timezone = loc_info.get("timezone", "Europe/Lisbon")
            db.session.commit()
            print(f"Localização {loc.name} atualizada com dados precisos.")

        if loc_info.get("is_default"):
            default_loc = loc

    if default_loc and user.default_location_id != default_loc.id:
        user.default_location_id = default_loc.id
        db.session.commit()
        print(f"Localização default definida para {default_loc.name}.")


def create_admin_user(
    username: str, email: str, password: str, allow_update: bool = False
) -> tuple[User, str]:
    """Cria um administrador ou atualiza-o apenas com autorização explícita."""
    username = (username or "").strip()
    email = (email or "").strip()
    if not username or not email or not password:
        raise ValueError("Username, email e palavra-passe do administrador são obrigatórios.")
    if len(password) < MIN_ADMIN_PASSWORD_LENGTH:
        raise ValueError(
            f"A palavra-passe do administrador deve ter pelo menos "
            f"{MIN_ADMIN_PASSWORD_LENGTH} caracteres."
        )

    user = User.query.filter_by(username=username).first()
    email_owner = User.query.filter_by(email=email).first()

    if user is None:
        if email_owner is not None:
            raise ValueError(f"O email '{email}' já está associado a outro utilizador.")
        user = User(username=username, email=email)
        db.session.add(user)
        action = "criado"
    else:
        if not allow_update:
            raise ValueError(
                f"Já existe um utilizador com o username '{username}'. "
                "Use --update-admin para o atualizar explicitamente."
            )
        if email_owner is not None and email_owner.id != user.id:
            raise ValueError(f"O email '{email}' já está associado a outro utilizador.")
        action = "atualizado"

    user.email = email
    user.is_admin = True
    user.set_password(password)
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise ValueError("Não foi possível guardar o administrador: dados duplicados.") from exc
    return user, action


def create_admin_from_env(required: bool = False, allow_update: bool = False) -> User | None:
    """Cria/atualiza o administrador a partir de ADMIN_USERNAME/ADMIN_PASSWORD."""
    username = os.getenv("ADMIN_USERNAME", "").strip()
    password = os.getenv("ADMIN_PASSWORD", "")
    email = os.getenv("ADMIN_EMAIL", "").strip()

    if not username and not password:
        if required:
            raise ValueError(
                "Defina ADMIN_USERNAME e ADMIN_PASSWORD (e opcionalmente ADMIN_EMAIL) "
                "para criar o administrador inicial."
            )
        print("Nenhum administrador criado: ADMIN_USERNAME/ADMIN_PASSWORD não definidos.")
        return None

    if not username or not password:
        raise ValueError("ADMIN_USERNAME e ADMIN_PASSWORD devem ser definidos em conjunto.")
    if not email:
        email = f"{username}@localhost"

    user, action = create_admin_user(username, email, password, allow_update=allow_update)
    print(f"Administrador '{user.username}' {action} com sucesso.")
    return user


def seed(create_admin: bool = False, update_admin: bool = False) -> None:
    """Carrega o catálogo base e, se configurado, cria o administrador e localizações."""
    app = create_app()
    with app.app_context():
        seed_catalog()
        seed_messier_catalog()
        manifest_admin = bool(os.getenv("ADMIN_USERNAME") or os.getenv("ADMIN_PASSWORD"))
        if create_admin or manifest_admin:
            user = create_admin_from_env(required=create_admin, allow_update=update_admin)
            if user is not None:
                seed_locations(user)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Dados base do AstroTools")
    parser.add_argument(
        "--update-admin",
        action="store_true",
        help="Permite atualizar um administrador existente com o mesmo username",
    )
    args = parser.parse_args()
    seed(
        create_admin=bool(os.getenv("ADMIN_USERNAME") or os.getenv("ADMIN_PASSWORD")),
        update_admin=args.update_admin,
    )
