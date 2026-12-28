# SPDX-License-Identifier: GPL-2.0-only
"""Serviço de efemérides astronómicas com carregamento lazy do kernel DE440.

O kernel binário ``de440.bsp`` não é aberto nem descarregado durante a
importação deste módulo. O carregamento e a criação do directório de dados
acontecem apenas quando uma operação precisa efectivamente das efemérides.
"""

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from skyfield.api import Loader, Star

from app.catalog import resolve_messier
from app.models import CelestialObject

logger = logging.getLogger(__name__)

# Directório central para armazenamento e cache de efemérides astronómicas.
# A sua criação é diferida para o momento de utilização efectiva.
DATA_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "instance", "ephem_data"
)

DE440_KERNEL_FILENAME = "de440.bsp"

# Chaves efectivamente suportadas pelo kernel DE440. Os planetas exteriores e
# os planetas rochosos (excepto a Terra) usam o respectivo baricentro porque o
# DE440 não contém segmentos com os nomes curtos "mars", "jupiter", etc.
PLANET_KEYS: dict[str, str] = {
    "sun": "sun",
    "moon": "moon",
    "mercury": "mercury barycenter",
    "venus": "venus barycenter",
    "earth": "earth",
    "mars": "mars barycenter",
    "jupiter": "jupiter barycenter",
    "saturn": "saturn barycenter",
    "uranus": "uranus barycenter",
    "neptune": "neptune barycenter",
}

REQUIRED_DE440_KEYS: tuple[str, ...] = tuple(dict.fromkeys(PLANET_KEYS.values()))

# Grafias em português para as chaves do kernel DE440: o campo alvo da página
# de efemérides aceita a grafia local ("Marte", "Lua") para além do nome
# inglês usado pelo kernel — o placeholder da página já prometia "Marte".
# Inclui as variantes com e sem acento de "Mercúrio", "Júpiter" e "Vénus"
# por tolerância à escrita: o datalist sugere "Vénus" (com acento) e sem esta
# entrada a grafia PT escorregava para o catálogo MPC em vez do planeta.
PLANET_ALIASES: dict[str, str] = {
    "sol": "sun",
    "lua": "moon",
    "mercurio": "mercury",
    "mercúrio": "mercury",
    "terra": "earth",
    "venus": "venus",
    "vénus": "venus",
    "marte": "mars",
    "jupiter": "jupiter",
    "júpiter": "jupiter",
    "saturno": "saturn",
    "urano": "uranus",
    "úrano": "uranus",
    "neptuno": "neptune",
}

# Alvos que resolvem para a Lua (chave canónica do kernel DE440 e grafias PT):
# o cálculo de efemérides acrescenta a fase e a iluminação da Lua quando o
# alvo é a própria Lua, e omite o bloco de posição da Lua (redundante — a
# altitude/azimute/nascer/pôr da Lua já são os resultados principais).
MOON_TARGET_NAMES: frozenset[str] = frozenset(
    name for name, key in (*PLANET_KEYS.items(), *PLANET_ALIASES.items()) if key == "moon"
)

# Sugestões para o datalist do campo alvo da página de efemérides: corpos do
# kernel DE440 (grafia PT) e a ISS. Os objetos de céu profundo Messier são
# sugeridos a partir do catálogo partilhado ``app.catalog`` (fonte única), não
# listados aqui. São dados, não rótulos de interface — sem chaves i18n.
SUGGESTED_TARGET_NAMES: tuple[str, ...] = (
    "Sol",
    "Lua",
    "Mercúrio",
    "Vénus",
    "Terra",
    "Marte",
    "Júpiter",
    "Saturno",
    "Úrano",
    "Neptuno",
    "ISS",
)


class EphemerisDataUnavailable(RuntimeError):
    """Erro controlado quando o kernel de efemérides não está disponível ou é inválido."""


class _LazyResource:
    """Proxy que resolve um recurso Skyfield apenas no primeiro acesso.

    Permite manter os nomes históricos ``loader``, ``ts``, ``planets`` e
    ``earth`` sem provocar I/O durante a importação do módulo. Também mantém
    compatibilidade com testes que substituem estes nomes por mocks.
    """

    def __init__(self, factory: Callable[[], Any]):
        self._factory = factory

    def _resolve(self) -> Any:
        return self._factory()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)

    def __getitem__(self, item: Any) -> Any:
        return self._resolve()[item]

    def __iter__(self):
        return iter(self._resolve())

    def __add__(self, other: Any) -> Any:
        return self._resolve() + other

    def __radd__(self, other: Any) -> Any:
        return other + self._resolve()

    def __sub__(self, other: Any) -> Any:
        return self._resolve() - other

    def __rsub__(self, other: Any) -> Any:
        return other - self._resolve()

    def __repr__(self) -> str:
        return f"<LazyResource {getattr(self._factory, '__name__', 'anónimo')}>"


