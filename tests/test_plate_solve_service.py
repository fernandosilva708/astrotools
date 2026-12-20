# SPDX-License-Identifier: GPL-2.0-only
"""Suite de testes unitários e de integração para o sistema avançado de Plate Solving."""

from unittest.mock import MagicMock, patch

import pytest

from app import db
from app.astrometry.services import (
    AstapPlateSolver,
    AstrometryNetPlateSolver,
    AstrometrySettingsService,
    ConnectivityService,
    PlateSolveAttemptRepository,
    PlateSolveResult,
    PlateSolveService,
)
from app.models import GalleryImage, PlateSolveAttempt, User


@pytest.fixture
def test_user(app):
    """Cria um utilizador de teste na base de dados."""
    user = User(username="astronomer", email="astronomer@example.com")
    user.set_password("Secret123!")
    user.astrometry_api_key = "vldbtestkey12345678"
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def dummy_image_file(tmp_path):
    """Cria um ficheiro de imagem temporário."""
    img_path = tmp_path / "m31_test.jpg"
    img_path.write_bytes(b"dummy image bytes")
    return str(img_path)


@pytest.fixture
def test_gallery_image(test_user, dummy_image_file):
    """Cria um registo de GalleryImage associado."""
    img = GalleryImage(
        filename="m31_test.jpg",
        title="Galáxia de Andrómeda",
        filepath=dummy_image_file,
        user_id=test_user.id,
    )
    db.session.add(img)
    db.session.commit()
    return img


# ---------------------------------------------------------------------------
# CENÁRIO 1: ASTAP resolve a imagem com sucesso (Astrometry.net NÃO é chamado)
# ---------------------------------------------------------------------------
def test_1_astap_success_no_fallback(app, test_gallery_image, test_user):
    """ASTAP resolve com sucesso -> Astrometry.net não deve ser chamado, 1 tentativa com SUCESSO."""
    dummy_result = PlateSolveResult(
        success=True,
        method="ASTAP",
        status="SUCESSO",
        message="Imagem resolvida localmente com ASTAP.",
        ra=10.6847,
        dec=41.2687,
        scale_arcsec_per_pixel=1.52,
        orientation_deg=45.0,
        fov_width_deg=1.2,
        fov_height_deg=0.8,
        duration_ms=450,
        exit_code=0,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=dummy_result) as mock_astap,
        patch.object(AstrometryNetPlateSolver, "solve") as mock_online,
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is True
        assert res.method == "ASTAP"
        assert res.status == "SUCESSO"
        assert res.ra is not None
        assert res.dec is not None
        assert round(res.ra, 4) == 10.6847
        assert round(res.dec, 4) == 41.2687

        # Verifica que Astrometry.net NÃO foi invocado
        mock_online.assert_not_called()
        mock_astap.assert_called_once()

        # Verifica auditoria na base de dados
        attempts = PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id).all()
        assert len(attempts) == 1
        assert attempts[0].method == "ASTAP"
        assert attempts[0].status == "SUCESSO"
        assert attempts[0].attempt_order == 1
        assert round(attempts[0].ra, 4) == 10.6847

        # Verifica que os campos da imagem foram atualizados
        db.session.refresh(test_gallery_image)
        assert test_gallery_image.plate_solved is True
        assert round(test_gallery_image.ra, 4) == 10.6847


# ---------------------------------------------------------------------------
# CENÁRIO 2: ASTAP falha e há Internet + chave -> Astrometry.net é chamado
# ---------------------------------------------------------------------------
def test_2_astap_fails_fallback_to_astrometry_success(app, test_gallery_image, test_user):
    """ASTAP falha -> Fallback para Astrometry.net com 2 tentativas registadas."""
    astap_fail = PlateSolveResult(
        success=False,
        method="ASTAP",
        status="FALHOU",
        message="ASTAP não encontrou estrelas suficientes.",
        error_detail="Exit code 1",
        duration_ms=300,
        exit_code=1,
    )
    online_ok = PlateSolveResult(
        success=True,
        method="ASTROMETRY_NET",
        status="SUCESSO",
        message="Imagem resolvida com sucesso via Astrometry.net.",
        ra=10.6847,
        dec=41.2687,
        scale_arcsec_per_pixel=1.52,
        remote_id="job_998877",
        duration_ms=5000,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=astap_fail) as mock_astap,
        patch.object(ConnectivityService, "check_internet", return_value=True) as mock_net,
        patch.object(AstrometryNetPlateSolver, "solve", return_value=online_ok) as mock_online,
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is True
        assert res.method == "ASTROMETRY_NET"
        assert res.status == "SUCESSO"

        mock_astap.assert_called_once()
        mock_net.assert_called_once()
        mock_online.assert_called_once()

        # Devem existir 2 tentativas registadas
        attempts = (
            PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id)
            .order_by(PlateSolveAttempt.attempt_order)
            .all()
        )
        assert len(attempts) == 2
        assert attempts[0].method == "ASTAP"
        assert attempts[0].status == "FALHOU"
        assert attempts[1].method == "ASTROMETRY_NET"
        assert attempts[1].status == "SUCESSO"
        assert attempts[1].remote_id == "job_998877"


