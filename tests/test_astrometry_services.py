# SPDX-License-Identifier: GPL-2.0-only
"""Testes dos serviços de plate solving (``app/astrometry/services.py``).

Cobrem a normalização do URL da API, a verificação de conectividade, a
gestão cifrada da chave, o repositório de auditoria, o solucionador ASTAP
(ejecução simulada via subprocess) e o adaptador Astrometry.net (rede
simulada via mock de ``requests``).
"""

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from astropy.io import fits

import app.astrometry.services as services_module
from app import db
from app.astrometry.services import (
    AstapPlateSolver,
    AstrometryNetPlateSolver,
    AstrometrySettingsService,
    ConnectivityService,
    PlateSolveAttemptRepository,
    PlateSolveResult,
    PlateSolveService,
    get_astrometry_base_url,
)
from app.models import GalleryImage, PlateSolveAttempt, User


def _cfg_app(**extra):
    """App simulada com ``config`` apenas para as funções de URL."""
    return SimpleNamespace(config=dict(extra))


# ---------------------------------------------------------------------------
# get_astrometry_base_url
# ---------------------------------------------------------------------------
def test_base_url_defaults_when_no_app_and_no_context(monkeypatch):
    """Sem app e sem contexto Flask usa o URL predefinido."""

    class _Boom:
        @property
        def config(self):
            raise RuntimeError("fora do contexto de aplicação")

    monkeypatch.setattr(services_module, "current_app", _Boom())
    assert get_astrometry_base_url() == "https://nova.astrometry.net/api"


def test_base_url_app_without_config_attribute():
    """App sem atributo ``config`` também recorre ao URL predefinido."""
    assert get_astrometry_base_url(SimpleNamespace()) == "https://nova.astrometry.net/api"


def test_base_url_rejects_invalid_scheme():
    """Esquemas não http(s) são rejeitados."""
    with pytest.raises(ValueError, match="inválido"):
        get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="ftp://nova.astrometry.net"))


def test_base_url_rejects_query_and_fragment():
    """Query string e fragmento são rejeitados."""
    with pytest.raises(ValueError, match="query string"):
        get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="https://api.example.com/?x=1"))
    with pytest.raises(ValueError, match="query string"):
        get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="https://api.example.com/#frag"))


def test_base_url_rejects_http_in_production():
    """Em produção o URL tem de ser HTTPS."""
    with pytest.raises(ValueError, match="HTTPS em produção"):
        get_astrometry_base_url(
            _cfg_app(ASTROMETRY_URL="http://nova.astrometry.net", ENVIRONMENT="Production")
        )


def test_base_url_allows_http_outside_production():
    """Fora de produção o HTTP é aceite (com aviso no log)."""
    url = get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="http://localhost:8000"))
    assert url == "http://localhost:8000/api"


def test_base_url_normalizes_path_and_slashes():
    """Caminho vazio ganha ``/api``; barras finais são removidas."""
    assert get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="https://api.example.com")) == (
        "https://api.example.com/api"
    )
    assert get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="https://api.example.com/")) == (
        "https://api.example.com/api"
    )
    assert get_astrometry_base_url(_cfg_app(ASTROMETRY_URL="https://api.example.com/custom/")) == (
        "https://api.example.com/custom"
    )


# ---------------------------------------------------------------------------
# ConnectivityService
# ---------------------------------------------------------------------------
def test_connectivity_target_hosts_from_configured_url(app, monkeypatch):
    """O host configurado em ASTROMETRY_URL entra nos destinos de teste."""
    monkeypatch.setitem(app.config, "ASTROMETRY_URL", "https://custom.example.com:8443/api/")
    hosts = ConnectivityService._target_hosts()
    assert ("custom.example.com", 8443) in hosts


def test_connectivity_target_hosts_default_ports(app, monkeypatch):
    """Sem porta explícita usa 443 (https) ou 80 (http)."""
    monkeypatch.setitem(app.config, "ASTROMETRY_URL", "https://solo.example.com")
    assert ("solo.example.com", 443) in ConnectivityService._target_hosts()
    monkeypatch.setitem(app.config, "ASTROMETRY_URL", "http://solo.example.com")
    assert ("solo.example.com", 80) in ConnectivityService._target_hosts()


def test_connectivity_target_hosts_fallback_on_invalid_url(app, monkeypatch):
    """Um URL inválido faz recuar para nova.astrometry.net:443."""

    def _boom():
        raise ValueError("URL inválido")

    monkeypatch.setattr(services_module, "get_astrometry_base_url", _boom)
    hosts = ConnectivityService._target_hosts()
    assert ("nova.astrometry.net", 443) in hosts


def test_connectivity_check_internet_success(monkeypatch):
    """Ligação TCP bem sucedida num dos destinos devolve True."""

    class _FakeSocket:
        def settimeout(self, _t):
            pass

        def connect(self, _addr):
            pass

        def close(self):
            pass

    monkeypatch.setattr(services_module.socket, "socket", lambda *a, **k: _FakeSocket())
    assert ConnectivityService.check_internet() is True


def test_connectivity_check_internet_failure(monkeypatch):
    """Todos os destinos falham → False."""

    class _DeadSocket:
        def settimeout(self, _t):
            pass

        def connect(self, _addr):
            raise OSError("sem rede")

        def close(self):
            pass

    monkeypatch.setattr(services_module.socket, "socket", lambda *a, **k: _DeadSocket())
    assert ConnectivityService.check_internet(hosts=(("192.0.2.1", 53),)) is False


