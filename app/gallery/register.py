# SPDX-License-Identifier: GPL-2.0-only
"""Registo de ficheiros de imagem já presentes na pasta da galeria.

Cenário típico: o utilizador copia manualmente fotografias (de um disco
externo, de outra instalação ou de uma recuperação de backup) para a pasta de
uploads da galeria. Esses ficheiros existem no disco mas não estão indexados
na base de dados, pelo que não aparecem na galeria nem entram no pipeline de
backup. Esta função percorre a pasta, identifica os ficheiros de imagem
não registados e cria os respetivos ``GalleryImage`` com:

- deduplicação por conteúdo (sha256) e por caminho, tal como a ingestão
  do Seestar (I3);
- extração de metadados técnicos (FITS/EXIF) e data de captura (metadados
  com recurso final ao mtime do ficheiro);
- escrita atómica não necessária: os ficheiros já estão no local definitivo.

A subpasta ``thumbs/`` (miniaturas derivadas geradas pela aplicação) é
ignorada por omissão — nunca são imagens originais. Ficheiros ``*.part``
também são excluídos (escritas interrompidas).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app import db
from app.gallery.ingest import SEESTAR_EXTENSIONS, _hash_stream, extract_image_metadata
from app.models import GalleryImage
from app.utils import get_gallery_upload_dir

logger = logging.getLogger(__name__)

# Subpastas derivadas que nunca são registadas como imagens originais.
_DERIVED_SUBDIRS = {"thumbs"}

# Lote de commit parcial (mesma estratégia de baixa RAM da ingestão Seestar).
_BATCH_COMMIT = 10


def _is_candidate(path: Path, gallery_dir: Path) -> bool:
    """Devolve True se ``path`` é um ficheiro de imagem registável."""
    if not path.is_file():
        return False
    if path.suffix.lower() not in SEESTAR_EXTENSIONS:
        return False
    if path.name.endswith(".part"):
        return False
    # Ignorar subpastas derivadas (ex.: ``thumbs/``) e ficheiros fora da pasta.
    try:
        relative = path.relative_to(gallery_dir)
    except ValueError:
        return False
    if relative.parts and relative.parts[0] in _DERIVED_SUBDIRS:
        return False
    return True


def register_existing_images(
    folder: str | Path | None = None,
    user_id: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Regista na galeria os ficheiros de imagem ainda não indexados.

    Percorre ``folder`` (predefinição: pasta de uploads da galeria), cria um
    ``GalleryImage`` por ficheiro novo e devolve um resumo
    ``{registered, skipped_duplicate, skipped_exists, scanned, ids}``.

    ``dry_run=True`` apenas conta os candidatos sem escrever na base de
    dados. ``user_id`` atribui as imagens criadas; quando ``None``, usa o
    primeiro utilizador registado (comportamento do CLI para instalações
    de um único utilizador, o caso típico do Raspberry Pi).
    """
    gallery_dir = Path(folder) if folder is not None else get_gallery_upload_dir()
    if not gallery_dir.is_dir():
        raise FileNotFoundError(f"Pasta da galeria não encontrada: {gallery_dir}")

    if user_id is None:
        from app.models import User

        first_user = User.query.order_by(User.id).first()
        if first_user is None:
            raise ValueError(
                "Não há utilizadores registados — crie um administrador antes de registar imagens."
            )
        user_id = first_user.id

    registered = 0
    skipped_duplicate = 0
    skipped_exists = 0
    scanned = 0
    ids: list[int] = []

    for path in sorted(gallery_dir.rglob("*")):
        if not _is_candidate(path, gallery_dir):
            continue
        scanned += 1

        # Já indexado pelo caminho exato?
        if db.session.query(GalleryImage.id).filter_by(filepath=str(path)).first() is not None:
            skipped_exists += 1
            continue

        # Deduplicação por conteúdo (sha256), como na ingestão do Seestar.
        content_hash, file_size = _hash_stream(path)
        if (
            db.session.query(GalleryImage.id)
            .filter_by(user_id=user_id, sha256=content_hash)
            .first()
            is not None
        ):
            skipped_duplicate += 1
            continue

        if dry_run:
            registered += 1
            continue

        metadata = extract_image_metadata(str(path))
        stat = path.stat()
        captured_at = metadata.get("captured_at")
        if captured_at is None:
            captured_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC).replace(tzinfo=None)

        image = GalleryImage(
            filename=path.name,
            title=path.stem,
            filepath=str(path),
            user_id=user_id,
            captured_at=captured_at,
            target_name=metadata.get("target_name"),
            exposure_time=metadata.get("exposure_time"),
            gain=metadata.get("gain"),
            sha256=content_hash,
            file_size=file_size,
            file_mtime=datetime.fromtimestamp(stat.st_mtime, tz=UTC).replace(tzinfo=None),
            upload_status="pending",
        )
        db.session.add(image)
        db.session.flush()  # atribui image.id sem fechar o lote
        ids.append(image.id)
        registered += 1

        if registered % _BATCH_COMMIT == 0:
            db.session.commit()

    if not dry_run:
        db.session.commit()

    return {
        "registered": registered,
        "skipped_duplicate": skipped_duplicate,
        "skipped_exists": skipped_exists,
        "scanned": scanned,
        "ids": ids,
    }


