# SPDX-License-Identifier: GPL-2.0-only
import logging
import os

from skyfield.api import Loader, Star

from app.models import CelestialObject

logger = logging.getLogger(__name__)

# Directório central para armazenamento e cache de efemérides astronómicas
DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "instance", "ephem_data"
)
os.makedirs(DATA_PATH, exist_ok=True)

# Instância única do carregador de dados Skyfield para poupar memória no Raspberry Pi
loader = Loader(DATA_PATH)
ts = loader.timescale()
planets = loader("de440.bsp")
earth = planets["earth"]


def get_iss():
    """Carrega o TLE mais recente da Estação Espacial Internacional (ISS)."""
    stations_file = os.path.join(DATA_PATH, "stations.txt")
    if not os.path.exists(stations_file):
        try:
            loader.download(
                "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle",
                filename="stations.txt",
            )
        except Exception as e:
            logger.warning(f"Não foi possível descarregar TLEs da ISS: {e}")
            return None

    try:
        satellites = loader.tle_file(stations_file)
        for sat in satellites:
            if sat.name == "ISS (ZARYA)":
                return sat
    except Exception as e:
        logger.error(f"Erro ao processar ficheiro de TLE: {e}")
    return None


def update_mpc_data():
    """Descarrega dados de cometas brilhantes do Minor Planet Center (MPC)."""
    try:
        import requests
        from skyfield.data import mpc

        url = mpc.COMET_URL
        resp = requests.get(url, timeout=30)
        if resp.status_code == 200:
            with open(os.path.join(DATA_PATH, "comets_bright.txt"), "wb") as f:
                f.write(resp.content)
            return True
    except Exception as e:
        logger.error(f"Erro ao atualizar dados de cometas do MPC: {e}")
    return False


def get_mpc_body(target_name):
    """Procura e gera uma órbita Skyfield para um cometa do MPC."""
    try:
        from skyfield.constants import GM_SUN_Pitjeva_2005_km3_s2 as GM_SUN
        from skyfield.data import mpc
    except ImportError:
        return None, None

    mpc_file = os.path.join(DATA_PATH, "comets_bright.txt")
    if not os.path.exists(mpc_file):
        update_mpc_data()
        if not os.path.exists(mpc_file):
            return None, None

    try:
        with open(mpc_file, "rb") as f:
            comets = mpc.load_comets_dataframe(f)

        comets = (
            comets.sort_values("reference")
            .groupby("designation", as_index=False)
            .last()
            .set_index("designation", drop=False)
        )

        comets["designation_upper"] = comets["designation"].str.upper()
        matched = comets[comets["designation_upper"].str.contains(target_name.upper(), na=False)]

        if not matched.empty:
            row = matched.iloc[0]
            sun = planets["sun"]
            orbit = sun + mpc.comet_orbit(row, ts, GM_SUN)
            return orbit, "minor_body"
    except Exception as e:
        logger.warning(f"Erro ao analisar cometa {target_name}: {e}")

    return None, None


def get_body_object(target_name):
    """Fábrica que devolve o objeto astronómico Skyfield e a sua categoria."""
    target_clean = target_name.strip().lower()

    # Mapeamento estrito para os baricentros do kernel DE440
    planet_map = {
        "sun": "sun",
        "moon": "moon",
        "mercury": "mercury",
        "venus": "venus",
        "mars": "mars",
        "jupiter": "jupiter barycenter",
        "saturn": "saturn barycenter",
        "uranus": "uranus barycenter",
        "neptune": "neptune barycenter",
    }

    if target_clean in planet_map:
        return planets[planet_map[target_clean]], "planet"
    elif target_clean == "iss":
        return get_iss(), "satellite"

    # Consulta à base de dados de objetos celestes
    db_obj = CelestialObject.query.filter(CelestialObject.name.ilike(target_clean)).first()
    if db_obj:
        return Star(ra_hours=db_obj.ra, dec_degrees=db_obj.dec), "star"

    # Catálogo estático básico de reserva
    static_catalog = {
        "m31": {"ra": 0.712, "dec": 41.269},
        "m42": {"ra": 5.583, "dec": -5.391},
        "m45": {"ra": 3.784, "dec": 24.116},
    }
    if target_clean in static_catalog:
        coords = static_catalog[target_clean]
        return Star(ra_hours=coords["ra"], dec_degrees=coords["dec"]), "star"

    # Tentativa de correspondência com cometa no catálogo do MPC
    body, body_type = get_mpc_body(target_clean)
    if body:
        return body, body_type

    return None, None