_cache_lock = threading.RLock()
_loader_instance: Loader | None = None
_loader_path: str | None = None
_timescale_instance: Any = None
_planets_instance: Any = None


def get_ephemeris_data_dir(create: bool = False) -> Path:
    """Devolve o directório de dados de efemérides, criando-o apenas se pedido."""
    data_dir = Path(DATA_PATH)
    if create:
        data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def reset_ephemeris_cache() -> None:
    """Descarta as instâncias em cache para recarregar um kernel actualizado."""
    global _loader_instance, _loader_path, _timescale_instance, _planets_instance

    with _cache_lock:
        if _planets_instance is not None:
            close = getattr(_planets_instance, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.debug("Falha ao fechar o kernel de efemérides antigo.", exc_info=True)
        _planets_instance = None
        _timescale_instance = None
        _loader_instance = None
        _loader_path = None


def get_loader() -> Loader:
    """Devolve a instância única do Loader Skyfield, criando o directório se necessário."""
    global _loader_instance, _loader_path, _planets_instance, _timescale_instance

    with _cache_lock:
        data_dir = get_ephemeris_data_dir(create=True)
        path_str = str(data_dir)
        if _loader_instance is None or _loader_path != path_str:
            _loader_instance = Loader(path_str, verbose=False)
            _loader_path = path_str
            # Um directório diferente implica invalidar recursos dependentes.
            _planets_instance = None
            _timescale_instance = None
        return _loader_instance


def get_ts() -> Any:
    """Devolve a escala de tempo Skyfield de forma lazy e thread-safe."""
    global _timescale_instance

    with _cache_lock:
        if _timescale_instance is None:
            _timescale_instance = get_loader().timescale()
        return _timescale_instance


def get_planets() -> Any:
    """Abre o kernel ``de440.bsp`` local sem efectuar downloads implícitos."""
    global _planets_instance

    with _cache_lock:
        if _planets_instance is None:
            kernel_path = get_ephemeris_data_dir() / DE440_KERNEL_FILENAME
            if not kernel_path.is_file():
                raise EphemerisDataUnavailable(
                    "Kernel de efemérides de440.bsp não encontrado em "
                    f"{kernel_path.parent}. Execute o script "
                    "scripts/download_ephemeris.py para o pré-descarregar."
                )
            try:
                _planets_instance = get_loader()(DE440_KERNEL_FILENAME)
            except Exception as exc:
                raise EphemerisDataUnavailable(
                    f"Não foi possível abrir o kernel de efemérides de440.bsp: {exc}"
                ) from exc
        return _planets_instance


def get_earth() -> Any:
    """Devolve o vector da Terra a partir do kernel DE440 carregado."""
    return planets["earth"]


def validate_de440_kernel(planets_obj: Any = None) -> None:
    """Valida que o kernel expõe todas as chaves planetárias esperadas do DE440."""
    target = planets_obj if planets_obj is not None else get_planets()
    missing: list[str] = []
    for key in REQUIRED_DE440_KEYS:
        try:
            target[key]
        except (KeyError, ValueError, TypeError):
            missing.append(key)
    if missing:
        raise EphemerisDataUnavailable(
            "O kernel de efemérides de440.bsp está incompleto ou inválido. "
            f"Chaves em falta: {', '.join(missing)}."
        )


def update_de440_kernel(loader_obj: Any | None = None) -> None:
    """Descarrega, valida e instala atomicamente um novo kernel ``de440.bsp``.

    O descarregamento é feito para um ficheiro temporário no directório de
    efemérides. O kernel só substitui o existente depois de ser possível abri-lo
    com o Skyfield e de todas as chaves obrigatórias do DE440 estarem presentes.
    Em caso de erro, o kernel anterior é preservado e a excepção é propagada.
    """
    from skyfield.jpllib import SpiceKernel

    active_loader = loader_obj if loader_obj is not None else get_loader()
    data_dir = get_ephemeris_data_dir(create=True)
    target_path = data_dir / DE440_KERNEL_FILENAME
    staged_name = f"{DE440_KERNEL_FILENAME}.download"
    staged_path = data_dir / staged_name
    staged_path.unlink(missing_ok=True)

    try:
        downloaded = active_loader.download(DE440_KERNEL_FILENAME, filename=staged_name)
        candidate = staged_path
        if downloaded:
            downloaded_path = Path(str(downloaded))
            if downloaded_path.is_file():
                candidate = downloaded_path
        if not candidate.is_file() or candidate.stat().st_size == 0:
            raise EphemerisDataUnavailable(
                "O descarregamento do kernel de440.bsp não produziu um ficheiro válido."
            )

        try:
            kernel = SpiceKernel(str(candidate))
        except Exception as exc:
            raise EphemerisDataUnavailable(
                f"O ficheiro descarregado não é um kernel SPICE válido: {exc}"
            ) from exc
        try:
            validate_de440_kernel(kernel)
        finally:
            close = getattr(kernel, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.debug("Falha ao fechar o kernel temporário.", exc_info=True)

        os.replace(candidate, target_path)
    except Exception:
        staged_path.unlink(missing_ok=True)
        raise
    finally:
        if staged_path.exists() and staged_path != target_path:
            staged_path.unlink(missing_ok=True)

    reset_ephemeris_cache()
    validate_de440_kernel()


def get_planet_for_target(target_name: str) -> Any | None:
    """Resolve um alvo planetário usando apenas chaves válidas do kernel DE440."""
    key = PLANET_KEYS.get(target_name.strip().lower())
    if key is None:
        return None
    return planets[key]


def calculate_iss_distance_au(iss: Any, body: Any, t: Any, earth_body: Any | None = None) -> float:
    """Calcula a distância 3D entre um satélite (ex. ISS) e um corpo celeste.

    A posição do satélite é geocêntrica (GCRS). A posição dos planetas no
    kernel DE440 é baricêntrica, pelo que é subtraído o vector da Terra a
    partir do centro do sistema solar antes de calcular a norma da diferença.
    """
    earth_vector = earth_body if earth_body is not None else get_earth()
    iss_position = list(iss.at(t).position.au)
    body_barycentric = list(body.at(t).position.au)
    earth_barycentric = list(earth_vector.at(t).position.au)
    body_geocentric = [
        float(body_component) - float(earth_component)
        for body_component, earth_component in zip(
            body_barycentric, earth_barycentric, strict=False
        )
    ]
    iss_geocentric = [float(component) for component in iss_position]
    return (
        sum(
            (iss_component - body_component) ** 2
            for iss_component, body_component in zip(iss_geocentric, body_geocentric, strict=False)
        )
        ** 0.5
    )


TLE_CACHE_TTL_SECONDS = 12 * 3600
MPC_CACHE_TTL_SECONDS = 24 * 3600

# Grupo "stations" da Celestrak (ISS, estações espaciais chinesas e naves
# tripuladas) e nome da ISS no catálogo, usados por get_satellite/get_iss.
STATIONS_GROUP_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=stations&FORMAT=tle"
ISS_NAME = "ISS (ZARYA)"


def _is_file_fresh(path: Path, ttl_seconds: int) -> bool:
    """Indica se um ficheiro de cache local existe e ainda está dentro do TTL."""
    if not path.is_file():
        return False
    return (time.time() - path.stat().st_mtime) < ttl_seconds


def _ensure_stations_file() -> Path | None:
    """Garante o cache local ``stations.txt`` (descarrega se expirado ou ausente).

    Devolve o caminho do ficheiro ou ``None`` se o download falhar e não existir
    cache anterior (nesse caso as funções de satélite devolvem resultados vazios).
    """
    stations_file = get_ephemeris_data_dir(create=True) / "stations.txt"
    if not _is_file_fresh(stations_file, TLE_CACHE_TTL_SECONDS):
        try:
            loader.download(STATIONS_GROUP_URL, filename="stations.txt")
        except Exception as e:
            logger.warning("Não foi possível descarregar TLEs do grupo stations: %s", e)
            if not stations_file.is_file():
                return None
    return stations_file


def _load_stations_satellites() -> list[Any]:
    """Lê todos os satélites do grupo stations a partir do cache local."""
    stations_file = _ensure_stations_file()
    if stations_file is None:
        return []
    try:
        return list(loader.tle_file(str(stations_file)))
    except Exception as e:
        logger.error("Erro ao processar ficheiro de TLE: %s", e)
        return []


def list_satellites() -> list[str]:
    """Devolve os nomes dos satélites disponíveis no grupo stations (ordenados)."""
    return sorted(satellite.name for satellite in _load_stations_satellites())


def get_satellite(name: str) -> Any | None:
    """Procura um satélite pelo nome (case-insensitive) no grupo stations."""
    target = name.strip().lower()
    if not target:
        return None
    for satellite in _load_stations_satellites():
        if satellite.name.strip().lower() == target:
            return satellite
    return None


def get_iss() -> Any:
    """Carrega o TLE da ISS (Zarya) usando cache local com TTL de 12 horas."""
    return get_satellite(ISS_NAME)


MPCORB_FILENAME = "MPCORB.DAT.gz"

# Janela máxima (s) que um pedido espera pelo download de um catálogo MPC antes
# de desistir e devolver "não suportado". O download continua em background: o
# pedido seguinte apanha o ficheiro já instalado.
MPC_REFRESH_WAIT_SECONDS = 15

# Downloads MPC em curso (uma thread daemon por tipo de catálogo). O dicionário
# é protegido por _MPC_DOWNLOAD_LOCK; o Event avisa quem espera que o thread
# terminou (com ou sem ficheiro), para não esperar a janela toda em vazio.
_MPC_DOWNLOAD_LOCK = threading.Lock()
_MPC_DOWNLOADS: dict[str, tuple[threading.Thread, threading.Event]] = {}


def _run_mpc_download(worker: Callable[[], bool], kind: str, done: threading.Event) -> None:
    """Corre o download num thread daemon e assinala o fim a quem espera."""
    try:
        worker()
    except Exception as e:  # defensivo: o pedido à espera não pode herdar o erro
        logger.warning("Erro no download do catálogo MPC (%s): %s", kind, e)
    finally:
        with _MPC_DOWNLOAD_LOCK:
            _MPC_DOWNLOADS.pop(kind, None)
        done.set()


def _ensure_mpc_file(path: Path, worker: Callable[[], bool], kind: str) -> bool:
    """Garante o ficheiro de catálogo MPC sem bloquear o worker por minutos.

    O ``MPCORB.DAT.gz`` (~91 MB) demora minutos em ligações lentas; um download
    síncrono dentro do pedido excedia o timeout do gunicorn e o worker era
    abortado (``SystemExit`` via ``handle_abort``), devolvendo 500 a todos os
    clientes. Agora o download corre num thread daemon: o pedido espera no
    máximo ``MPC_REFRESH_WAIT_SECONDS`` (ou até o thread terminar) e devolve
    ``False`` se o catálogo ainda não estiver pronto — degradação graciosa para
    "objeto não suportado" em vez de abortar o worker.
    """
    if _is_file_fresh(path, MPC_CACHE_TTL_SECONDS):
        return True
    with _MPC_DOWNLOAD_LOCK:
        entry = _MPC_DOWNLOADS.get(kind)
        if entry is None:
            done = threading.Event()
            thread = threading.Thread(
                target=_run_mpc_download,
                args=(worker, kind, done),
                daemon=True,
                name=f"mpc-{kind}",
            )
            _MPC_DOWNLOADS[kind] = (thread, done)
            start = True
        else:
            thread, done = entry
            start = False
    if start:
        thread.start()
    # Espera limitada: numa rede rápida o download conclui dentro da janela;
    # senão devolve False e o thread termina em background.
    deadline = time.monotonic() + MPC_REFRESH_WAIT_SECONDS
    while time.monotonic() < deadline:
        if _is_file_fresh(path, MPC_CACHE_TTL_SECONDS):
            return True
        if done.wait(0.25):
            break
    return _is_file_fresh(path, MPC_CACHE_TTL_SECONDS)


def update_mpc_data() -> bool:
    """Descarrega os elementos orbitais de cometas do Minor Planet Center (MPC)."""
    try:
        import requests

        from app.ephemeris.mpc_parser import COMET_URL

        resp = requests.get(COMET_URL, timeout=30)
        if resp.status_code == 200:
            data_dir = get_ephemeris_data_dir(create=True)
            with open(data_dir / "comets_bright.txt", "wb") as f:
                f.write(resp.content)
            return True
    except Exception as e:
        logger.error("Erro ao atualizar dados de cometas do MPC: %s", e)
    return False


def update_mpcorb_data() -> bool:
    """Descarrega o catálogo de asteroides MPCORB.DAT.gz (~91 MB) com download atómico."""
    try:
        import requests

        from app.ephemeris.mpc_parser import MPCORB_URL

        data_dir = get_ephemeris_data_dir(create=True)
        target = data_dir / MPCORB_FILENAME
        tmp = target.with_suffix(".tmp")
        with requests.get(MPCORB_URL, timeout=300, stream=True) as resp:
            if resp.status_code != 200:
                return False
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    f.write(chunk)
        tmp.replace(target)
        return True
    except Exception as e:
        logger.error("Erro ao atualizar o catálogo MPCORB: %s", e)
    return False


def get_mpc_body(target_name: str) -> tuple[Any, str] | tuple[None, None]:
    """Procura e gera uma órbita Skyfield para um cometa do MPC com cache TTL de 24 horas.

    Usa o parser nativo ``app.ephemeris.mpc_parser`` (sem pandas).
    """
    from app.ephemeris.mpc_parser import comet_to_orbit, find_comet

    mpc_file = get_ephemeris_data_dir() / "comets_bright.txt"
    if not _ensure_mpc_file(mpc_file, update_mpc_data, "comets"):
        return None, None

    try:
        comet = find_comet(mpc_file, target_name)
        if comet is None:
            return None, None
        sun = planets["sun"]
        orbit = sun + comet_to_orbit(comet, ts)
        return orbit, "minor_body"
    except Exception as e:
        logger.warning("Erro ao analisar cometa %s: %s", target_name, e)

    return None, None


def get_mpc_minor_planet(target_name: str) -> tuple[Any, str] | tuple[None, None]:
    """Procura e gera uma órbita Skyfield para um asteroide do MPC com cache TTL de 24 horas.

    O ficheiro MPCORB.DAT.gz (~91 MB) é descarregado de forma lazy — apenas
    quando asteroides são efectivamente consultados — e analisado em
    streaming pelo parser nativo ``app.ephemeris.mpc_parser`` (sem pandas).
    """
    from app.ephemeris.mpc_parser import find_minor_planet, minor_planet_to_orbit

    mpcorb_file = get_ephemeris_data_dir() / MPCORB_FILENAME
    if not _ensure_mpc_file(mpcorb_file, update_mpcorb_data, "mpcorb"):
        return None, None

    try:
        planet = find_minor_planet(mpcorb_file, target_name)
        if planet is None:
            return None, None
        sun = planets["sun"]
        orbit = sun + minor_planet_to_orbit(planet, ts)
        return orbit, "minor_body"
    except Exception as e:
        logger.warning("Erro ao analisar asteroide %s: %s", target_name, e)

    return None, None


def get_body_object(target_name: str) -> tuple[Any, str] | tuple[None, None]:
    """Fábrica que devolve o objeto astronómico Skyfield e a sua categoria."""
    target_clean = target_name.strip().lower()
    # Forma sem espaços internos: "M 31" e "m42" têm de chegar ao mesmo alvo —
    # sem isto, "m 31" escorregava para o catálogo MPC (download de 91 MB) e
    # falhava com 500 em ligações lentas.
    target_collapsed = target_clean.replace(" ", "")

    # Mapeamento estrito para chaves existentes no kernel DE440
    if target_clean in PLANET_KEYS:
        return planets[PLANET_KEYS[target_clean]], "planet"
    # Grafia em português ("Marte", "Lua") para além do nome inglês do kernel.
    if target_clean in PLANET_ALIASES:
        return planets[PLANET_KEYS[PLANET_ALIASES[target_clean]]], "planet"
    if target_clean == "iss":
        return get_iss(), "satellite"

    # Consulta à base de dados de objetos celestes (nome exato e forma colapsada)
    db_obj = CelestialObject.query.filter(CelestialObject.name.ilike(target_clean)).first()
    if db_obj is None and target_collapsed != target_clean:
        db_obj = CelestialObject.query.filter(CelestialObject.name.ilike(target_collapsed)).first()
    if db_obj:
        return Star(ra_hours=db_obj.ra, dec_degrees=db_obj.dec), "star"

    # Catálogo Messier (110 objetos de céu profundo): resolvido por número
    # ("M13", "M 31", "messier 42") antes do recurso ao catálogo MPC, para que
    # um objeto Messier não escorregue para o download de ~91 MB do MPCORB.DAT.
    # Subsume o antigo catálogo estático de reserva (M31/M42/M45).
    messier = resolve_messier(target_name)
    if messier is not None:
        return Star(ra_hours=messier["ra"], dec_degrees=messier["dec"]), "star"

    # Tentativa de correspondência com asteroide no catálogo MPC (MPCORB)
    body, body_type = get_mpc_minor_planet(target_clean)
    if body is not None and body_type is not None:
        return body, body_type

    # Tentativa de correspondência com cometa no catálogo do MPC
    body, body_type = get_mpc_body(target_clean)
    if body is not None and body_type is not None:
        return body, body_type

    return None, None


# Recursos lazy exportados com os nomes históricos do módulo.
loader = _LazyResource(get_loader)
ts = _LazyResource(get_ts)
planets = _LazyResource(get_planets)
earth = _LazyResource(get_earth)