def test_connectivity_check_internet_uses_custom_hosts(monkeypatch):
    """O parâmetro ``hosts`` substitui os destinos predefinidos."""
    seen = []

    class _RecordingSocket:
        def settimeout(self, _t):
            pass

        def connect(self, addr):
            seen.append(addr)
            raise OSError("x")

        def close(self):
            pass

    monkeypatch.setattr(services_module.socket, "socket", lambda *a, **k: _RecordingSocket())
    assert ConnectivityService.check_internet(hosts=(("198.51.100.7", 1234),)) is False
    assert seen == [("198.51.100.7", 1234)]


# ---------------------------------------------------------------------------
# AstrometrySettingsService
# ---------------------------------------------------------------------------
@pytest.fixture
def user(app):
    """Utilizador base para os testes de chave de API."""
    u = User(username="chave_user", email="chave@example.com")
    u.set_password("Segredo123")
    db.session.add(u)
    db.session.commit()
    return u


def test_get_api_key_from_user(user):
    """A chave do utilizador tem prioridade sobre a configuração da app."""
    user.astrometry_api_key = "chave-do-utilizador"
    db.session.commit()
    assert AstrometrySettingsService.get_api_key(user=user) == "chave-do-utilizador"


def test_get_api_key_from_app_param(user):
    """Sem chave no utilizador usa a configuração da app fornecida."""
    fake_app = _cfg_app(ASTROMETRY_API_KEY="chave-da-app")
    assert AstrometrySettingsService.get_api_key(user=user, app=fake_app) == "chave-da-app"


def test_get_api_key_from_current_app(app):
    """Sem app explícita lê de current_app.config."""
    app.config["ASTROMETRY_API_KEY"] = "chave-do-contexto"
    assert AstrometrySettingsService.get_api_key() == "chave-do-contexto"


def test_get_api_key_none_when_unavailable(monkeypatch):
    """Sem contexto Flask e sem app devolve None."""

    class _Boom:
        @property
        def config(self):
            raise RuntimeError("fora do contexto")

    monkeypatch.setattr(services_module, "current_app", _Boom())
    assert AstrometrySettingsService.get_api_key() is None


def test_set_api_key_strips_and_persists(user):
    """A chave é guardada sem espaços; None limpa a chave."""
    AstrometrySettingsService.set_api_key("  abc123  ", user=user)
    assert user.astrometry_api_key == "abc123"
    AstrometrySettingsService.set_api_key(None, user=user)
    assert user.astrometry_api_key is None  # pyrefly: ignore[unnecessary-comparison]


def test_mask_key_variants():
    """Chave curta fica toda mascarada; a longa mantém as pontas."""
    assert AstrometrySettingsService.mask_key(None) == ""
    assert AstrometrySettingsService.mask_key("   ") == "******"
    assert AstrometrySettingsService.mask_key("abc") == "******"
    assert AstrometrySettingsService.mask_key("abcdef123456") == "abc******456"


def test_is_configured(user):
    """``is_configured`` reflete a existência de chave não vazia."""
    assert AstrometrySettingsService.is_configured(user=user) is False
    AstrometrySettingsService.set_api_key("chave-x", user=user)
    assert AstrometrySettingsService.is_configured(user=user) is True


def test_test_connection_without_key():
    """Sem chave o teste de autenticação falha sem rede."""
    ok, msg = AstrometrySettingsService.test_connection("")
    assert ok is False
    assert "não fornecida" in msg


def test_test_connection_success():
    """Resposta 200 com sessão indica autenticação válida."""
    resp = SimpleNamespace(status_code=200, json=lambda: {"status": "success", "session": "s1"})
    with patch.object(services_module.requests, "post", return_value=resp):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is True
    assert "sucesso" in msg


def test_test_connection_api_rejects_key():
    """Resposta 200 sem sessão reporta o erro da API."""
    resp = SimpleNamespace(
        status_code=200, json=lambda: {"status": "error", "errormessage": "chave inválida"}
    )
    with patch.object(services_module.requests, "post", return_value=resp):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is False
    assert "chave inválida" in msg


def test_test_connection_http_error():
    """Códigos HTTP diferentes de 200 são reportados."""
    resp = SimpleNamespace(status_code=503)
    with patch.object(services_module.requests, "post", return_value=resp):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is False
    assert "503" in msg


def test_test_connection_timeout():
    """Timeout de rede é capturado sem exceção."""
    with patch.object(
        services_module.requests, "post", side_effect=services_module.requests.Timeout()
    ):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is False
    assert "tempo limite" in msg


def test_test_connection_request_exception():
    """Erros de rede genéricos reportam o tipo da exceção."""
    with patch.object(
        services_module.requests, "post", side_effect=services_module.requests.ConnectionError()
    ):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is False
    assert "ConnectionError" in msg


def test_test_connection_unexpected_exception():
    """Qualquer outra exceção produz mensagem genérica."""
    with patch.object(services_module.requests, "post", side_effect=ValueError("falha rara")):
        ok, msg = AstrometrySettingsService.test_connection("chave")
    assert ok is False
    assert "inesperado" in msg