# ---------------------------------------------------------------------------
# CENÁRIO 3: ASTAP não está instalado -> ASTAP_INDISPONIVEL + fallback
# ---------------------------------------------------------------------------
def test_3_astap_not_installed(app, test_gallery_image, test_user):
    """ASTAP não instalado -> ASTAP_INDISPONIVEL registado e fallback se houver rede."""
    astap_missing = PlateSolveResult(
        success=False,
        method="ASTAP",
        status="ASTAP_INDISPONIVEL",
        message="O executável ASTAP não está instalado.",
        duration_ms=10,
    )
    online_ok = PlateSolveResult(
        success=True,
        method="ASTROMETRY_NET",
        status="SUCESSO",
        message="Resolvido via Astrometry.net.",
        ra=20.0,
        dec=15.0,
        duration_ms=3000,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=astap_missing),
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(AstrometryNetPlateSolver, "solve", return_value=online_ok),
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is True
        attempts = (
            PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id)
            .order_by(PlateSolveAttempt.attempt_order)
            .all()
        )
        assert len(attempts) == 2
        assert attempts[0].status == "ASTAP_INDISPONIVEL"
        assert attempts[1].status == "SUCESSO"


# ---------------------------------------------------------------------------
# CENÁRIO 4: ASTAP excede o timeout -> TIMEOUT + fallback
# ---------------------------------------------------------------------------
def test_4_astap_timeout(app, test_gallery_image, test_user):
    """ASTAP atinge timeout -> TIMEOUT registado e fallback aplicado."""
    astap_timeout = PlateSolveResult(
        success=False,
        method="ASTAP",
        status="TIMEOUT",
        message="O processo ASTAP excedeu o tempo limite.",
        duration_ms=120000,
    )
    online_ok = PlateSolveResult(
        success=True,
        method="ASTROMETRY_NET",
        status="SUCESSO",
        message="Resolvido online.",
        ra=50.0,
        dec=25.0,
        duration_ms=4000,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=astap_timeout),
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(AstrometryNetPlateSolver, "solve", return_value=online_ok),
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is True
        attempts = (
            PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id)
            .order_by(PlateSolveAttempt.attempt_order)
            .all()
        )
        assert len(attempts) == 2
        assert attempts[0].status == "TIMEOUT"
        assert attempts[1].status == "SUCESSO"


# ---------------------------------------------------------------------------
# CENÁRIO 5: ASTAP falha e NÃO há Internet -> SEM_INTERNET, sem chamar API
# ---------------------------------------------------------------------------
def test_5_astap_fails_no_internet(app, test_gallery_image, test_user):
    """ASTAP falha e sem Internet -> Não chama Astrometry.net e devolve SEM_INTERNET."""
    astap_fail = PlateSolveResult(
        success=False,
        method="ASTAP",
        status="FALHOU",
        message="ASTAP falhou.",
        duration_ms=200,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=astap_fail),
        patch.object(ConnectivityService, "check_internet", return_value=False),
        patch.object(AstrometryNetPlateSolver, "solve") as mock_online,
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is False
        assert res.status == "SEM_INTERNET"
        mock_online.assert_not_called()

        attempts = (
            PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id)
            .order_by(PlateSolveAttempt.attempt_order)
            .all()
        )
        assert len(attempts) == 2
        assert attempts[0].status == "FALHOU"
        assert attempts[1].status == "SEM_INTERNET"


# ---------------------------------------------------------------------------
# CENÁRIO 6: ASTAP falha, há Internet, mas CHAVE NÃO CONFIGURADA
# ---------------------------------------------------------------------------
def test_6_astap_fails_no_api_key(app, test_gallery_image, test_user):
    """ASTAP falha, há rede, mas chave vazia -> API_NAO_CONFIGURADA."""
    test_user.astrometry_api_key = None
    db.session.commit()

    astap_fail = PlateSolveResult(
        success=False,
        method="ASTAP",
        status="FALHOU",
        message="ASTAP falhou.",
        duration_ms=100,
    )

    with (
        patch.object(AstapPlateSolver, "solve", return_value=astap_fail),
        patch.object(ConnectivityService, "check_internet", return_value=True),
        patch.object(AstrometryNetPlateSolver, "solve") as mock_online,
    ):
        service = PlateSolveService(app)
        res = service.solve_image(
            image_path=test_gallery_image.filepath,
            image_id=test_gallery_image.id,
            user_id=test_user.id,
        )

        assert res.success is False
        assert res.status == "API_NAO_CONFIGURADA"
        mock_online.assert_not_called()

        attempts = (
            PlateSolveAttempt.query.filter_by(image_id=test_gallery_image.id)
            .order_by(PlateSolveAttempt.attempt_order)
            .all()
        )
        assert len(attempts) == 2
        assert attempts[1].status == "API_NAO_CONFIGURADA"


