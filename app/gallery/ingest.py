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

# Extensões EXIF úteis para astrofotografia (Seestar e similares)
EXIF_TAG_IMAGE_DESCRIPTION = 270
EXIF_IFD_EXIF = 0x8769
EXIF_TAG_EXPOSURE_TIME = 33434
EXIF_TAG_ISO = 34855
EXIF_TAG_DATE_TIME_ORIGINAL = 36867

_EXIF_DATETIME_FORMATS = (
    "%Y:%m:%d %H:%M:%S",  # Formato EXIF estándar
    "%Y.%m.%d %H:%M:%S",  # Variante usada por alguns firmwares Seestar
)


def _parse_fits_datetime(value) -> datetime | None:
    """Converte um ``DATE-OBS``/``DATE-EXP`` FITS em datetime naive (UTC)."""
    if not value:
        return None
    text = str(value).strip()
    # normaliza separadores ISO (espaço em vez de 'T') e sufixos de milissegundos
    text = text.replace(" ", "T", 1) if "T" not in text and " " in text else text
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def extract_fits_metadata(filepath: str) -> dict:
    """Extrai metadados relevantes de um ficheiro FITS.

    Esta função procede à abertura do cabeçalho FITS e à extração seletiva
    de chaves pertinentes (alvo, tempo de exposição, data de observação),
    minimizando o consumo de recursos de memória no Raspberry Pi.
    """
    metadata = {
        "target_name": None,
        "exposure_time": None,
        "gain": None,
        "captured_at": None,
    }
    try:
        with fits.open(filepath, memmap=True) as hdul:
            hdu = hdul[0]
            header = getattr(hdu, "header", {})
            metadata["target_name"] = header.get("OBJECT", None)
            metadata["exposure_time"] = header.get("EXPTIME", None) or header.get("EXPOSURE", None)
            metadata["gain"] = header.get("GAIN", None)
            metadata["captured_at"] = _parse_fits_datetime(
                header.get("DATE-OBS") or header.get("DATE-EXP")
            )
    except Exception:
        # Em caso de falha na leitura, prosseguimos sem os metadados.
        pass
    return metadata


def extract_exif_metadata(filepath: str) -> dict:
    """Extrai metadados EXIF de fotografias JPEG/PNG (Seestar e similares).

    O Seestar grava o alvo em ``ImageDescription``, a exposição em
    ``ExposureTime``, o ganho em ``ISOSpeedRatings`` e a data original em
    ``DateTimeOriginal``.
    """
    metadata = {
        "target_name": None,
        "exposure_time": None,
        "gain": None,
        "captured_at": None,
    }
    try:
        from PIL import Image

        with Image.open(filepath) as img:
            exif = img.getexif()
            if not exif:
                return metadata

            description = exif.get(EXIF_TAG_IMAGE_DESCRIPTION)
            if description:
                metadata["target_name"] = str(description).strip() or None

            try:
                exif_ifd = exif.get_ifd(EXIF_IFD_EXIF)
            except (KeyError, IndexError, TypeError):
                exif_ifd = {}

            exposure = exif_ifd.get(EXIF_TAG_EXPOSURE_TIME)
            if exposure is not None:
                try:
                    if isinstance(exposure, (tuple, list)) and len(exposure) == 2:
                        value = float(exposure[0]) / float(exposure[1]) if exposure[1] else 0.0
                    else:
                        # IFDRational (Seestar) e restantes tipos numéricos
                        value = float(exposure)
                    if value > 0:
                        metadata["exposure_time"] = value
                except (TypeError, ValueError, ZeroDivisionError):
                    pass

            iso = exif_ifd.get(EXIF_TAG_ISO)
            if iso is not None:
                try:
                    if isinstance(iso, (tuple, list)) and iso:
                        iso = iso[0]
                    iso_value = float(iso)
                    if iso_value > 0:
                        metadata["gain"] = int(iso_value)
                except (TypeError, ValueError):
                    pass

            date_original = exif_ifd.get(EXIF_TAG_DATE_TIME_ORIGINAL) or exif.get(
                EXIF_TAG_DATE_TIME_ORIGINAL
            )
            if date_original:
                text = str(date_original).strip()
                for fmt in _EXIF_DATETIME_FORMATS:
                    try:
                        metadata["captured_at"] = datetime.strptime(text, fmt)
                        break
                    except ValueError:
                        continue
    except Exception:
        # Ficheiro sem EXIF ou ilegível: prosseguimos sem metadados.
        pass
    return metadata


def extract_image_metadata(filepath: str) -> dict:
    """Extrai metadados técnicos conforme o tipo de ficheiro (FITS ou EXIF).

    Devolve sempre um dicionário com as chaves ``target_name``,
    ``exposure_time``, ``gain`` e ``captured_at`` (valores ``None`` quando
    indisponíveis), permitindo o uso uniforme na ingestão e no upload.
    """
    suffix = Path(filepath).suffix.lower()
    if suffix in {".fits", ".fit"}:
        return extract_fits_metadata(filepath)
    return extract_exif_metadata(filepath)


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
    - Extração de metadados técnicos (FITS e EXIF).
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

            # Extração de metadados técnicos (FITS ou EXIF conforme o tipo)
            metadata = extract_image_metadata(str(dest_filepath))

            # A data de captura preferencialmente vem dos metadados; o mtime
            # do ficheiro é apenas o recurso final.
            captured_at = metadata.get("captured_at")
            if captured_at is None:
                captured_at = datetime.fromtimestamp(
                    source_filepath.stat().st_mtime, tz=UTC
                ).replace(tzinfo=None)

            image = GalleryImage(
                filename=dest_filepath.name,
                title=source_filepath.stem,
                filepath=str(dest_filepath),
                user_id=user_id,
                captured_at=captured_at,
                target_name=metadata.get("target_name"),
                exposure_time=metadata.get("exposure_time"),
                gain=metadata.get("gain"),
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