# ---------------------------------------------------------------------------
# PlateSolveResult / PlateSolveAttemptRepository
# ---------------------------------------------------------------------------
def test_result_to_dict_serializable():
    """``to_dict`` expõe os campos públicos sem segredos."""
    res = PlateSolveResult(
        success=True,
        method="ASTAP",
        status="SUCESSO",
        message="ok",
        ra=10.0,
        dec=20.0,
    )
    data = res.to_dict()
    assert data["success"] is True
    assert data["ra"] == 10.0
    assert data["metadata"] == {}


def test_record_start_and_finish(user):
    """O ciclo de auditoria persiste os dados finais da tentativa."""
    attempt = PlateSolveAttemptRepository.record_start(
        image_path="/tmp/alvo.fits",
        method="ASTAP",
        attempt_order=1,
        user_id=user.id,
    )
    assert attempt.status == "INICIADA"
    assert attempt.filename == "alvo.fits"

    res = PlateSolveResult(
        success=True,
        method="ASTAP",
        status="SUCESSO",
        message="resolvido",
        ra=123.4,
        dec=-45.6,
        scale_arcsec_per_pixel=1.2,
        orientation_deg=90.0,
        fov_width_deg=2.5,
        fov_height_deg=1.8,
        solution_quality="A",
        wcs_file="/tmp/alvo.wcs",
        duration_ms=1500,
        exit_code=0,
        remote_id=None,
        metadata={"stdout": "log"},
    )
    finished = PlateSolveAttemptRepository.record_finish(attempt.id, res)
    assert finished is not None
    assert finished.status == "SUCESSO"
    assert finished.ra == 123.4
    assert finished.dec == -45.6
    assert finished.result_metadata == {"stdout": "log"}


def test_record_finish_unknown_attempt_returns_none(app):
    """Um id inexistente devolve None sem criar registos."""
    assert (
        PlateSolveAttemptRepository.record_finish(
            999999, PlateSolveResult(success=False, method="ASTAP", status="FALHOU", message="x")
        )
        is None
    )
    assert db.session.query(PlateSolveAttempt).count() == 0


# ---------------------------------------------------------------------------
# AstapPlateSolver.find_executable
# ---------------------------------------------------------------------------
def test_find_executable_returns_configured_path(tmp_path):
    """Um executável configurado e executável é devolvido directamente."""
    exe = tmp_path / "astap"
    exe.write_bytes(b"#!/bin/sh\n")
    exe.chmod(0o755)
    assert AstapPlateSolver.find_executable(str(exe)) == str(exe)


def test_find_executable_none_when_nothing_available(monkeypatch):
    """Sem candidatos válidos devolve None."""
    monkeypatch.setattr(services_module.shutil, "which", lambda name: None)
    monkeypatch.setattr(services_module.os.path, "exists", lambda p: False)
    assert AstapPlateSolver.find_executable("/caminho/ausente") is None


# ---------------------------------------------------------------------------
# AstapPlateSolver._read_wcs_header / parse_wcs_file
# ---------------------------------------------------------------------------
def _valid_wcs_bytes() -> bytes:
    """Cabeçalho FITS válido com solução TAN simples."""
    header = fits.Header()
    header["SIMPLE"] = True
    header["CRVAL1"] = 123.456
    header["CRVAL2"] = -45.6
    header["CDELT1"] = -0.0002
    header["CDELT2"] = 0.0002
    header["CTYPE1"] = "RA---TAN"
    header["CTYPE2"] = "DEC--TAN"
    header["NAXIS"] = 2
    header["NAXIS1"] = 100
    header["NAXIS2"] = 80
    return header.tostring().encode("ascii")


def test_parse_wcs_file_missing_returns_empty():
    """Ficheiro inexistente devolve dicionário vazio."""
    assert AstapPlateSolver.parse_wcs_file("/tmp/nao_existe_12345.wcs") == {}


def test_parse_wcs_file_empty_file(tmp_path):
    """Ficheiro vazio produz erro de parse registado em ``_parse_error``."""
    vazio = tmp_path / "vazio.wcs"
    vazio.write_bytes(b"")
    data = AstapPlateSolver.parse_wcs_file(str(vazio))
    assert "_parse_error" in data


def test_parse_wcs_file_text_fallback_to_padding(tmp_path):
    """Texto com newlines que falha o parse por linha recorre ao padding 80-col."""
    ficheiro = tmp_path / "texto.wcs"
    # Cartão inválido: o fromstring(sep="\n") levanta VerifyError e o
    # código recorre ao caminho de padding; o cartão malformado é ignorado.
    ficheiro.write_bytes(b"FOO = = =\n")
    data = AstapPlateSolver.parse_wcs_file(str(ficheiro))
    assert "FOO" not in data


def test_parse_wcs_file_padding_without_newlines(tmp_path):
    """Ficheiro sem newlines e não múltiplo de 80 é completado com espaços."""
    ficheiro = tmp_path / "sem_newline.wcs"
    raw = b"SIMPLE  =                    T".ljust(80) + b"END"
    assert len(raw) % 80 != 0 and b"\n" not in raw
    ficheiro.write_bytes(raw)
    data = AstapPlateSolver.parse_wcs_file(str(ficheiro))
    assert data.get("SIMPLE") in (True, "T")
    assert "_parse_error" not in data