# ---------------------------------------------------------------------------
# CENÁRIO 7: Falha de autenticação no Astrometry.net -> FALHA_AUTENTICACAO sem segredos
# ---------------------------------------------------------------------------
def test_7_astrometry_auth_failure_no_secret_leak(app, dummy_image_file):
    """Falha de autenticação na API remota não deve expor a chave de API em logs ou detalhes."""
    secret_key = "super_secret_astrometry_api_key_12345"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"status": "error", "errormessage": "Invalid API key"}

    with patch("requests.post", return_value=mock_resp):
        res = AstrometryNetPlateSolver.solve(
            image_path=dummy_image_file,
            api_key=secret_key,
        )

        assert res.success is False
        assert res.status == "FALHA_AUTENTICACAO"
        # Garante que a chave NÃO está no erro, mensagem ou metadados
        assert secret_key not in res.message
        assert secret_key not in (res.error_detail or "")
        assert secret_key not in str(res.metadata)


# ---------------------------------------------------------------------------
# CENÁRIO 8: Chave de API cifrada e mascarada
# ---------------------------------------------------------------------------
def test_8_api_key_encryption_and_masking(app, test_user):
    """A chave deve ser cifrada na BD e devolvida mascarada para a interface."""
    raw_key = "abcdefgh12345678ijklmnop"
    test_user.astrometry_api_key = raw_key
    db.session.commit()

    # Na base de dados bruta, o valor deve estar encriptado (não igual a raw_key)
    assert test_user._astrometry_api_key != raw_key
    assert "gAAAA" in test_user._astrometry_api_key  # Cabeçalho típico Fernet

    # Desencriptada em memória
    assert test_user.astrometry_api_key == raw_key

    # Mascaramento
    masked = AstrometrySettingsService.mask_key(raw_key)
    assert masked.startswith("abc")
    assert masked.endswith("nop")
    assert "********" in masked
    assert raw_key not in masked


# ---------------------------------------------------------------------------
# CENÁRIO 9: Persistência e integridade referencial ao eliminar imagem
# ---------------------------------------------------------------------------
def test_9_persistence_and_cascade_safety(app, test_gallery_image, test_user):
    """Validar persistência de PlateSolveAttempt e preservação com image_id=NULL se a imagem for apagada."""
    attempt = PlateSolveAttemptRepository.record_start(
        image_path=test_gallery_image.filepath,
        method="ASTAP",
        attempt_order=1,
        filename=test_gallery_image.filename,
        image_id=test_gallery_image.id,
        user_id=test_user.id,
    )
    result = PlateSolveResult(
        success=True,
        method="ASTAP",
        status="SUCESSO",
        message="Resolvido.",
        ra=10.0,
        dec=20.0,
        duration_ms=250,
    )
    PlateSolveAttemptRepository.record_finish(attempt.id, result)

    db.session.refresh(attempt)
    assert attempt.status == "SUCESSO"
    assert attempt.image_id == test_gallery_image.id

    # Ao eliminar a imagem, o registo da tentativa NÃO deve ser destruído (mantém auditoria)
    db.session.delete(test_gallery_image)
    db.session.commit()

    persisted_attempt = PlateSolveAttempt.query.get(attempt.id)
    assert persisted_attempt is not None
    assert persisted_attempt.image_id is None
    assert persisted_attempt.status == "SUCESSO"


# ---------------------------------------------------------------------------
# CENÁRIO 10: Normalização de coordenadas WCS e validação de limites astronómicos
# ---------------------------------------------------------------------------
def test_10_wcs_coordinate_normalization(tmp_path):
    """Validar cálculos matemáticos de RA, Dec, Escala, Rotação e FOV a partir de WCS."""
    wcs_dict = {
        "CRVAL1": 180.5,
        "CRVAL2": -25.25,
        "NAXIS1": 2000,
        "NAXIS2": 1500,
        "CD1_1": -0.000416666,  # ~1.5 arcsec/px
        "CD1_2": 0.0,
        "CD2_1": 0.0,
        "CD2_2": 0.000416666,
    }

    sol = AstapPlateSolver.extract_solution_from_wcs(wcs_dict)

    assert sol["ra"] == 180.5
    assert sol["dec"] == -25.25
    assert sol["scale_arcsec_per_pixel"] == pytest.approx(1.5, rel=1e-2)
    assert sol["fov_width_deg"] == pytest.approx(0.8333, rel=1e-2)
    assert sol["fov_height_deg"] == pytest.approx(0.6250, rel=1e-2)
