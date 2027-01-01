# SPDX-License-Identifier: GPL-2.0-only
"""API JSON autenticada de sincronização com o cliente Android.

Fluxo:
1. ``POST /api/sync/login`` com ``username``/``password`` devolve um Bearer
   token (guardado apenas como hash SHA-256 em ``sync_tokens``).
2. ``GET /api/sync/pull?since=<ISO-8601>`` devolve observações e metadados de
   imagens do utilizador alterados depois de ``since``, mais ``server_time``.
3. ``POST /api/sync/push`` faz upsert de observações e imagens do utilizador.

Sem tombstones nesta versão: eliminações não são propagadas.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from hashlib import sha256

from flask import Blueprint, jsonify, request
from sqlalchemy import and_, or_

from app import db
from app.models import GalleryImage, Observation, SyncToken, User, utc_now

sync_bp = Blueprint("sync", __name__)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _parse_dt(value):
    """Aceita ISO-8601 (com/sem Z/fuso) ou epoch em segundos/milissegundos."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if abs(value) > 1e11 else float(value)
        return datetime.fromtimestamp(seconds, UTC)
    if not isinstance(value, str):
        raise ValueError("Data inválida.")
    text = value.strip()
    try:
        number = float(text)
    except ValueError:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return _parse_dt(number)


