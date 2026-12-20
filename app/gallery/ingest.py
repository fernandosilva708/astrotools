# SPDX-License-Identifier: GPL-2.0-only
import logging
import shutil
from datetime import UTC, datetime
from pathlib import Path

from astropy.io import fits

from app import db
from app.models import GalleryImage
from app.utils import get_gallery_upload_dir

logger = logging.getLogger(__name__)

SEESTAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".fits", ".fit"}


def extract_fits_metadata(filepath: str) -> dict:
    """Extrai metadados relevantes de um ficheiro FITS.

    Esta função procede à abertura do cabeçalho FITS e à extração seletiva
    de chaves pertinentes (alvo, tempo de exposição), minimizando o consumo
    de recursos de memória no Raspberry Pi.
    """
    metadata = {"target_name": None, "exposure_time": None, "gain": None}
    try:
        with fits.open(filepath, memmap=True) as hdul:
            hdu = hdul[0]
            header = getattr(hdu, "header", {})
            metadata["target_name"] = header.get("OBJECT", None)
            metadata["exposure_time"] = header.get("EXPTIME", None)
            metadata["gain"] = header.get("GAIN", None)
    except Exception:
        # Em caso de falha na leitura, prosseguimos sem os metadados.
        pass
    return metadata


def unique_destination_path(dest_dir: Path, filename: str) -> Path:
    """Gera um caminho de destino único dentro de ``dest_dir`` sem permitir traversal."""
    safe_name = Path(str(filename)).name.strip()
    if not safe_name or safe_name in {".", ".."}:
        safe_name = "imagem"
    dest_filepath = dest_dir / safe_name
    stem = dest_filepath.stem
    suffix = dest_filepath.suffix
    counter = 1
    while dest_filepath.exists() or (
        db.session.query(GalleryImage.id).filter_by(filepath=str(dest_filepath)).first() is not None
    ):
        dest_filepath = dest_dir / f"{stem}_{counter}{suffix}"
        counter += 1
    return dest_filepath


def _remove_original_safely(source: Path, upload_dir: Path) -> None:
    """Remove o original apenas depois do commit e nunca dentro da pasta de uploads."""
    try:
        resolved_source = source.resolve()
        resolved_upload = upload_dir.resolve()
        if resolved_source == resolved_upload or resolved_source.is_relative_to(resolved_upload):
            return
        resolved_source.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Não foi possível remover o original %s: %s", source, exc)


def _rollback_pending_destinations(pending: list[tuple[Path, Path]]) -> None:
    """Remove cópias não confirmadas na BD, preservando sempre os originais."""
    for _source, dest in pending:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            logger.warning("Não foi possível limpar a cópia não confirmada %s", dest)


def ingest_seestar_folder(
    folder_path: str,
    user_id: int,
    limit: int = 50,
    upload_dir: str | Path | None = None,
) -> int:
    """Analisa uma pasta do Seestar, copia imagens para a galeria e importa-as.

    Os ficheiros originais só são removidos depois de o respectivo lote ser
    confirmado (commit) na base de dados. Em caso de falha, as cópias não
    confirmadas são eliminadas e os originais permanecem intactos.

    Otimizado para Raspberry Pi 2:
    - Verifica duplicados um a um para poupar RAM.
    - Commits parciais a cada 10 imagens.
    - Extração de metadados FITS.
    """
    folder = Path(folder_path)
    if not folder.is_dir():
        return 0

    destination_dir = Path(upload_dir) if upload_dir is not None else get_gallery_upload_dir()
    destination_dir.mkdir(parents=True, exist_ok=True)

    count = 0
    pending: list[tuple[Path, Path]] = []

    try:
        for source_filepath in sorted(folder.rglob("*")):
            if count >= limit:
                break

            if not source_filepath.is_file():
                continue

            if source_filepath.suffix.lower() not in SEESTAR_EXTENSIONS:
                continue

            exists = (
                db.session.query(GalleryImage.id)
                .filter_by(filename=source_filepath.name, user_id=user_id)
                .first()
                is not None
            )

            if exists:
                continue

            dest_filepath = unique_destination_path(destination_dir, source_filepath.name)
            shutil.copy2(source_filepath, dest_filepath)
            pending.append((source_filepath, dest_filepath))

            # Extração de metadados se o ficheiro for FITS
            metadata = {}
            if dest_filepath.suffix.lower() in {".fits", ".fit"}:
                metadata = extract_fits_metadata(str(dest_filepath))

            captured_at = datetime.fromtimestamp(source_filepath.stat().st_mtime, tz=UTC).replace(
                tzinfo=None
            )
            image = GalleryImage(
                filename=dest_filepath.name,
                title=source_filepath.stem,
                filepath=str(dest_filepath),
                user_id=user_id,
                captured_at=captured_at,
                **metadata,
            )
            db.session.add(image)
            count += 1

            if len(pending) >= 10:
                db.session.commit()
                for source_path, _dest_path in pending:
                    _remove_original_safely(source_path, destination_dir)
                pending.clear()

        if pending:
            db.session.commit()
            for source_path, _dest_path in pending:
                _remove_original_safely(source_path, destination_dir)
            pending.clear()

    except Exception:
        db.session.rollback()
        _rollback_pending_destinations(pending)
        raise

    return count
