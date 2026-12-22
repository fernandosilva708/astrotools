# SPDX-License-Identifier: GPL-2.0-only
from app.gallery.ingest import extract_exif_metadata, extract_fits_metadata, extract_image_metadata


# Criar um ficheiro FITS simulado muito simples para teste
def test_extract_fits_metadata_mock(tmp_path):
    from astropy.io import fits

    # Criar um objeto de cabeçalho simples
    hdu = fits.PrimaryHDU()
    hdu.header["OBJECT"] = "M31"
    hdu.header["EXPTIME"] = 300.0
    hdu.header["GAIN"] = 100

    fits_file = tmp_path / "test.fits"
    hdu.writeto(fits_file)

    metadata = extract_fits_metadata(str(fits_file))

    assert metadata["target_name"] == "M31"
    assert metadata["exposure_time"] == 300.0
    assert metadata["gain"] == 100


def test_extract_fits_metadata_date_obs(tmp_path):
    """A data de observação (DATE-OBS) é extraída como datetime naive (UTC)."""
    from astropy.io import fits

    hdu = fits.PrimaryHDU()
    hdu.header["OBJECT"] = "Alrescha"
    hdu.header["EXPTIME"] = 2.0
    hdu.header["GAIN"] = 80
    hdu.header["DATE-OBS"] = "2026-12-05T00:15:12.001485"

    fits_file = tmp_path / "test_date.fits"
    hdu.writeto(fits_file)

    metadata = extract_fits_metadata(str(fits_file))

    assert metadata["captured_at"].year == 2026
    assert metadata["captured_at"].month == 12
    assert metadata["captured_at"].day == 5
    assert metadata["captured_at"].hour == 0
    assert metadata["captured_at"].minute == 15
    assert metadata["captured_at"].second == 12
    assert metadata["captured_at"].tzinfo is None


def test_extract_exif_metadata_mock(tmp_path):
    """Metadados EXIF de fotografias Seestar: alvo, exposição, ganho e data."""
    from PIL import Image

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "M42"  # ImageDescription -> alvo
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[33434] = (2, 1)  # ExposureTime = 2.0s
    exif_ifd[34855] = 80  # ISOSpeedRatings -> ganho
    exif_ifd[36867] = "2026:12:05 00:15:12"  # DateTimeOriginal

    jpg_file = tmp_path / "test_seestar.jpg"
    img.save(jpg_file, exif=exif.tobytes())

    metadata = extract_exif_metadata(str(jpg_file))

    assert metadata["target_name"] == "M42"
    assert metadata["exposure_time"] == 2.0
    assert metadata["gain"] == 80
    assert metadata["captured_at"].year == 2026
    assert metadata["captured_at"].day == 5
    assert metadata["captured_at"].hour == 0


def test_extract_exif_metadata_ifdrational(tmp_path):
    """Exposição/ganho gravados como IFDRational (firmware Seestar)."""
    from PIL import Image
    from PIL.TiffImagePlugin import IFDRational

    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "Seestar"
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[33434] = IFDRational(2)
    exif_ifd[34855] = IFDRational(80)

    jpg_file = tmp_path / "ifdrational.jpg"
    img.save(jpg_file, exif=exif.tobytes())

    metadata = extract_exif_metadata(str(jpg_file))

    assert metadata["exposure_time"] == 2.0
    assert metadata["gain"] == 80


def test_extract_exif_metadata_missing_exif(tmp_path):
    """Ficheiros sem EXIF devolvem metadados vazios sem lançar exceções."""
    from PIL import Image

    img = Image.new("RGB", (16, 16))
    plain_file = tmp_path / "sem_exif.jpg"
    img.save(plain_file)

    metadata = extract_exif_metadata(str(plain_file))

    assert metadata == {
        "target_name": None,
        "exposure_time": None,
        "gain": None,
        "captured_at": None,
    }


def test_extract_image_metadata_dispatches_by_extension(tmp_path):
    """O extractor unificado escolhe FITS ou EXIF conforme a extensão."""
    from astropy.io import fits
    from PIL import Image

    fits_file = tmp_path / "alvo.fits"
    hdu = fits.PrimaryHDU()
    hdu.header["OBJECT"] = "NGC 7000"
    hdu.writeto(fits_file)
    assert extract_image_metadata(str(fits_file))["target_name"] == "NGC 7000"

    jpg_file = tmp_path / "alvo.jpg"
    img = Image.new("RGB", (16, 16))
    exif = img.getexif()
    exif[270] = "IC 5070"
    img.save(jpg_file, exif=exif.tobytes())
    assert extract_image_metadata(str(jpg_file))["target_name"] == "IC 5070"