def _token_hash(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def _auth_user():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token:
        return None
    record = SyncToken.query.filter_by(token_hash=_token_hash(token)).first()
    if record is None:
        return None
    record.last_used_at = utc_now()
    db.session.commit()
    return db.session.get(User, record.user_id)


def _unauthorized():
    return jsonify(error="Autenticação necessária.", error_key="sync_unauthorized"), 401


def _observation_payload(obs: Observation) -> dict:
    return {
        "id": obs.id,
        "target": obs.target,
        "notes": obs.notes,
        "observed_at": _iso(obs.observed_at),
        "ra": obs.ra,
        "dec": obs.dec,
        "created_at": _iso(obs.created_at),
        "updated_at": _iso(obs.updated_at or obs.created_at),
    }


def _image_payload(image: GalleryImage) -> dict:
    return {
        "id": image.id,
        "filename": image.filename,
        "title": image.title,
        "description": image.description,
        "filepath": image.filepath,
        "ra": image.ra,
        "dec": image.dec,
        "plate_solved": bool(image.plate_solved),
        "observation_id": image.observation_id,
        "target_name": image.target_name,
        "exposure_time": image.exposure_time,
        "gain": image.gain,
        "captured_at": _iso(image.captured_at),
        "backup_status": bool(image.backup_status),
        "created_at": _iso(image.created_at),
        "updated_at": _iso(image.updated_at or image.created_at),
    }


@sync_bp.post("/login")
def sync_login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify(error="Credenciais em falta.", error_key="sync_credentials_missing"), 400
    user = User.query.filter_by(username=username).first()
    if user is None or not user.check_password(password):
        return jsonify(error="Credenciais inválidas.", error_key="sync_invalid_credentials"), 401
    token = secrets.token_urlsafe(32)
    record = SyncToken(user_id=user.id, token_hash=_token_hash(token))
    db.session.add(record)
    db.session.commit()
    return jsonify(
        token=token,
        user={"id": user.id, "username": user.username, "email": user.email},
        server_time=_iso(utc_now()),
    )


@sync_bp.get("/pull")
def sync_pull():
    user = _auth_user()
    if user is None:
        return _unauthorized()
    since_raw = request.args.get("since")
    try:
        since = _parse_dt(since_raw) if since_raw else None
    except (ValueError, TypeError, OverflowError):
        return jsonify(error="Parâmetro 'since' inválido.", error_key="sync_invalid_since"), 400

    obs_query = Observation.query.filter(Observation.user_id == user.id)
    img_query = GalleryImage.query.filter(GalleryImage.user_id == user.id)
    if since is not None:
        obs_query = obs_query.filter(
            or_(
                Observation.updated_at > since,
                and_(Observation.updated_at.is_(None), Observation.created_at > since),
            )
        )
        img_query = img_query.filter(
            or_(
                GalleryImage.updated_at > since,
                and_(GalleryImage.updated_at.is_(None), GalleryImage.created_at > since),
            )
        )
    observations = obs_query.order_by(Observation.id.asc()).all()
    images = img_query.order_by(GalleryImage.id.asc()).all()
    return jsonify(
        server_time=_iso(utc_now()),
        observations=[_observation_payload(o) for o in observations],
        gallery_images=[_image_payload(i) for i in images],
    )


def _apply_observation(obs: Observation, data: dict) -> None:
    obs.target = (data.get("target") or "").strip() or obs.target or "Sem alvo"
    if "notes" in data:
        obs.notes = data.get("notes")
    if "observed_at" in data:
        obs.observed_at = _parse_dt(data.get("observed_at"))
    if "ra" in data:
        obs.ra = data.get("ra")
    if "dec" in data:
        obs.dec = data.get("dec")


def _apply_image(image: GalleryImage, data: dict) -> None:
    image.filename = data.get("filename") or image.filename or "imagem"
    if "title" in data:
        image.title = data.get("title")
    if "description" in data:
        image.description = data.get("description")
    if data.get("filepath"):
        image.filepath = data["filepath"]
    if "ra" in data:
        image.ra = data.get("ra")
    if "dec" in data:
        image.dec = data.get("dec")
    if "plate_solved" in data:
        image.plate_solved = bool(data.get("plate_solved"))
    if "observation_id" in data:
        image.observation_id = data.get("observation_id")
    if "captured_at" in data:
        image.captured_at = _parse_dt(data.get("captured_at"))
    if "backup_status" in data:
        image.backup_status = bool(data.get("backup_status"))


@sync_bp.post("/push")
def sync_push():
    user = _auth_user()
    if user is None:
        return _unauthorized()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Corpo JSON inválido.", error_key="sync_invalid_body"), 400

    observations = data.get("observations") or []
    images = data.get("gallery_images")
    if images is None:
        images = data.get("images") or []
    if not isinstance(observations, list) or not isinstance(images, list):
        return jsonify(error="Listas inválidas.", error_key="sync_invalid_body"), 400

    obs_map: dict[str, int] = {}
    image_map: dict[str, int] = {}
    try:
        for item in observations:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("id")
            existing = db.session.get(Observation, raw_id) if isinstance(raw_id, int) and raw_id > 0 else None
            if existing is not None and existing.user_id == user.id:
                _apply_observation(existing, item)
                existing.updated_at = utc_now()
                result = existing
            else:
                result = Observation(user_id=user.id)
                _apply_observation(result, item)
                result.created_at = _parse_dt(item.get("created_at")) or utc_now()
                result.updated_at = utc_now()
                if existing is None and isinstance(raw_id, int) and raw_id > 0:
                    # Preserva o ID local quando está livre no servidor.
                    result.id = raw_id
                db.session.add(result)
            db.session.flush()
            if isinstance(raw_id, int) and raw_id > 0:
                obs_map[str(raw_id)] = result.id

        for item in images:
            if not isinstance(item, dict):
                continue
            raw_id = item.get("id")
            existing = db.session.get(GalleryImage, raw_id) if isinstance(raw_id, int) and raw_id > 0 else None
            if existing is not None and existing.user_id == user.id:
                _apply_image(existing, item)
                existing.updated_at = utc_now()
                result = existing
            else:
                result = GalleryImage(user_id=user.id)
                _apply_image(result, item)
                if not result.filepath:
                    result.filepath = f"android://{result.filename}"
                result.created_at = _parse_dt(item.get("created_at")) or utc_now()
                result.updated_at = utc_now()
                if existing is None and isinstance(raw_id, int) and raw_id > 0:
                    result.id = raw_id
                db.session.add(result)
            db.session.flush()
            if isinstance(raw_id, int) and raw_id > 0:
                image_map[str(raw_id)] = result.id

        db.session.commit()
    except (ValueError, TypeError) as exc:
        db.session.rollback()
        return jsonify(error=f"Dados inválidos: {exc}", error_key="sync_invalid_data"), 400
    except Exception:
        db.session.rollback()
        raise

    return jsonify(
        server_time=_iso(utc_now()),
        id_map={"observations": obs_map, "gallery_images": image_map},
        counts={"observations": len(observations), "gallery_images": len(images)},
    )
