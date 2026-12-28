# SPDX-License-Identifier: GPL-2.0-only
"""Testes do serviço de efemérides (``app/ephemeris/service.py``).

Cobre os ramos que dependem de I/O real (kernel DE440, downloads MPC/TLE)
com mocks e directórios temporários, sem tocar na rede.
"""

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import app.ephemeris.service as service
from app import db
from app.models import CelestialObject

# Kernel DE440 local para validação numérica (mesmo padrão dos testes de
# visibilidade); os testes com ``skipif`` correm só quando está disponível.
_DE440 = Path(__file__).resolve().parent.parent / "instance" / "ephem_data" / "de440.bsp"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Redirecciona DATA_PATH para um directório temporário limpo."""
    monkeypatch.setattr(service, "DATA_PATH", str(tmp_path))
    return tmp_path


# -- _LazyResource -------------------------------------------------------------


def test_lazy_resource_iter_e_call():
    factory_calls = []

    def factory():
        factory_calls.append(1)
        return [1, 2, 3]

    lazy = service._LazyResource(factory)
    assert list(lazy) == [1, 2, 3]
    assert factory_calls  # a fábrica foi invocada


def test_lazy_resource_call_invoca_o_recurso_resolvido():
    lazy = service._LazyResource(lambda: lambda x: x * 2)
    assert lazy(3) == 6


def test_lazy_resource_radd_sub_rsub():
    lazy = service._LazyResource(lambda: 3)
    assert 5 + lazy == 8  # __radd__
    assert lazy - 4 == -1  # __sub__ (3 - 4)
    assert 4 - lazy == 1  # __rsub__


def test_lazy_resource_getitem_e_add():
    dados = {"a": 1}
    lazy = service._LazyResource(lambda: dados)
    assert lazy["a"] == 1  # __getitem__
    lazy_lista = service._LazyResource(lambda: [1])
    assert (lazy_lista + [2]) == [1, 2]  # __add__


def test_lazy_resource_repr_nomeado_e_anonimo():
    def named_factory():
        return 1

    class Anonymous:
        def __call__(self):
            return 1

    assert "named_factory" in repr(service._LazyResource(named_factory))
    assert "anónimo" in repr(service._LazyResource(Anonymous()))


# -- reset_ephemeris_cache ------------------------------------------------------


def test_reset_ephemeris_cache_tolera_falha_ao_fechar():
    class KernelComFalha:
        def close(self):
            raise RuntimeError("falha ao fechar")

    service._planets_instance = KernelComFalha()
    try:
        service.reset_ephemeris_cache()  # não deve propagar a exceção
        assert service._planets_instance is None
    finally:
        service._planets_instance = None


# -- get_planets / validate_de440_kernel ---------------------------------------


def test_get_planets_kernel_ausente_levanta_erro(data_dir):
    service.reset_ephemeris_cache()
    with pytest.raises(service.EphemerisDataUnavailable, match="não encontrado"):
        service.get_planets()


def test_get_planets_falha_ao_abrir_kernel(data_dir, monkeypatch):
    (data_dir / service.DE440_KERNEL_FILENAME).write_bytes(b"lixo")
    service.reset_ephemeris_cache()
    with patch.object(
        service, "get_loader", return_value=MagicMock(side_effect=OSError("kernel corrompido"))
    ):
        with pytest.raises(service.EphemerisDataUnavailable, match="Não foi possível abrir"):
            service.get_planets()


def test_validate_de440_kernel_chaves_em_falta():
    kernel = {}  # não suporta __getitem__ → TypeError em todas as chaves
    with pytest.raises(service.EphemerisDataUnavailable, match="incompleto"):
        service.validate_de440_kernel(kernel)


def test_validate_de440_kernel_completo():
    keys = set(service.REQUIRED_DE440_KEYS)
    kernel = {k: object() for k in keys}
    service.validate_de440_kernel(kernel)  # não deve levantar exceção


# -- get_planet_for_target ------------------------------------------------------


def test_get_planet_for_target_normaliza_e_resolve():
    fake_planets = MagicMock()
    with patch.object(service, "planets", fake_planets):
        result = service.get_planet_for_target("  Mars ")
    assert result is fake_planets.__getitem__.return_value


def test_get_planet_for_target_desconhecido_devolve_none():
    assert service.get_planet_for_target("algum-alvo-xyz") is None


def test_get_ts_cacheia_a_escala_temporal():
    fake_loader = MagicMock()
    fake_ts = MagicMock()
    fake_loader.timescale.return_value = fake_ts
    service.reset_ephemeris_cache()
    try:
        with patch.object(service, "get_loader", return_value=fake_loader):
            assert service.get_ts() is fake_ts
            # Segunda chamada reutiliza a instância em cache.
            assert service.get_ts() is fake_ts
            assert fake_loader.timescale.call_count == 1
    finally:
        service.reset_ephemeris_cache()


def test_get_earth_lê_do_cache_de_planetas():
    with patch.object(service, "planets", {"earth": "FAKE_EARTH"}):
        assert service.get_earth() == "FAKE_EARTH"


# -- update_de440_kernel --------------------------------------------------------


def _fake_spice_kernel(tmp_path, valid=True):
    """Constrói um mock de SpiceKernel com/sem as chaves obrigatórias."""
    kernel = MagicMock()
    if valid:
        kernel.__contains__ = lambda self, k: k in service.REQUIRED_DE440_KEYS
        kernel.__getitem__ = lambda self, k: object()
    else:
        kernel.__getitem__ = MagicMock(side_effect=KeyError("falta"))
    return kernel


def test_update_de440_kernel_download_invalido(data_dir):
    loader = MagicMock()
    loader.download.return_value = None  # nada descarregado
    with pytest.raises(service.EphemerisDataUnavailable, match="não produziu um ficheiro válido"):
        service.update_de440_kernel(loader)


def test_update_de440_kernel_spice_invalido(data_dir):
    loader = MagicMock()
    staged = data_dir / "de440.bsp.download"

    def fake_download(_kernel_name, **kwargs):
        staged.write_bytes("não é SPICE".encode())
        return str(staged)

    loader.download.side_effect = fake_download
    with patch("skyfield.jpllib.SpiceKernel", side_effect=ValueError("lixo")):
        with pytest.raises(service.EphemerisDataUnavailable, match="não é um kernel SPICE válido"):
            service.update_de440_kernel(loader)
    # O ficheiro temporário é limpo após o erro.
    assert not staged.exists()


def test_update_de440_kernel_sucesso_instala_atomicamente(data_dir):
    loader = MagicMock()
    staged = data_dir / "de440.bsp.download"
    kernel = _fake_spice_kernel(data_dir)

    def fake_download(_kernel_name, **kwargs):
        staged.write_bytes(b"kernel fake")
        return str(staged)

    loader.download.side_effect = fake_download
    with (
        patch("skyfield.jpllib.SpiceKernel", return_value=kernel),
        patch.object(service, "validate_de440_kernel"),
        patch.object(service, "reset_ephemeris_cache"),
    ):
        service.update_de440_kernel(loader)

    assert (data_dir / service.DE440_KERNEL_FILENAME).is_file()
    assert not staged.exists()
    kernel.close.assert_called_once()


def test_update_de440_kernel_kernel_incompleto_preserva_anterior(data_dir):
    loader = MagicMock()
    staged = data_dir / "de440.bsp.download"
    kernel = _fake_spice_kernel(data_dir, valid=False)

    def fake_download(_kernel_name, **kwargs):
        staged.write_bytes(b"kernel incompleto")
        return str(staged)

    loader.download.side_effect = fake_download
    with patch("skyfield.jpllib.SpiceKernel", return_value=kernel):
        with pytest.raises(service.EphemerisDataUnavailable, match="incompleto"):
            service.update_de440_kernel(loader)
    # O kernel anterior (inexistente neste teste) não é substituído.
    assert not (data_dir / service.DE440_KERNEL_FILENAME).exists()
    assert not staged.exists()


def test_update_de440_kernel_falha_ao_fechar_nao_interrompe(data_dir):
    """Uma falha ao fechar o kernel temporário é registada e não aborta a instalação."""
    loader = MagicMock()
    staged = data_dir / "de440.bsp.download"
    kernel = _fake_spice_kernel(data_dir)
    kernel.close.side_effect = OSError("falha ao fechar")

    def fake_download(_kernel_name, **kwargs):
        staged.write_bytes(b"kernel fake")
        return str(staged)

    loader.download.side_effect = fake_download
    with (
        patch("skyfield.jpllib.SpiceKernel", return_value=kernel),
        patch.object(service, "validate_de440_kernel"),
        patch.object(service, "reset_ephemeris_cache"),
    ):
        service.update_de440_kernel(loader)

    # A instalação conclui-se apesar do close() falhar.
    assert (data_dir / service.DE440_KERNEL_FILENAME).is_file()
    assert not staged.exists()


def test_update_de440_kernel_limpa_staged_residual(data_dir):
    """Se o download devolve outro caminho, o staged residual é limpo no fim."""
    loader = MagicMock()
    staged = data_dir / "de440.bsp.download"
    outro = data_dir / "outro.bsp"

    def fake_download(_kernel_name, **kwargs):
        # O loader escreve no staged E devolve um caminho diferente: o
        # candidato é ``outro`` e o staged sobrevive até ao bloco finally.
        staged.write_bytes(b"kernel fake")
        outro.write_bytes(b"kernel fake")
        return str(outro)

    loader.download.side_effect = fake_download
    with (
        patch("skyfield.jpllib.SpiceKernel", return_value=_fake_spice_kernel(data_dir)),
        patch.object(service, "validate_de440_kernel"),
        patch.object(service, "reset_ephemeris_cache"),
    ):
        service.update_de440_kernel(loader)

    assert (data_dir / service.DE440_KERNEL_FILENAME).is_file()
    assert not outro.exists()  # movido para o destino
    assert not staged.exists()  # limpo pelo bloco finally


# -- update_mpc_data / update_mpcorb_data --------------------------------------


def test_update_mpc_data_sucesso(data_dir):
    resp = MagicMock(status_code=200, content=b"cometas")
    with patch("requests.get", return_value=resp):
        assert service.update_mpc_data() is True
    assert (data_dir / "comets_bright.txt").read_bytes() == b"cometas"


def test_update_mpc_data_http_erro(data_dir):
    with patch("requests.get", return_value=MagicMock(status_code=500)):
        assert service.update_mpc_data() is False


def test_update_mpc_data_excecao(data_dir):
    with patch("requests.get", side_effect=OSError("sem rede")):
        assert service.update_mpc_data() is False


def test_update_mpcorb_data_sucesso(data_dir):
    resp = MagicMock(status_code=200)
    resp.iter_content.return_value = [b"chunk1", b"chunk2"]
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda *a: False
    with patch("requests.get", return_value=resp):
        assert service.update_mpcorb_data() is True
    assert (data_dir / service.MPCORB_FILENAME).read_bytes() == b"chunk1chunk2"


def test_update_mpcorb_data_http_erro(data_dir):
    resp = MagicMock(status_code=404)
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda *a: False
    with patch("requests.get", return_value=resp):
        assert service.update_mpcorb_data() is False


def test_update_mpcorb_data_excecao(data_dir):
    with patch("requests.get", side_effect=OSError("sem rede")):
        assert service.update_mpcorb_data() is False


# -- satélites (cache TLE) ------------------------------------------------------


def _stations_file(data_dir):
    stations = data_dir / "stations.txt"
    stations.write_text(
        "ISS (ZARYA)\n"
        "1 25544U 98067A   26200.50000000  .00016717  00000-0  10270-3 0  9005\n"
        "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537\n"
    )
    return stations


def test_list_satellites_e_get_satellite(data_dir):
    _stations_file(data_dir)
    with patch.object(service.loader, "download", side_effect=AssertionError("em cache")):
        nomes = service.list_satellites()
        assert nomes == ["ISS (ZARYA)"]
        sat = service.get_satellite("  iss (zarya) ")
        assert sat is not None and sat.name == "ISS (ZARYA)"


def test_get_satellite_vazio_e_inexistente(data_dir):
    _stations_file(data_dir)
    assert service.get_satellite("   ") is None
    assert service.get_satellite("nao_existe") is None


def test_get_satellite_falha_processamento_tle(data_dir):
    _stations_file(data_dir)
    with patch.object(service.loader, "tle_file", side_effect=ValueError("TLE inválido")):
        assert service.list_satellites() == []


def test_ensure_stations_download_falha_sem_cache(data_dir, monkeypatch):
    monkeypatch.setattr(service, "get_ephemeris_data_dir", lambda create=False: data_dir / "vazio")
    with patch.object(service.loader, "download", side_effect=OSError("sem rede")):
        assert service._ensure_stations_file() is None
        assert service._load_stations_satellites() == []


# -- get_mpc_body / get_mpc_minor_planet ---------------------------------------


def test_get_mpc_body_sem_ficheiro_e_sem_download(data_dir):
    with patch.object(service, "update_mpc_data", return_value=False):
        assert service.get_mpc_body("1P/Halley") == (None, None)


def test_get_mpc_body_cometa_encontrado(data_dir):
    comets = data_dir / "comets_bright.txt"
    comets.write_text("1P/Halley\n")  # fresco → não descarrega
    fake_comet = MagicMock()
    fake_orbit = MagicMock()
    with (
        patch("app.ephemeris.mpc_parser.find_comet", return_value=fake_comet),
        patch("app.ephemeris.mpc_parser.comet_to_orbit", return_value=fake_orbit),
        patch.object(service, "planets", {"sun": MagicMock()}),
        patch.object(service, "ts", MagicMock()),
    ):
        orbit, kind = service.get_mpc_body("1P/Halley")
    assert kind == "minor_body"
    assert orbit is not None


def test_get_mpc_body_cometa_inexistente(data_dir):
    (data_dir / "comets_bright.txt").write_text("vazio\n")
    with patch("app.ephemeris.mpc_parser.find_comet", return_value=None):
        assert service.get_mpc_body("xyz") == (None, None)


def test_get_mpc_body_excecao_no_parser(data_dir):
    (data_dir / "comets_bright.txt").write_text("lixo\n")
    with patch("app.ephemeris.mpc_parser.find_comet", side_effect=ValueError("formato inválido")):
        assert service.get_mpc_body("xyz") == (None, None)


def test_get_mpc_minor_planet_sem_ficheiro(data_dir):
    with patch.object(service, "update_mpcorb_data", return_value=False):
        assert service.get_mpc_minor_planet("Ceres") == (None, None)


def test_get_mpc_minor_planet_encontrado(data_dir):
    mpcorb = data_dir / service.MPCORB_FILENAME
    mpcorb.write_bytes(b"gz fake")  # fresco → não descarrega
    fake_planet = MagicMock()
    with (
        patch("app.ephemeris.mpc_parser.find_minor_planet", return_value=fake_planet),
        patch("app.ephemeris.mpc_parser.minor_planet_to_orbit", return_value=MagicMock()),
        patch.object(service, "planets", {"sun": MagicMock()}),
        patch.object(service, "ts", MagicMock()),
    ):
        orbit, kind = service.get_mpc_minor_planet("Ceres")
    assert kind == "minor_body"
    assert orbit is not None


def test_get_mpc_minor_planet_inexistente(data_dir):
    (data_dir / service.MPCORB_FILENAME).write_bytes(b"gz fake")
    with patch("app.ephemeris.mpc_parser.find_minor_planet", return_value=None):
        assert service.get_mpc_minor_planet("xyz") == (None, None)


def test_get_mpc_minor_planet_excecao_no_parser(data_dir):
    (data_dir / service.MPCORB_FILENAME).write_bytes(b"gz fake")
    with patch("app.ephemeris.mpc_parser.find_minor_planet", side_effect=ValueError("formato")):
        assert service.get_mpc_minor_planet("xyz") == (None, None)


# -- get_body_object -------------------------------------------------------------


def test_get_body_object_planeta(app):
    with app.app_context():
        with patch.object(service, "planets", {"mars barycenter": "FAKE_MARS"}):
            body, kind = service.get_body_object("  MARS ")
        assert body == "FAKE_MARS"
        assert kind == "planet"


@pytest.mark.parametrize(
    ("alias", "kernel_key"),
    [
        ("Marte", "mars barycenter"),
        ("lua", "moon"),
        ("Sol", "sun"),
        ("Mercúrio", "mercury barycenter"),
        ("mercurio", "mercury barycenter"),
        ("Vénus", "venus barycenter"),
        ("venus", "venus barycenter"),
        ("Júpiter", "jupiter barycenter"),
        ("jupiter", "jupiter barycenter"),
        ("Terra", "earth"),
        ("Saturno", "saturn barycenter"),
        ("Urano", "uranus barycenter"),
        ("Úrano", "uranus barycenter"),
        ("Neptuno", "neptune barycenter"),
    ],
)
def test_get_body_object_alias_pt(app, alias, kernel_key):
    """A grafia em português resolve o mesmo alvo que o nome inglês do kernel.

    O placeholder da página de efemérides prometia "Marte" mas o mapeamento
    estrito só conhecia os nomes ingleses do DE440 (ciclo 31).
    """
    with app.app_context():
        with patch.object(service, "planets", {kernel_key: f"FAKE_{kernel_key}"}):
            body, kind = service.get_body_object(alias)
        assert body == f"FAKE_{kernel_key}"
        assert kind == "planet"


def test_get_body_object_alias_pt_nao_toca_no_mpc(app):
    """Um alias PT nunca deve escorregar para a consulta ao catálogo MPC."""
    with app.app_context():
        with (
            patch.object(service, "planets", {"moon": "FAKE_MOON"}),
            patch.object(
                service, "get_mpc_minor_planet", side_effect=AssertionError("não deve ir ao MPC")
            ),
        ):
            body, kind = service.get_body_object("Lua")
        assert body == "FAKE_MOON"
        assert kind == "planet"


def test_moon_target_names_cobre_chave_e_alias():
    """MOON_TARGET_NAMES cobre a chave canónica do kernel e a grafia PT.

    A rota de efemérides usa-o para decidir quando acrescentar a fase da Lua
    ao resultado (ciclo 34): qualquer grafia que resolva para a Lua tem de
    estar na fonte única.
    """
    assert service.MOON_TARGET_NAMES == frozenset({"moon", "lua"})
    # Invariante: cada nome do conjunto resolve mesmo para a chave "moon".
    for name in service.MOON_TARGET_NAMES:
        assert service.PLANET_KEYS.get(name) == "moon" or service.PLANET_ALIASES.get(name) == "moon"


def test_get_body_object_iss(app):
    with app.app_context():
        with patch.object(service, "get_iss", return_value="FAKE_ISS"):
            body, kind = service.get_body_object("ISS")
        assert body == "FAKE_ISS"
        assert kind == "satellite"


def test_get_body_object_catalogo_db(app):
    with app.app_context():
        obj = CelestialObject(name="Betelgeuse", ra=5.9195, dec=7.407)
        db.session.add(obj)
        db.session.commit()
        body, kind = service.get_body_object("betelgeuse")
        assert kind == "star"
        assert body is not None


def test_get_body_object_catalogo_messier(app):
    """M31 (e os demais Messier) resolvem pelo catálogo partilhado, não por um
    catálogo estático próprio — o antigo STATIC_TARGET_CATALOG foi substituído
    pelo catálogo Messier completo (ciclo 37)."""
    with app.app_context():
        body, kind = service.get_body_object("M31")
        assert kind == "star"
        assert body is not None


def test_get_body_object_messier_completo_sem_tocar_no_mpc(app):
    """Os 110 objetos Messier resolvem como estrelas fixas sem escorregar para o
    catálogo MPC (que aciona o download de ~91 MB do MPCORB.DAT)."""
    from app.catalog import messier_entries

    with app.app_context():
        with (
            patch.object(
                service, "get_mpc_minor_planet", side_effect=AssertionError("não deve ir ao MPC")
            ),
            patch.object(service, "get_mpc_body", side_effect=AssertionError("não deve ir ao MPC")),
        ):
            for entrada in messier_entries():
                body, kind = service.get_body_object(entrada["name"])
                assert kind == "star", entrada["name"]
                assert body is not None, entrada["name"]
                # As coordenadas materializadas coincidem com o catálogo.
                assert round(body.ra.hours, 3) == round(entrada["ra"], 3)
                assert round(body.dec.degrees, 3) == round(entrada["dec"], 3)


@pytest.mark.skipif(not _DE440.exists(), reason="kernel DE440 não disponível")
def test_get_body_object_messier_kernel_real_m13(app):
    """Kernel real: M13 resolvido pelo catálogo Messier é observável e as suas
    coordenadas materializadas coincidem com o catálogo (validação numérica)."""
    from skyfield.api import wgs84

    from app.catalog import resolve_messier
    from app.ephemeris.service import earth, ts

    body, kind = service.get_body_object("M13")
    assert kind == "star"
    assert body is not None
    entrada = resolve_messier("M13")
    assert entrada is not None
    assert round(body.ra.hours, 3) == round(entrada["ra"], 3)
    assert round(body.dec.degrees, 3) == round(entrada["dec"], 3)

    # Posição topocêntrica desde Lisboa num instante concreto: altitude e
    # azimute válidos (a culminação de M13, dec +36°, é alta para o inverno).
    observer = earth + wgs84.latlon(latitude_degrees=38.7, longitude_degrees=-9.1)
    t = ts.utc(2026, 12, 28, 23, 30)
    alt, az, _ = observer.at(t).observe(body).apparent().altaz()
    assert -90.0 <= alt.degrees <= 90.0
    assert 0.0 <= az.degrees < 360.0


def test_get_body_object_asteroide_mpc(app):
    with app.app_context():
        with (
            patch.object(service, "get_mpc_minor_planet", return_value=("FAKE_AST", "minor_body")),
        ):
            body, kind = service.get_body_object("algum-asteroide")
        assert body == "FAKE_AST"
        assert kind == "minor_body"


def test_get_body_object_cometa_mpc(app):
    with app.app_context():
        with (
            patch.object(service, "get_mpc_minor_planet", return_value=(None, None)),
            patch.object(service, "get_mpc_body", return_value=("FAKE_COM", "minor_body")),
        ):
            body, kind = service.get_body_object("1P/Halley")
        assert body == "FAKE_COM"
        assert kind == "minor_body"


def test_get_body_object_inexistente(app):
    with app.app_context():
        with (
            patch.object(service, "get_mpc_minor_planet", return_value=(None, None)),
            patch.object(service, "get_mpc_body", return_value=(None, None)),
        ):
            assert service.get_body_object("nao_existe_em lado_nenhum") == (None, None)


def test_get_body_object_normaliza_espacos_internos(app):
    """ "M 31" e "m31" têm de resolver o mesmo alvo sem tocar no catálogo MPC.

    Regressão (26/12/2026): com o espaço, o alvo escorregava para o download
    lazy do MPCORB.DAT.gz e, em ligações lentas, abortava o worker (500).
    """
    with app.app_context():
        with patch.object(
            service, "get_mpc_minor_planet", side_effect=AssertionError("não deve ir ao MPC")
        ):
            body, kind = service.get_body_object("M 31")
        assert kind == "star"
        assert body is not None


def test_get_body_object_db_com_forma_colapsada(app):
    """O nome da BD sem espaço ("M31") também é apanhado por "M 31"."""
    with app.app_context():
        obj = CelestialObject(name="M31", ra=0.712, dec=41.269)
        db.session.add(obj)
        db.session.commit()
        body, kind = service.get_body_object("M 31")
        assert kind == "star"
        assert body is not None
        assert body.ra.hours == obj.ra


# -- _ensure_mpc_file (download não bloqueante) ----------------------------------


def test_ensure_mpc_file_download_lento_devolve_false_sem_bloquear(data_dir, monkeypatch):
    """Um download lento não segura o pedido além de alguns segundos."""

    def slow_worker():
        time.sleep(2)
        return False

    monkeypatch.setattr(service, "MPC_REFRESH_WAIT_SECONDS", 30)
    with patch.object(service, "update_mpcorb_data", side_effect=slow_worker):
        start = time.monotonic()
        assert (
            service._ensure_mpc_file(data_dir / "x.dat", service.update_mpcorb_data, "t1") is False
        )
        elapsed = time.monotonic() - start
    # O worker termina em ~2 s e assinala done: o pedido não espera a janela de 30 s.
    assert elapsed < 10


def test_ensure_mpc_file_download_rapido_instala_ficheiro(data_dir):
    """Se o thread instala o ficheiro dentro da janela, o pedido usa-o."""
    path = data_dir / "rapido.dat"

    def fast_worker():
        path.write_bytes(b"conteudo")
        return True

    with patch.object(service, "update_mpcorb_data", side_effect=fast_worker):
        assert service._ensure_mpc_file(path, fast_worker, "t2") is True


def test_ensure_mpc_file_excecao_no_worker_nao_contamina(data_dir):
    """Um worker que rebenta não propaga o erro ao pedido à espera."""
    with patch.object(service, "update_mpcorb_data", side_effect=ValueError("rede em baixo")):
        assert (
            service._ensure_mpc_file(data_dir / "z.dat", service.update_mpcorb_data, "t4") is False
        )


def test_ensure_mpc_file_reutiliza_download_em_curso(data_dir, monkeypatch):
    """Com um download já em curso, o pedido espera o evento existente (não cria thread)."""
    done = threading.Event()
    done.set()
    thread = MagicMock()
    monkeypatch.setitem(service._MPC_DOWNLOADS, "t3", (thread, done))
    with patch.object(service.threading, "Thread") as thread_cls:
        assert service._ensure_mpc_file(data_dir / "y.dat", lambda: True, "t3") is False
    thread_cls.assert_not_called()
    thread.start.assert_not_called()
