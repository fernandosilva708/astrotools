# SPDX-License-Identifier: GPL-2.0-only
"""Pré-visualizações (miniaturas) para a galeria.

Os browsers não conseguem renderizar ficheiros FITS: as capturas importadas
do Seestar apareceriam como imagens partidas na galeria, na página de
detalhes e no painel. Este módulo gera miniaturas JPEG a pedido, com
stretch percentil (2,5–99,5) para que dados de 16 bits — frequentemente
concentrados num intervalo estreito — fiquem visíveis, e guarda-as em cache
no subdirectório ``thumbs/`` da pasta de uploads. Formatos nativos do browser
(JPEG/PNG/GIF/WebP) não precisam de miniatura: a rota serve o original.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - apenas para anotações de tipo
    from app.models import GalleryImage

logger = logging.getLogger(__name__)

# Formatos que o browser renderiza nativamente: não precisam de miniatura.
BROWSER_FORMATS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

# Formatos processados pelo Pillow diretamente (sem astropy): TIFF.
PIL_FORMATS = {".tif", ".tiff"}

FITS_FORMATS = {".fits", ".fit"}

THUMB_DIRNAME = "thumbs"
THUMB_MAX_PX = 480
THUMB_QUALITY = 82

# Arrays com mais pixels que este limite são amostrados antes do stretch
# (proteção de memória/CPU no Raspberry Pi com FITS muito grandes).
_MAX_SAMPLE_PIXELS = 20_000_000


def thumbnail_path_for(upload_dir: Path, image_id: int) -> Path:
    """Caminho do cache da miniatura de uma imagem (``thumbs/<id>.jpg``).

    A chave é o ``id`` da base de dados (não o nome do ficheiro) para evitar
    colisões quando ``unique_destination_path`` renomeia destinos duplicados.
    """
    return upload_dir / THUMB_DIRNAME / f"{image_id}.jpg"


def _resolve_source(image: GalleryImage, upload_dir: Path) -> Path:
    """Caminho absoluto do ficheiro original (relativos são resolvidos na pasta)."""
    source = Path(str(image.filepath))
    if not source.is_absolute():
        source = upload_dir / source.name
    return source


def _is_fresh(source: Path, dest: Path) -> bool:
    """True se a miniatura existe e não é anterior ao ficheiro de origem."""
    try:
        return dest.is_file() and dest.stat().st_mtime >= source.stat().st_mtime
    except OSError:
        return False


def _downsample(data, max_pixels: int):
    """Amostra arrays grandes mantendo a estrutura (2D ou RGB 3D)."""
    if data.size <= max_pixels:
        return data
    step = max(1, int((data.size / max_pixels) ** 0.5))
    if data.ndim == 2:
        return data[::step, ::step]
    return data[:, ::step, ::step]


def _stretch_to_uint8(data):
    """Estreia linearmente dados de 16/32 bits (ou flutuante) para 8 bits.

    Usa os percentis 2,5–99,5 (stretch padrão em astrofotografia) para
    que o sinal ténue fique visível quando os dados estão concentrados num
    intervalo estreito; dados degenerados (valores idênticos) caem para
    min/max e, se ainda assim não houver contraste, devolve preto.
    """
    import numpy as np

    lo, hi = np.percentile(data, (2.5, 99.5))
    if not (np.isfinite(lo) and np.isfinite(hi)) or hi <= lo:
        lo, hi = float(np.min(data)), float(np.max(data))
        if hi <= lo:
            return np.zeros(data.shape, dtype=np.uint8)
    scaled = (data.astype(np.float32) - lo) / (hi - lo) * 255.0
    return np.clip(scaled, 0, 255).astype(np.uint8)


def _save_jpeg(img, dest: Path) -> None:
    """Grava o JPEG de forma atómica (``.part`` + ``os.replace``)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    img.save(part, "JPEG", quality=THUMB_QUALITY)
    os.replace(part, dest)


def _render_fits_thumb(source: Path, dest: Path) -> bool:
    """Gera a miniatura JPEG a partir de um FITS (astropy + Pillow)."""
    import numpy as np
    from astropy.io import fits
    from PIL import Image

    try:
        with fits.open(str(source), memmap=True) as hdul:
            # getattr segue a convenção de ingest.py: os stubs do astropy
            # tipam hdul[0] como HDUList (sem .data), embora os HDUs de
            # imagem o tenham sempre.
            data = getattr(hdul[0], "data", None)
    except ValueError:
        # FITS com BZERO/BSCALE/BLANK (convenção padrão para inteiros sem
        # sinal, como os do Seestar) não podem ser memory-mapped: carrega
        # para memória; o guard de amostragem limita o custo dos grandes.
        with fits.open(str(source), memmap=False) as hdul:
            data = getattr(hdul[0], "data", None)
    if data is None:
        return False
    data = np.asarray(data)
    if data.ndim not in (2, 3):
        return False
    data = _downsample(data, _MAX_SAMPLE_PIXELS)
    arr = _stretch_to_uint8(data)
    if arr.ndim == 3:
        # (3, H, W) → (H, W, 3) para o modo RGB do Pillow.
        img = Image.fromarray(np.transpose(arr, (1, 2, 0)), "RGB")
    else:
        img = Image.fromarray(arr, "L")
    img.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX))
    _save_jpeg(img, dest)
    return True


def _render_pil_thumb(source: Path, dest: Path) -> bool:
    """Gera a miniatura JPEG a partir de um TIFF (apenas Pillow)."""
    from PIL import Image

    with Image.open(str(source)) as img:
        if img.mode not in ("L", "RGB"):
            img = img.convert("RGB")
        img.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX))
        _save_jpeg(img, dest)
    return True


def ensure_thumbnail(image: GalleryImage, upload_dir: Path) -> Path | None:
    """Devolve o caminho da miniatura em cache, gerando-a se necessário.

    Devolve ``None`` quando a miniatura não é necessária (formato nativo do
    browser) ou quando a geração falha — nesses casos a rota de servir
    recorre ao ficheiro original. Se o ficheiro de origem já não existe
    (ex.: purge local após backup verificado), a miniatura em cache é
    mantida: a galeria continua a mostrar a pré-visualização.
    """
    source = _resolve_source(image, upload_dir)
    ext = source.suffix.lower()
    if ext in BROWSER_FORMATS:
        return None
    try:
        dest = thumbnail_path_for(upload_dir, int(image.id))
        if not source.is_file():
            # Origem ausente: sem regeneração possível; mantém o cache.
            return dest if dest.is_file() else None
        if _is_fresh(source, dest):
            return dest
        if ext in FITS_FORMATS:
            ok = _render_fits_thumb(source, dest)
        elif ext in PIL_FORMATS:
            ok = _render_pil_thumb(source, dest)
        else:
            return None
    except Exception:
        logger.exception("Falha ao gerar pré-visualização para a imagem %s", image.id)
        return None
    return dest if ok else None
