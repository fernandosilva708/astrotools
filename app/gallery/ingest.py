# SPDX-License-Identifier: GPL-2.0-only
import hashlib
import logging
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from astropy.io import fits

from app import db
from app.models import GalleryImage
from app.utils import get_gallery_upload_dir

logger = logging.getLogger(__name__)

SEESTAR_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".fits", ".fit"}

# Sufixo de escrita atómica (I2): ficheiros ``*.part`` nunca são indexados
# na galeria nem sincronizados; são limpos por ``cleanup_partials``.
PART_SUFFIX = ".part"

_HASH_CHUNK = 1024 * 1024


class InsufficientSpaceError(RuntimeError):
    """Espaço livre em disco inferior ao mínimo configurado (I4)."""


def _hash_stream(filepath: str | Path) -> tuple[str, int]:
    """Calcula o sha256 e o tamanho de um ficheiro em streaming (baixa RAM)."""
    digest = hashlib.sha256()
    size = 0
    with open(filepath, "rb") as handle:
        for chunk in iter(lambda: handle.read(_HASH_CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _fsync_dir(directory: str | Path) -> None:
    """Faz fsync do directório para persistir criações/renomeações atómicas.

    Em Windows não é possível abrir um directório com ``os.open`` (o sistema
    devolve permissões negadas), pelo que a operação é ignorada: o renomear
    atómico (``os.replace``) já é persistido pelo sistema de ficheiros sem
    este passo adicional.
    """
    if os.name == "nt":
        return
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        # Sistemas de ficheiros que não suportam fsync de directório não
        # devem falhar a importação; a atomicidade do rename fica mantida.
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy_and_fsync(source: str | Path, dest: str | Path) -> tuple[str, int]:
    """Copia ``source`` para ``dest`` de forma atómica e verificada.

    Escreve primeiro ``dest.part``, faz fsync do conteúdo, recalcula o sha256
    do ficheiro escrito e só então renomeia atomicamente (``os.replace``).
    Devolve ``(sha256, tamanho)`` verificados no destino — o chamador compara
    com o hash de origem antes de confirmar a importação (I1).
    """
    source_path = Path(source)
    dest_path = Path(dest)
    part_path = dest_path.with_name(dest_path.name + PART_SUFFIX)
    # Se algo falhar, o .part fica no disco para limpeza por cleanup_partials;
    # nunca é renomeado para o nome final nem indexado na galeria.
    with open(source_path, "rb") as fin, open(part_path, "wb") as fout:
        shutil.copyfileobj(fin, fout, _HASH_CHUNK)
        fout.flush()
        os.fsync(fout.fileno())
    dest_hash, dest_size = _hash_stream(part_path)
    os.replace(part_path, dest_path)
    shutil.copystat(source_path, dest_path)
    _fsync_dir(dest_path.parent)
    return dest_hash, dest_size


def cleanup_partials(directory: str | Path, older_than_minutes: int = 10) -> int:
    """Remove ``*.part`` órfãos (interruptos anteriores) com mais de X minutos.

    O limiar de idade evita apagar escritas em curso de outra tarefa.
    """
    removed = 0
    cutoff = time.time() - older_than_minutes * 60
    directory_path = Path(directory)
    if not directory_path.is_dir():
        return 0
    for part_path in directory_path.glob(f"*{PART_SUFFIX}"):
        try:
            if part_path.stat().st_mtime <= cutoff:
                part_path.unlink()
                removed += 1
        except OSError:
            logger.warning("Não foi possível remover o parcial %s", part_path)
    return removed


def free_space_gb(path: str | Path) -> float:
    """Espaço livre em disco (GB) no sistema de ficheiros de ``path``."""
    return shutil.disk_usage(str(path)).free / 1e9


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
    folder_path: str | Path,
    user_id: int,
    limit: int = 50,
    upload_dir: str | Path | None = None,
    collect_ids: list[int] | None = None,
) -> int:
    """Analisa uma pasta do Seestar, copia imagens para a galeria e importa-as.

    Os ficheiros originais só são removidos depois de o respectivo lote ser
    confirmado (commit) na base de dados. Em caso de falha, as cópias não
    confirmadas são eliminadas e os originais permanecem intactos.

    Se ``collect_ids`` for fornecido, os IDs das imagens importadas são
    acrescentados a essa lista (útil para enfileirar o plate solving
    automático após a importação).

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

    # I4: nunca importar com o disco abaixo do mínimo configurado.
    from app.utils import get_min_free_gb

    min_free_gb = get_min_free_gb()
    if free_space_gb(destination_dir) < min_free_gb:
        raise InsufficientSpaceError(
            f"Espaço livre insuficiente ({free_space_gb(destination_dir):.1f} GB livres, "
            f"mínimo {min_free_gb:.1f} GB)."
        )

    # I2: limpar parciais órfãos de execuções anteriores antes de começar.
    cleanup_partials(destination_dir)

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

            # I4: rever o espaço antes de cada cópia (ficheiros podem ser grandes).
            if free_space_gb(destination_dir) < min_free_gb:
                raise InsufficientSpaceError("Espaço livre insuficiente durante a importação.")

            # I3: deduplicação por conteúdo (sha256) antes do nome.
            source_hash, source_size = _hash_stream(source_filepath)
            duplicate = (
                db.session.query(GalleryImage.id)
                .filter_by(user_id=user_id, sha256=source_hash)
                .first()
                is not None
            )
            if duplicate:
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

            # Escrita atómica + verificação de hash origem/destino (I1).
            dest_hash, dest_size = _copy_and_fsync(source_filepath, dest_filepath)
            if dest_hash != source_hash or dest_size != source_size:
                dest_filepath.unlink(missing_ok=True)
                logger.error(
                    "Cópia verificada divergente para %s — importação abortada.",
                    source_filepath,
                )
                continue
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
                sha256=source_hash,
                file_size=source_size,
                file_mtime=datetime.fromtimestamp(source_filepath.stat().st_mtime, tz=UTC).replace(
                    tzinfo=None
                ),
                upload_status="pending",
            )
            db.session.add(image)
            db.session.flush()  # atribui image.id sem fechar o lote
            if collect_ids is not None:
                collect_ids.append(image.id)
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