def test_parse_wcs_file_extracts_typed_values(tmp_path):
    """Valores bool/int/float/str são extraídos; COMMENT/HISTORY/END ignorados."""
    ficheiro = tmp_path / "tipos.wcs"
    header = fits.Header()
    header["SIMPLE"] = True
    header["NAXIS"] = 2
    header["CRVAL1"] = 10.5
    header["CTYPE1"] = "RA---TAN"
    header["COMMENT"] = "comentario ascii"
    header["HISTORY"] = "historia ascii"
    ficheiro.write_bytes(header.tostring().encode("ascii"))
    data = AstapPlateSolver.parse_wcs_file(str(ficheiro))
    assert data["SIMPLE"] in (True, "T")
    assert data["NAXIS"] == 2
    assert data["CRVAL1"] == 10.5
    assert data["CTYPE1"] == "RA---TAN"
    assert "COMMENT" not in data
    assert "HISTORY" not in data
    assert "END" not in data


# ---------------------------------------------------------------------------
# AstapPlateSolver.get_image_dimensions
# ---------------------------------------------------------------------------
def test_image_dimensions_from_fits(tmp_path):
    """Dimensões lidas do cabeçalho FITS (NAXIS1/NAXIS2)."""
    path = tmp_path / "imagem.fits"
    data = fits.PrimaryHDU([[0.0, 1.0], [2.0, 3.0]])
    data.writeto(str(path), overwrite=True)
    assert AstapPlateSolver.get_image_dimensions(str(path)) == (2, 2)


def test_image_dimensions_fits_without_axis(tmp_path):
    """FITS sem NAXIS1/NAXIS2 devolve (None, None)."""
    path = tmp_path / "sem_eixo.fits"
    header = fits.Header()
    header["FOO"] = 1
    fits.PrimaryHDU(header=header).writeto(str(path), overwrite=True)
    assert AstapPlateSolver.get_image_dimensions(str(path)) == (None, None)


def test_image_dimensions_from_pil_image(tmp_path):
    """Imagens comuns (PNG) usam o PIL para obter as dimensões."""
    from PIL import Image

    path = tmp_path / "imagem.png"
    Image.new("RGB", (37, 19)).save(str(path))
    assert AstapPlateSolver.get_image_dimensions(str(path)) == (37, 19)


def test_image_dimensions_corrupted_file(tmp_path):
    """Ficheiro corrompido devolve (None, None) sem exceção."""
    path = tmp_path / "corrompido.jpg"
    path.write_bytes(b"isto nao e uma imagem")
    assert AstapPlateSolver.get_image_dimensions(str(path)) == (None, None)


# ---------------------------------------------------------------------------
# AstapPlateSolver.extract_solution_from_wcs
# ---------------------------------------------------------------------------
def test_extract_solution_full_wcs():
    """WCS completo calcula RA/Dec, escala, orientação e FOV."""
    wcs = {
        "CRVAL1": 123.456,
        "CRVAL2": -45.6,
        "CDELT1": -0.0002,
        "CDELT2": 0.0002,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
        "NAXIS1": 100,
        "NAXIS2": 80,
    }
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == pytest.approx(123.456)
    assert sol["dec"] == pytest.approx(-45.6)
    assert sol["scale_arcsec_per_pixel"] == pytest.approx(0.72, abs=0.01)
    assert sol["fov_width_deg"] == pytest.approx(0.02, abs=0.001)
    assert sol["fov_height_deg"] == pytest.approx(0.016, abs=0.001)


def test_extract_solution_fallback_image_dimensions():
    """Sem NAXIS no cabeçalho usa as dimensões da imagem como fallback."""
    wcs = {
        "CRVAL1": 10.0,
        "CRVAL2": 20.0,
        "CDELT1": -0.0005,
        "CDELT2": 0.0005,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
    }
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs, image_width=200, image_height=100)
    assert sol["fov_width_deg"] == pytest.approx(0.1, abs=0.005)
    assert sol["fov_height_deg"] == pytest.approx(0.05, abs=0.005)


def test_extract_solution_without_astrometry_keys():
    """Sem chaves de astrometria a escala/orientação/FOV ficam None."""
    wcs = {"CRVAL1": 10.0, "CRVAL2": 20.0}
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == 10.0
    assert sol["dec"] == 20.0
    assert sol["scale_arcsec_per_pixel"] is None
    assert sol["orientation_deg"] is None
    assert sol["fov_width_deg"] is None


def test_extract_solution_adds_default_ctype():
    """RA/Dec presentes sem CTYPE recebem RA---TAN/DEC--TAN por defeito."""
    wcs = {"CRVAL1": 55.0, "CRVAL2": -5.0, "CDELT1": -0.001, "CDELT2": 0.001}
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == 55.0
    assert sol["scale_arcsec_per_pixel"] is not None


def test_extract_solution_skips_non_string_keys_and_bad_values():
    """Valores inválidos para o cabeçalho FITS são ignorados sem rebentar."""
    wcs = {
        "BOA": "valor",
        "MAU": b"bytes-invalidos",
        "CRVAL1": 10.0,
        "CRVAL2": 20.0,
        "CDELT1": -0.0002,
        "CDELT2": 0.0002,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
    }
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == 10.0


def test_extract_solution_singular_matrix():
    """CDELT=0 produz matriz singular: WCS falha e só RA/Dec são devolvidos."""
    wcs = {
        "CRVAL1": 10.0,
        "CRVAL2": 20.0,
        "CDELT1": 0.0,
        "CDELT2": 0.0,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
    }
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == 10.0
    assert sol["scale_arcsec_per_pixel"] is None