# Limite de itens listados no relatório de consistência (os totais são sempre
# completos; apenas as listas são truncadas para a página remain leve no Pi).
CONSISTENCY_LIST_LIMIT = 200


def check_gallery_consistency(
    folder: str | Path | None = None,
    list_limit: int = CONSISTENCY_LIST_LIMIT,
) -> dict[str, Any]:
    """Compara os ficheiros de imagem no disco com os registos da base de dados.

    Relatório de duas direções, apenas por caminho (sem sha256 — rápido o
    suficiente para milhares de ficheiros num Raspberry Pi):

    - ``unregistered``: ficheiros de imagem no disco sem registo na BD (os
      candidatos naturais de ``register_existing_images``);
    - ``missing``: registos na BD cujo ficheiro já não existe no disco.
      Relatório apenas — nenhuma acção automática é tomada, porque uma
      montagem remota desmontada (ex.: CIFS ``/mnt/disco``) podia fazer os
      ficheiros parecerem em falta.

    Devolve ``{gallery_dir, files_on_disk, db_total, unregistered,
    unregistered_total, missing, missing_total, list_limit}``; as listas têm
    no máximo ``list_limit`` itens e os ``*_total`` são sempre completos.
    """
    gallery_dir = Path(folder) if folder is not None else get_gallery_upload_dir()
    if not gallery_dir.is_dir():
        raise FileNotFoundError(f"Pasta da galeria não encontrada: {gallery_dir}")

    # Caminhos registados (todos os utilizadores): o relatório é de manutenção
    # ao nível da instalação, não por utilizador.
    registered_paths = {row[0] for row in db.session.query(GalleryImage.filepath).all()}

    files_on_disk = 0
    unregistered_total = 0
    unregistered: list[dict[str, Any]] = []
    for path in sorted(gallery_dir.rglob("*")):
        if not _is_candidate(path, gallery_dir):
            continue
        files_on_disk += 1
        if str(path) in registered_paths:
            continue
        unregistered_total += 1
        if len(unregistered) < list_limit:
            unregistered.append(
                {
                    "filename": path.name,
                    "filepath": str(path),
                    "size_mb": round(path.stat().st_size / 1e6, 1),
                }
            )

    rows = (
        db.session.query(GalleryImage.id, GalleryImage.filename, GalleryImage.filepath)
        .order_by(GalleryImage.id)
        .all()
    )
    missing_total = 0
    missing: list[dict[str, Any]] = []
    for image_id, filename, filepath in rows:
        if filepath and not Path(filepath).is_file():
            missing_total += 1
            if len(missing) < list_limit:
                missing.append({"id": image_id, "filename": filename, "filepath": filepath})

    return {
        "gallery_dir": str(gallery_dir),
        "files_on_disk": files_on_disk,
        "db_total": len(rows),
        "unregistered": unregistered,
        "unregistered_total": unregistered_total,
        "missing": missing,
        "missing_total": missing_total,
        "list_limit": list_limit,
    }


def mark_backed_up_missing_as_purged() -> int:
    """Marca como ``purged`` registos sem ficheiro local mas verificados no remoto.

    Só toca em imagens que tenham ``backup_status=True`` e ``remote_path``
    preenchido (isto é, cuja cópia na nuvem foi confirmada pela Fase B),
    preservando a miniatura em cache e o selo "Original no backup". Registos
    sem confirmação remota são deixados intactos para revisão manual, evitando
    perder dados por uma montagem CIFS temporariamente desligada.
    """
    now = datetime.now(UTC).replace(tzinfo=None)
    changed = 0
    for image in GalleryImage.query.filter(
        GalleryImage.upload_status != "purged",
        GalleryImage.backup_status.is_(True),
        GalleryImage.remote_path.isnot(None),
    ).all():
        if image.filepath and Path(image.filepath).is_file():
            continue
        image.upload_status = "purged"
        image.purged_at = now
        changed += 1
    if changed:
        db.session.commit()
    return changed