def test_extract_solution_empty_dict():
    """Dicionário vazio devolve tudo None sem exceção."""
    sol = AstapPlateSolver.extract_solution_from_wcs({})
    assert sol["ra"] is None
    assert sol["dec"] is None


# ---------------------------------------------------------------------------
# AstapPlateSolver.solve
# ---------------------------------------------------------------------------
def _fake_astap(tmp_path) -> str:
    """Cria um executável falso e executável para o ASTAP."""
    exe = tmp_path / "astap"
    exe.write_bytes(b"#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    return str(exe)


def _png(tmp_path, name="alvo.png"):
    """Cria uma imagem PNG pequena e devolve o caminho."""
    from PIL import Image

    path = tmp_path / name
    Image.new("RGB", (40, 30)).save(str(path))
    return str(path)


def test_astap_solve_missing_image(tmp_path):
    """Imagem inexistente é reportada sem executar nada."""
    res = AstapPlateSolver.solve(str(tmp_path / "nao_existe.jpg"), astap_cli_path="/bin/true")
    assert res.success is False
    assert res.status == "FALHOU"
    assert "não encontrado" in res.message


def test_astap_solve_executable_missing(tmp_path, monkeypatch):
    """Sem executável ASTAP o estado é ASTAP_INDISPONIVEL."""
    monkeypatch.setattr(AstapPlateSolver, "find_executable", classmethod(lambda cls, p=None: None))
    res = AstapPlateSolver.solve(_png(tmp_path), astap_cli_path="/ausente/astap")
    assert res.success is False
    assert res.status == "ASTAP_INDISPONIVEL"


def test_astap_solve_success_with_hints(tmp_path, monkeypatch):
    """Solução válida com dicas RA/Dec/FOV injetadas no comando."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)
    wcs_path = tmp_path / "alvo.wcs"
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        wcs_path.write_bytes(_valid_wcs_bytes())
        return SimpleNamespace(returncode=0, stdout="ASTAP OK", stderr="")

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(
        image,
        astap_cli_path=exe,
        ra_hint=120.0,
        dec_hint=80.0,
        fov_hint=2.5,
    )
    assert res.success is True
    assert res.status == "SUCESSO"
    assert res.ra == pytest.approx(123.456)
    assert res.wcs_file == str(wcs_path)
    cmd = captured["cmd"]
    assert "-ra" in cmd and cmd[cmd.index("-ra") + 1] == "8.0000"
    assert "-spd" in cmd and cmd[cmd.index("-spd") + 1] == "170.0000"
    assert "-fov" in cmd and cmd[cmd.index("-fov") + 1] == "2.50"


def test_astap_solve_invalid_solution(tmp_path, monkeypatch):
    """WCS com coordenadas fora dos limites produz SOLUCAO_INVALIDA."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)
    wcs_path = tmp_path / "alvo.wcs"

    def fake_run(cmd, **kwargs):
        header = fits.Header()
        header["CRVAL1"] = 400.0
        header["CRVAL2"] = 20.0
        header["CDELT1"] = -0.0002
        header["CDELT2"] = 0.0002
        header["CTYPE1"] = "RA---TAN"
        header["CTYPE2"] = "DEC--TAN"
        wcs_path.write_bytes(header.tostring().encode("ascii"))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(image, astap_cli_path=exe)
    assert res.success is False
    assert res.status == "SOLUCAO_INVALIDA"


def test_astap_solve_no_wcs_removes_stale(tmp_path, monkeypatch):
    """WCS antigo é removido antes da execução; sem WCS novo é FALHOU."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)
    wcs_path = tmp_path / "alvo.wcs"
    wcs_path.write_bytes(b"wcs-antigo")

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="sem solução")

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(image, astap_cli_path=exe)
    assert res.success is False
    assert res.status == "FALHOU"
    assert res.error_detail is not None
    assert "sem solução" in res.error_detail
    # O WCS obsoleto foi removido e não recriado
    assert not wcs_path.exists()


def test_astap_solve_timeout(tmp_path, monkeypatch):
    """Timeout do subprocesso é reportado com estado TIMEOUT."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd="astap", timeout=120)

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(image, astap_cli_path=exe, timeout=120)
    assert res.success is False
    assert res.status == "TIMEOUT"
    assert "120" in res.message


def test_astap_solve_generic_exception(tmp_path, monkeypatch):
    """Exceções do sistema de ficheiros produzem FALHOU com o tipo do erro."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)

    def fake_run(cmd, **kwargs):
        raise OSError("permissão negada")

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(image, astap_cli_path=exe)
    assert res.success is False
    assert res.status == "FALHOU"
    assert "OSError" in res.message


# ---------------------------------------------------------------------------
# AstrometryNetPlateSolver.solve
# ---------------------------------------------------------------------------
def _resp(status_code=200, json_data=None):
    """Resposta HTTP simulada para os mocks de ``requests``."""
    return SimpleNamespace(
        status_code=status_code,
        json=lambda: json_data if json_data is not None else {},
    )


def _login_ok():
    return _resp(200, {"status": "success", "session": "sess-1"})


def _upload_ok():
    return _resp(200, {"status": "success", "subid": 777})


def _calib_ok():
    return _resp(
        200,
        {"ra": 10.5, "dec": -20.25, "pixscale": 1.25, "orientation": 90.0, "radius": 1.5},
    )


def test_net_solve_without_api_key(tmp_path):
    """Chave vazia produz API_NAO_CONFIGURADA sem tocar na rede."""
    res = AstrometryNetPlateSolver.solve(str(tmp_path / "x.jpg"), api_key="")
    assert res.success is False
    assert res.status == "API_NAO_CONFIGURADA"


def test_net_solve_missing_image(tmp_path):
    """Imagem inexistente produz FALHA_SUBMISSAO."""
    res = AstrometryNetPlateSolver.solve(str(tmp_path / "x.jpg"), api_key="chave")
    assert res.success is False
    assert res.status == "FALHA_SUBMISSAO"
    assert "não encontrado" in res.message


def test_net_solve_login_http_error(tmp_path):
    """HTTP não-200 no login produz FALHA_AUTENTICACAO."""
    image = _png(tmp_path)
    with patch.object(services_module.requests, "post", return_value=_resp(503)):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_AUTENTICACAO"
    assert res.error_detail is not None
    assert "503" in res.error_detail


def test_net_solve_login_rejected(tmp_path):
    """Login recusado pela API reporta a mensagem de erro."""
    image = _png(tmp_path)
    rejected = _resp(200, {"status": "error", "errormessage": "chave inválida"})
    with patch.object(services_module.requests, "post", return_value=rejected):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_AUTENTICACAO"
    assert "chave inválida" in res.message


def test_net_solve_login_timeout(tmp_path):
    """Timeout no login produz estado TIMEOUT."""
    image = _png(tmp_path)
    with patch.object(
        services_module.requests, "post", side_effect=services_module.requests.Timeout()
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "TIMEOUT"
    assert "autenticação" in res.message


def test_net_solve_login_network_error(tmp_path):
    """Erro de rede no login produz FALHA_AUTENTICACAO com o tipo."""
    image = _png(tmp_path)
    with patch.object(
        services_module.requests, "post", side_effect=services_module.requests.ConnectionError()
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_AUTENTICACAO"
    assert res.error_detail is not None
    assert "ConnectionError" in res.error_detail


def test_net_solve_upload_http_error(tmp_path):
    """HTTP não-200 no upload produz FALHA_SUBMISSAO."""
    image = _png(tmp_path)
    with patch.object(services_module.requests, "post", side_effect=[_login_ok(), _resp(500)]):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_SUBMISSAO"
    assert "500" in res.message


def test_net_solve_upload_rejected_with_hints(tmp_path):
    """Rejeição do upload e dicas RA/Dec/radius viajam no request-json."""
    image = _png(tmp_path)
    uploads: list = []

    def fake_post(url, **kwargs):
        if "/login" in url:
            return _login_ok()
        uploads.append(kwargs.get("data"))
        return _resp(200, {"status": "error", "errormessage": "imagem rejeitada"})

    with patch.object(services_module.requests, "post", side_effect=fake_post):
        res = AstrometryNetPlateSolver.solve(
            image, api_key="chave", ra_hint=10.0, dec_hint=20.0, radius_hint=3.0
        )
    assert res.status == "FALHA_SUBMISSAO"
    assert "imagem rejeitada" in res.message
    payload = json.loads(uploads[0]["request-json"])
    assert payload["center_ra"] == 10.0
    assert payload["center_dec"] == 20.0
    assert payload["radius"] == 3.0


def test_net_solve_upload_network_error(tmp_path):
    """Erro de rede no upload produz FALHA_SUBMISSAO."""
    image = _png(tmp_path)
    with patch.object(
        services_module.requests,
        "post",
        side_effect=[_login_ok(), services_module.requests.ConnectionError()],
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_SUBMISSAO"
    assert "rede" in res.message


def test_net_solve_no_job_id_timeout(tmp_path, monkeypatch):
    """Sem atribuição de Job ID dentro do timeout o estado é TIMEOUT."""
    image = _png(tmp_path)
    monkeypatch.setattr(services_module.time, "sleep", lambda _s: None)

    def fake_post(url, **kwargs):
        return _login_ok() if "/login" in url else _upload_ok()

    def fake_get(url, **kwargs):
        # A submission nunca atribui job
        return _resp(200, {"jobs": []})

    with (
        patch.object(services_module.requests, "post", side_effect=fake_post),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave", timeout=0)
    assert res.status == "TIMEOUT"
    assert res.error_detail is not None
    assert "Job ID" in res.error_detail


def test_net_solve_success(tmp_path):
    """Ciclo completo: login → upload → job → calibração → SUCESSO."""
    image = _png(tmp_path)

    def fake_get(url, **kwargs):
        if "/submissions/" in url:
            return _resp(200, {"jobs": [42]})
        if "/calibration" in url:
            return _calib_ok()
        return _resp(200, {"status": "success"})

    with (
        patch.object(services_module.requests, "post", side_effect=[_login_ok(), _upload_ok()]),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.success is True
    assert res.status == "SUCESSO"
    assert res.ra == pytest.approx(10.5)
    assert res.dec == pytest.approx(-20.25)
    assert res.scale_arcsec_per_pixel == 1.25
    assert res.orientation_deg == 90.0
    assert res.fov_width_deg == 3.0
    assert res.remote_id == "42"
    assert res.metadata == {"job_id": 42, "submission_id": 777}


def test_net_solve_calibration_missing_times_out(tmp_path, monkeypatch):
    """Calibração indisponível interrompe o polling e termina em TIMEOUT."""
    image = _png(tmp_path)
    monkeypatch.setattr(services_module.time, "sleep", lambda _s: None)

    def fake_get(url, **kwargs):
        if "/submissions/" in url:
            return _resp(200, {"jobs": [42]})
        if "/calibration" in url:
            return _resp(404)
        # Job concluído: a calibração é pedida mas falha → break do polling
        return _resp(200, {"status": "success"})

    with (
        patch.object(services_module.requests, "post", side_effect=[_login_ok(), _upload_ok()]),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave", timeout=1)
    assert res.status == "TIMEOUT"
    assert res.remote_id == "42"


def test_net_solve_job_failure(tmp_path):
    """Job em estado failure produz FALHA_PROCESSAMENTO_REMOTO."""
    image = _png(tmp_path)

    def fake_get(url, **kwargs):
        if "/submissions/" in url:
            return _resp(200, {"jobs": [42]})
        return _resp(200, {"status": "failure"})

    with (
        patch.object(services_module.requests, "post", side_effect=[_login_ok(), _upload_ok()]),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave")
    assert res.status == "FALHA_PROCESSAMENTO_REMOTO"
    assert res.remote_id == "42"


def test_net_solve_job_polling_errors_then_timeout(tmp_path, monkeypatch):
    """Exceções no polling do job são engolidas até esgotar o timeout."""
    image = _png(tmp_path)
    monkeypatch.setattr(services_module.time, "sleep", lambda _s: None)

    def fake_get(url, **kwargs):
        if "/submissions/" in url:
            return _resp(200, {"jobs": [42]})
        raise services_module.requests.ConnectionError("queda")

    with (
        patch.object(services_module.requests, "post", side_effect=[_login_ok(), _upload_ok()]),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave", timeout=1)
    assert res.status == "TIMEOUT"
    assert res.error_detail is not None
    assert "não concluído" in res.error_detail


# ---------------------------------------------------------------------------
# PlateSolveService.solve_image — orquestrador com auditoria e fallback
# ---------------------------------------------------------------------------
@pytest.fixture
def gallery_image(app, user, tmp_path):
    """Imagem da galeria por resolver."""
    path = tmp_path / "obra.jpg"
    path.write_bytes(b"dados")
    img = GalleryImage(
        filename="obra.jpg",
        title="Obra",
        filepath=str(path),
        user_id=user.id,
        plate_solved=False,
        astrometry_job_id="job-antigo",
    )
    db.session.add(img)
    db.session.commit()
    return img


def _ok_result():
    return PlateSolveResult(
        success=True,
        method="ASTAP",
        status="SUCESSO",
        message="resolvido",
        ra=111.0,
        dec=-22.0,
    )


def _fail_result(method="ASTAP", status="FALHOU"):
    return PlateSolveResult(success=False, method=method, status=status, message="falhou")


def test_solve_image_astap_success_updates_gallery(app, gallery_image, monkeypatch):
    """ASTAP com sucesso actualiza a imagem e regista uma única tentativa."""
    monkeypatch.setattr(AstapPlateSolver, "solve", classmethod(lambda cls, **kwargs: _ok_result()))
    service = PlateSolveService(app)
    res = service.solve_image(gallery_image.filepath, image_id=gallery_image.id)
    assert res.success is True
    assert gallery_image.plate_solved is True
    assert gallery_image.ra == 111.0
    assert gallery_image.astrometry_job_id is None
    attempts = db.session.query(PlateSolveAttempt).all()
    assert len(attempts) == 1
    assert attempts[0].status == "SUCESSO"


def test_solve_image_force_astap_no_fallback(app, gallery_image, monkeypatch):
    """Com force_method='ASTAP' não há fallback online."""
    monkeypatch.setattr(
        AstapPlateSolver, "solve", classmethod(lambda cls, **kwargs: _fail_result())
    )

    def _no_internet(*_a, **_k):
        raise AssertionError("não deveria verificar conectividade")

    monkeypatch.setattr(ConnectivityService, "check_internet", _no_internet)
    service = PlateSolveService(app)
    res = service.solve_image(
        gallery_image.filepath, image_id=gallery_image.id, force_method="ASTAP"
    )
    assert res.status == "FALHOU"
    assert gallery_image.plate_solved is False


def test_solve_image_without_internet(app, gallery_image, monkeypatch):
    """Sem Internet o fallback regista SEM_INTERNET."""
    monkeypatch.setattr(
        AstapPlateSolver, "solve", classmethod(lambda cls, **kwargs: _fail_result())
    )
    monkeypatch.setattr(
        ConnectivityService, "check_internet", classmethod(lambda cls, **kwargs: False)
    )
    service = PlateSolveService(app)
    res = service.solve_image(gallery_image.filepath, image_id=gallery_image.id)
    assert res.status == "SEM_INTERNET"
    attempts = db.session.query(PlateSolveAttempt).order_by(PlateSolveAttempt.attempt_order).all()
    assert [a.status for a in attempts] == ["FALHOU", "SEM_INTERNET"]


def test_solve_image_without_api_key(app, gallery_image, user, monkeypatch):
    """Sem chave de API o fallback regista API_NAO_CONFIGURADA."""
    monkeypatch.setattr(
        AstapPlateSolver, "solve", classmethod(lambda cls, **kwargs: _fail_result())
    )
    monkeypatch.setattr(
        ConnectivityService, "check_internet", classmethod(lambda cls, **kwargs: True)
    )
    service = PlateSolveService(app)
    res = service.solve_image(gallery_image.filepath, image_id=gallery_image.id, user_id=user.id)
    assert res.status == "API_NAO_CONFIGURADA"
    assert gallery_image.plate_solved is False


def test_solve_image_online_fallback_success(app, gallery_image, user, monkeypatch):
    """Com Internet e chave, o fallback remoto resolve e actualiza a imagem."""
    monkeypatch.setattr(
        AstapPlateSolver, "solve", classmethod(lambda cls, **kwargs: _fail_result())
    )
    monkeypatch.setattr(
        ConnectivityService, "check_internet", classmethod(lambda cls, **kwargs: True)
    )
    user.astrometry_api_key = "chave-online"
    db.session.commit()

    online = PlateSolveResult(
        success=True, method="ASTROMETRY_NET", status="SUCESSO", message="ok", ra=5.0, dec=6.0
    )
    monkeypatch.setattr(
        AstrometryNetPlateSolver, "solve", classmethod(lambda cls, **kwargs: online)
    )
    service = PlateSolveService(app)
    res = service.solve_image(gallery_image.filepath, image_id=gallery_image.id, user_id=user.id)
    assert res.method == "ASTROMETRY_NET"
    assert gallery_image.plate_solved is True
    assert gallery_image.ra == 5.0
    attempts = db.session.query(PlateSolveAttempt).order_by(PlateSolveAttempt.attempt_order).all()
    assert [a.method for a in attempts] == ["ASTAP", "ASTROMETRY_NET"]


def test_solve_image_force_online_skips_astap(app, gallery_image, user, monkeypatch):
    """Com force_method='ASTROMETRY_NET' o ASTAP nem é executado."""

    def _no_astap(cls, **kwargs):
        raise AssertionError("ASTAP não deveria ser executado")

    monkeypatch.setattr(AstapPlateSolver, "solve", classmethod(_no_astap))
    monkeypatch.setattr(
        ConnectivityService, "check_internet", classmethod(lambda cls, **kwargs: True)
    )
    user.astrometry_api_key = "chave-online"
    db.session.commit()

    online = PlateSolveResult(
        success=True, method="ASTROMETRY_NET", status="SUCESSO", message="ok", ra=1.0, dec=2.0
    )
    monkeypatch.setattr(
        AstrometryNetPlateSolver, "solve", classmethod(lambda cls, **kwargs: online)
    )
    service = PlateSolveService(app)
    res = service.solve_image(
        gallery_image.filepath,
        image_id=gallery_image.id,
        user_id=user.id,
        force_method="ASTROMETRY_NET",
    )
    assert res.method == "ASTROMETRY_NET"
    attempts = db.session.query(PlateSolveAttempt).all()
    assert len(attempts) == 1
    assert attempts[0].attempt_order == 2


# ---------------------------------------------------------------------------
# Ramos residuais: exceções defensivas
# ---------------------------------------------------------------------------
def test_extract_solution_invalid_units_logged():
    """CUNIT inválido constrói o WCS mas falha nas escalas (erro registado)."""
    wcs = {
        "CRVAL1": 10.0,
        "CRVAL2": 20.0,
        "CDELT1": -0.0002,
        "CDELT2": 0.0002,
        "CTYPE1": "RA---TAN",
        "CTYPE2": "DEC--TAN",
        "CUNIT1": "banana",
        "CUNIT2": "banana",
    }
    sol = AstapPlateSolver.extract_solution_from_wcs(wcs)
    assert sol["ra"] == 10.0
    assert sol["scale_arcsec_per_pixel"] is None


def test_astap_solve_wcs_path_is_directory(tmp_path, monkeypatch):
    """Um ``.wcs`` que é directório sobrevive à remoção e falha o parse."""
    image = _png(tmp_path)
    exe = _fake_astap(tmp_path)
    wcs_dir = tmp_path / "alvo.wcs"
    wcs_dir.mkdir()

    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(services_module.subprocess, "run", fake_run)
    res = AstapPlateSolver.solve(image, astap_cli_path=exe)
    # O directório não foi removido (os.remove falhou) e o parse falhou
    assert wcs_dir.exists()
    assert res.success is False
    assert res.status == "SOLUCAO_INVALIDA"


def test_net_solve_submission_polling_errors(app, tmp_path, monkeypatch):
    """Exceções no polling da submission são engolidas até ao timeout."""
    image = _png(tmp_path)
    monkeypatch.setattr(services_module.time, "sleep", lambda _s: None)

    def fake_post(url, **kwargs):
        return _login_ok() if "/login" in url else _upload_ok()

    def fake_get(url, **kwargs):
        raise services_module.requests.ConnectionError("queda")

    with (
        patch.object(services_module.requests, "post", side_effect=fake_post),
        patch.object(services_module.requests, "get", side_effect=fake_get),
    ):
        res = AstrometryNetPlateSolver.solve(image, api_key="chave", timeout=1)
    assert res.status == "TIMEOUT"
    assert res.error_detail is not None
    assert "Job ID" in res.error_detail
