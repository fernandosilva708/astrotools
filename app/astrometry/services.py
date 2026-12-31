# SPDX-License-Identifier: GPL-2.0-only
"""Serviços e componentes de domínio para plate solving astronómico.

Implementa a arquitetura de resolução com ASTAP prioritário (offline),
fallback inteligente para Astrometry.net (online), verificação de conectividade,
gestão segura de chaves de API e auditoria de tentativas na base de dados.
"""

import json
import logging
import math
import os
import shutil
import socket
import subprocess
import time
import warnings
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from astropy.io import fits
from astropy.wcs import WCS
from astropy.wcs.utils import proj_plane_pixel_scales
from flask import current_app

from app import db
from app.models import GalleryImage, PlateSolveAttempt, User

DEFAULT_ASTROMETRY_URL = "https://nova.astrometry.net/api/"
logger = logging.getLogger(__name__)


def get_astrometry_base_url(app: Any = None) -> str:
    """Devolve o URL base normalizado da API do Astrometry.net.

    Aceita o host sem caminho (é adicionado ``/api``) e com/sem barra final.
    Em produção, rejeita URLs que não usem HTTPS.
    """
    cfg = None
    if app is not None:
        cfg = getattr(app, "config", None)
    else:
        try:
            cfg = current_app.config
        except RuntimeError:
            cfg = None

    raw_url = cfg.get("ASTROMETRY_URL") if cfg is not None else None
    raw_url = str(raw_url or DEFAULT_ASTROMETRY_URL).strip()
    parsed = urlsplit(raw_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"ASTROMETRY_URL inválido: '{raw_url}'. Indique um URL http(s) com host.")
    if parsed.query or parsed.fragment:
        raise ValueError("ASTROMETRY_URL não deve incluir query string nem fragmento.")

    environment = str(cfg.get("ENVIRONMENT", "")).lower() if cfg is not None else ""
    if parsed.scheme != "https":
        if environment == "production":
            raise ValueError(
                "ASTROMETRY_URL deve usar HTTPS em produção para proteger a chave da API."
            )
        logger.warning(
            "ASTROMETRY_URL usa HTTP (%s); utilize HTTPS para proteger a chave da API.",
            raw_url,
        )

    path = parsed.path.rstrip("/")
    if not path:
        path = "/api"
    normalized = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    return normalized.rstrip("/")


def utc_now() -> datetime:
    """Devolve a data e hora atuais em UTC de forma compatível com Python 3.12+."""
    return datetime.now(UTC)


# Mapeamento estado semântico de plate solving → chave i18n (5 locales).
# Os templates traduzem a chave mantendo o rótulo PT (``att.status``) como
# fallback visível, o mesmo padrão da fase da Lua. A lista cobre todos os
# estados documentados no modelo ``PlateSolveAttempt`` (ver ``models.py``).
PLATE_SOLVE_STATUS_KEYS: dict[str, str] = {
    "INICIADA": "solve_status_iniciada",
    "SUCESSO": "solve_status_sucesso",
    "FALHOU": "solve_status_falhou",
    "TIMEOUT": "solve_status_timeout",
    "ASTAP_INDISPONIVEL": "solve_status_astap_indisponivel",
    "SEM_INTERNET": "solve_status_sem_internet",
    "API_NAO_CONFIGURADA": "solve_status_api_nao_configurada",
    "FALHA_AUTENTICACAO": "solve_status_falha_autenticacao",
    "FALHA_SUBMISSAO": "solve_status_falha_submissao",
    "FALHA_PROCESSAMENTO_REMOTO": "solve_status_falha_processamento_remoto",
    "SOLUCAO_INVALIDA": "solve_status_solucao_invalida",
    "CANCELADA": "solve_status_cancelada",
}


def plate_solve_status_key(status: str | None) -> str:
    """Chave i18n do estado de plate solving (chave genérica quando desconhecido).

    Usada pelos templates (via filtro Jinja ``solve_status_key``) para traduzir
    o estado semântico registado em ``plate_solve_attempts``. Estados fora do
    mapeamento (registos antigos ou futuros) recebem a chave genérica
    ``solve_status_desconhecido``, mantendo o rótulo PT original como fallback.
    """
    return PLATE_SOLVE_STATUS_KEYS.get(status or "", "solve_status_desconhecido")


@dataclass
class PlateSolveResult:
    """Objecto de transferência de dados (DTO) normalizado com o resultado do plate solve."""

    success: bool
    method: str  # 'ASTAP', 'ASTROMETRY_NET' ou 'NONE'
    status: str  # 'SUCESSO', 'FALHOU', 'TIMEOUT', 'ASTAP_INDISPONIVEL', 'SEM_INTERNET', etc.
    message: str
    error_detail: str | None = None
    ra: float | None = None  # Em graus decimais [0, 360]
    dec: float | None = None  # Em graus decimais [-90, +90]
    scale_arcsec_per_pixel: float | None = None  # Arcsec / pixel
    orientation_deg: float | None = None  # Rotação em graus [0, 360]
    fov_width_deg: float | None = None  # Largura do campo em graus
    fov_height_deg: float | None = None  # Altura do campo em graus
    solution_quality: str | None = None
    wcs_file: str | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    remote_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Converte o resultado num dicionário serializável sem dados confidenciais."""
        return {
            "success": self.success,
            "method": self.method,
            "status": self.status,
            "message": self.message,
            "error_detail": self.error_detail,
            "ra": self.ra,
            "dec": self.dec,
            "scale_arcsec_per_pixel": self.scale_arcsec_per_pixel,
            "orientation_deg": self.orientation_deg,
            "fov_width_deg": self.fov_width_deg,
            "fov_height_deg": self.fov_height_deg,
            "solution_quality": self.solution_quality,
            "wcs_file": self.wcs_file,
            "duration_ms": self.duration_ms,
            "exit_code": self.exit_code,
            "remote_id": self.remote_id,
            "metadata": self.metadata,
        }


class ConnectivityService:
    """Verifica a conectividade efetiva à Internet de forma leve, rápida e configurável."""

    DEFAULT_TEST_HOSTS = (
        ("1.1.1.1", 53),
        ("8.8.8.8", 53),
        ("nova.astrometry.net", 443),
    )

    @classmethod
    def _target_hosts(cls) -> tuple[tuple[str, int], ...]:
        """Inclui o host/porta configurados em ASTROMETRY_URL nos destinos de teste."""
        try:
            parsed = urlsplit(get_astrometry_base_url())
            host = parsed.hostname or "nova.astrometry.net"
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            host, port = "nova.astrometry.net", 443
        return (
            ("1.1.1.1", 53),
            ("8.8.8.8", 53),
            (host, port),
        )

    @classmethod
    def check_internet(
        cls, timeout: float = 2.5, hosts: tuple[tuple[str, int], ...] | None = None
    ) -> bool:
        """Verifica a conectividade à Internet tentando estabelecer ligação socket TCP leve.

        Não assume que a simples presença de interface de rede é sinónimo de Internet.
        """
        targets = hosts or cls._target_hosts()
        for host, port in targets:
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(timeout)
                sock.connect((host, port))
                sock.close()
                return True
            except OSError:
                continue
        return False


class AstrometrySettingsService:
    """Gere a persistência cifrada, recuperação e mascaramento seguro da chave Astrometry.net."""

    @classmethod
    def get_api_key(cls, user: User | None = None, app: Any = None) -> str | None:
        """Obtém a chave de API desencriptada do utilizador ou da configuração da aplicação."""
        if user and user.astrometry_api_key:
            return user.astrometry_api_key

        if app is not None:
            return app.config.get("ASTROMETRY_API_KEY") or None

        try:
            return current_app.config.get("ASTROMETRY_API_KEY") or None
        except Exception:
            return None

    @classmethod
    def set_api_key(cls, key_value: str | None, user: User | None = None) -> None:
        """Persiste a chave de API de forma encriptada."""
        if user is not None:
            user.astrometry_api_key = key_value.strip() if key_value else None
            db.session.commit()

    @classmethod
    def mask_key(cls, api_key: str | None) -> str:
        """Devolve a chave de API de forma mascarada para exibição segura na interface."""
        if not api_key:
            return ""
        clean_key = str(api_key).strip()
        if len(clean_key) <= 6:
            return "******"
        return f"{clean_key[:3]}{'*' * (len(clean_key) - 6)}{clean_key[-3:]}"

    @classmethod
    def is_configured(cls, user: User | None = None, app: Any = None) -> bool:
        """Indica se existe uma chave de API configurada válida."""
        key = cls.get_api_key(user=user, app=app)
        return bool(key and str(key).strip())

    @classmethod
    def test_connection(cls, api_key: str, timeout: float = 10.0) -> tuple[bool, str]:
        """Testa a autenticação com a API do Astrometry.net de forma segura e sem registar segredos."""
        if not api_key or not str(api_key).strip():
            return False, "Chave de API não fornecida."

        login_url = f"{get_astrometry_base_url()}/login"
        payload = {"request-json": json.dumps({"apikey": str(api_key).strip()})}
        try:
            resp = requests.post(login_url, data=payload, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status") == "success" and data.get("session"):
                    return True, "Autenticação no Astrometry.net efetuada com sucesso."
                err_msg = data.get("errormessage", "Chave de API inválida.")
                return False, f"Falha de autenticação: {err_msg}"
            return False, f"Serviço Astrometry.net devolveu o código HTTP {resp.status_code}."
        except requests.Timeout:
            return False, "O pedido de autenticação excedeu o tempo limite (timeout)."
        except requests.RequestException as e:
            return False, f"Erro de comunicação de rede: {type(e).__name__}"
        except Exception:
            return False, "Ocorreu um erro inesperado ao testar a autenticação."


class PlateSolveAttemptRepository:
    """Repositório central para persistir e consultar registos na tabela plate_solve_attempts."""

    @classmethod
    def record_start(
        cls,
        image_path: str,
        method: str,
        attempt_order: int = 1,
        filename: str | None = None,
        image_id: int | None = None,
        observation_id: int | None = None,
        user_id: int | None = None,
    ) -> PlateSolveAttempt:
        """Cria e persiste um novo registo de tentativa de resolução no estado INICIADA."""
        attempt = PlateSolveAttempt(
            image_path=str(image_path),
            filename=filename or Path(image_path).name,
            method=method,
            attempt_order=attempt_order,
            status="INICIADA",
            message=f"Tentativa iniciada via {method}.",
            started_at=utc_now(),
            image_id=image_id,
            observation_id=observation_id,
            user_id=user_id,
        )
        db.session.add(attempt)
        db.session.commit()
        return attempt

    @classmethod
    def record_finish(cls, attempt_id: int, result: PlateSolveResult) -> PlateSolveAttempt | None:
        """Atualiza a tentativa de resolução com as métricas e dados finais obtidos."""
        attempt = PlateSolveAttempt.query.get(attempt_id)
        if not attempt:
            return None

        attempt.status = result.status
        attempt.message = result.message
        attempt.error_detail = result.error_detail
        attempt.finished_at = utc_now()
        attempt.duration_ms = result.duration_ms
        attempt.exit_code = result.exit_code
        attempt.remote_id = result.remote_id
        attempt.ra = result.ra
        attempt.dec = result.dec
        attempt.scale_arcsec_per_pixel = result.scale_arcsec_per_pixel
        attempt.orientation_deg = result.orientation_deg
        attempt.fov_width_deg = result.fov_width_deg
        attempt.fov_height_deg = result.fov_height_deg
        attempt.solution_quality = result.solution_quality
        attempt.wcs_file = result.wcs_file
        attempt.result_metadata = result.metadata

        db.session.commit()
        return attempt


class AstapPlateSolver:
    """Adaptador responsável pela execução e extração do solucionador local ASTAP."""

    @classmethod
    def find_executable(cls, configured_path: str | None = None) -> str | None:
        """Localiza o binário do ASTAP no sistema."""
        candidates = [
            configured_path,
            "/usr/bin/astap",
            "/usr/bin/astap_cli",
            "/usr/local/bin/astap",
            "/usr/local/bin/astap_cli",
            shutil.which("astap"),
            shutil.which("astap_cli"),
        ]
        for c in candidates:
            if c and os.path.exists(c) and os.access(c, os.X_OK):
                return c
        return None

    @classmethod
    def _read_wcs_header(cls, wcs_filepath: str) -> fits.Header:
        """Lê um ficheiro WCS/FITS e devolve um cabeçalho Astropy.

        São aceites cabeçalhos FITS de cartões fixos de 80 bytes (com ou sem
        preenchimento até 2880 bytes) e ficheiros de texto com um cartão por
        linha, como alguns utilitários externos produzem.
        """
        raw = Path(wcs_filepath).read_bytes()
        if not raw.strip():
            raise ValueError("O ficheiro WCS está vazio.")

        text = raw.decode("latin-1")
        if "\n" in text or "\r" in text:
            normalized_lines = text.replace("\r\n", "\n").replace("\r", "\n")
            try:
                return fits.Header.fromstring(normalized_lines, sep="\n")
            except Exception:
                logger.debug(
                    "Cabeçalho WCS com quebras de linha não parseável; a tentar padding 80 colunas.",
                    exc_info=True,
                )

        padded = raw
        if len(padded) % 80:
            padded = padded.ljust(((len(padded) + 79) // 80) * 80, b" ")
        return fits.Header.fromstring(padded)

    @classmethod
    def parse_wcs_file(cls, wcs_filepath: str) -> dict[str, Any]:
        """Interpreta um ficheiro .wcs do ASTAP com o parser FITS da Astropy."""
        data: dict[str, Any] = {}
        if not os.path.exists(wcs_filepath):
            return data

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                header = cls._read_wcs_header(wcs_filepath)
        except Exception as exc:
            data["_parse_error"] = str(exc)
            return data

        for card in header.cards:
            key = (card.keyword or "").strip()
            if not key or key in {"COMMENT", "HISTORY", "END"}:
                continue
            try:
                value = card.value
            except Exception:
                # Cartões malformados não interrompem a leitura dos restantes.
                continue
            if value is None:
                continue
            if isinstance(value, bool):
                data[key] = "T" if value else "F"
            elif isinstance(value, int | float):
                # Preserva o tipo original: chaves como NAXIS exigem int e
                # a conversão forçada para float quebra o astropy.wcs.
                data[key] = value
            else:
                data[key] = str(value).strip()
        return data

    @classmethod
    def get_image_dimensions(cls, image_path: str) -> tuple[int | None, int | None]:
        """Obtém as dimensões em píxeis de um ficheiro de imagem (FITS ou comum).

        Os ficheiros ``.wcs`` gerados pelo ASTAP não incluem as dimensões da
        imagem (``NAXIS = 0``), sendo necessário recorrer ao ficheiro original
        para calcular o campo (FOV).
        """
        try:
            if Path(image_path).suffix.lower() in {".fits", ".fit"}:
                with fits.open(image_path, memmap=True) as hdul:
                    hdu = hdul[0]
                    header = getattr(hdu, "header", {})
                    width = header.get("NAXIS1")
                    height = header.get("NAXIS2")
                    if width and height:
                        return int(width), int(height)
                return None, None
            from PIL import Image

            with Image.open(image_path) as img:
                width, height = img.size
                return int(width), int(height)
        except Exception:
            return None, None

    @classmethod
    def extract_solution_from_wcs(
        cls,
        wcs_dict: dict[str, Any],
        image_width: int | None = None,
        image_height: int | None = None,
    ) -> dict[str, Any]:
        """Calcula coordenadas, escala, orientação e FOV com ``astropy.wcs``.

        A orientação devolvida é a posição angular (position angle) do eixo +Y
        da imagem, em graus para leste do Norte Celeste, no intervalo [0, 360).

        As dimensões ``image_width``/``image_height`` são usadas como fallback
        quando o cabeçalho WCS não traz ``NAXIS1``/``NAXIS2``.
        """
        ra = wcs_dict.get("CRVAL1")
        dec = wcs_dict.get("CRVAL2")
        naxis1 = wcs_dict.get("NAXIS1") or 0
        if not naxis1 and image_width:
            naxis1 = int(image_width)
        naxis2 = wcs_dict.get("NAXIS2") or 0
        if not naxis2 and image_height:
            naxis2 = int(image_height)
        header = fits.Header()
        for key, value in wcs_dict.items():
            if not isinstance(key, str) or key.startswith("_") or value is None:
                continue
            try:
                header[key] = value
            except Exception:
                continue

        has_astrometry = any(
            key in wcs_dict
            for key in (
                "CD1_1",
                "CD1_2",
                "CD2_1",
                "CD2_2",
                "CDELT1",
                "CDELT2",
                "PC1_1",
                "PC1_2",
                "PC2_1",
                "PC2_2",
                "CROTA2",
            )
        )
        if ra is not None and "CTYPE1" not in header:
            header["CTYPE1"] = "RA---TAN"
        if dec is not None and "CTYPE2" not in header:
            header["CTYPE2"] = "DEC--TAN"

        wcs = None
        if ra is not None and dec is not None:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    wcs = WCS(header)
            except Exception:
                wcs = None

        if wcs is not None:
            crval = wcs.wcs.crval
            if crval is not None and len(crval) >= 2:
                ra = float(crval[0])
                dec = float(crval[1])
            if not naxis1 and wcs.pixel_shape:
                naxis1 = wcs.pixel_shape[0]
            if not naxis2 and wcs.pixel_shape:
                naxis2 = wcs.pixel_shape[1]

        scale_arcsec = None
        orientation = None
        fov_w = None
        fov_h = None

        if has_astrometry and wcs is not None:
            try:
                scales = proj_plane_pixel_scales(wcs)
                scale_x = abs(float(scales[0]))
                scale_y = abs(float(scales[1]))
                psm = wcs.pixel_scale_matrix
                if scale_x > 0 and scale_y > 0:
                    scale_deg = (scale_x + scale_y) / 2.0
                    scale_arcsec = scale_deg * 3600.0
                    orientation = (
                        math.degrees(math.atan2(float(psm[0, 1]), float(psm[1, 1]))) % 360.0
                    )
                    if naxis1 and scale_x:
                        fov_w = float(naxis1) * scale_x
                    if naxis2 and scale_y:
                        fov_h = float(naxis2) * scale_y
            except Exception as exc:
                logger.debug("Falha ao extrair escala WCS: %s", exc)

        return {
            "ra": float(ra) if ra is not None else None,
            "dec": float(dec) if dec is not None else None,
            "scale_arcsec_per_pixel": round(scale_arcsec, 4) if scale_arcsec is not None else None,
            "orientation_deg": round(orientation, 2) if orientation is not None else None,
            "fov_width_deg": round(fov_w, 4) if fov_w is not None else None,
            "fov_height_deg": round(fov_h, 4) if fov_h is not None else None,
        }

    @classmethod
    def solve(
        cls,
        image_path: str,
        timeout: int = 120,
        astap_cli_path: str | None = None,
        catalog_path: str | None = None,
        ra_hint: float | None = None,
        dec_hint: float | None = None,
        fov_hint: float | None = None,
    ) -> PlateSolveResult:
        """Executa a resolução astrométrica local utilizando o ASTAP."""
        start_time = time.time()

        if not os.path.exists(image_path):
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTAP",
                status="FALHOU",
                message="Ficheiro de imagem não encontrado no sistema de ficheiros.",
                error_detail=f"Caminho inexistente: {image_path}",
                duration_ms=duration_ms,
            )

        executable = cls.find_executable(astap_cli_path)
        if not executable:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTAP",
                status="ASTAP_INDISPONIVEL",
                message="O executável ASTAP não está instalado ou configurado no sistema.",
                error_detail=f"Executável procurado mas não encontrado (caminho: {astap_cli_path})",
                duration_ms=duration_ms,
            )

        cat_dir = catalog_path or "/opt/astap/d80"
        cmd = [executable, "-f", image_path, "-d", cat_dir, "-z", "2"]

        if ra_hint is not None and dec_hint is not None:
            # ASTAP aceita -ra em horas e -spd em graus (SPD = Dec + 90)
            ra_hours = ra_hint / 15.0
            spd_deg = dec_hint + 90.0
            cmd.extend(["-ra", f"{ra_hours:.4f}", "-spd", f"{spd_deg:.4f}"])

        if fov_hint is not None and fov_hint > 0:
            cmd.extend(["-fov", f"{fov_hint:.2f}"])

        wcs_path = str(Path(image_path).with_suffix(".wcs"))
        # Assegurar que nenhum .wcs antigo interfere
        if os.path.exists(wcs_path):
            try:
                os.remove(wcs_path)
            except Exception:
                logger.debug("Não foi possível remover o WCS antigo %s.", wcs_path, exc_info=True)

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            duration_ms = int((time.time() - start_time) * 1000)
            exit_code = proc.returncode

            # ASTAP produz o ficheiro .wcs em caso de sucesso
            if os.path.exists(wcs_path):
                wcs_data = cls.parse_wcs_file(wcs_path)
                img_width, img_height = cls.get_image_dimensions(image_path)
                sol = cls.extract_solution_from_wcs(
                    wcs_data, image_width=img_width, image_height=img_height
                )
                ra = sol.get("ra")
                dec = sol.get("dec")

                # Validar sanidade astronómica da solução
                if (
                    ra is not None
                    and dec is not None
                    and 0.0 <= ra <= 360.0
                    and -90.0 <= dec <= 90.0
                ):
                    return PlateSolveResult(
                        success=True,
                        method="ASTAP",
                        status="SUCESSO",
                        message=f"Imagem resolvida localmente com ASTAP (RA: {ra:.4f}°, Dec: {dec:.4f}°).",
                        ra=ra,
                        dec=dec,
                        scale_arcsec_per_pixel=sol.get("scale_arcsec_per_pixel"),
                        orientation_deg=sol.get("orientation_deg"),
                        fov_width_deg=sol.get("fov_width_deg"),
                        fov_height_deg=sol.get("fov_height_deg"),
                        wcs_file=wcs_path,
                        duration_ms=duration_ms,
                        exit_code=exit_code,
                        metadata={"stdout": proc.stdout[-500:] if proc.stdout else ""},
                    )
                else:
                    return PlateSolveResult(
                        success=False,
                        method="ASTAP",
                        status="SOLUCAO_INVALIDA",
                        message="O ASTAP gerou um ficheiro WCS com coordenadas astronómicas inválidas.",
                        error_detail=f"Coordenadas extraídas fora dos limites: RA={ra}, Dec={dec}",
                        duration_ms=duration_ms,
                        exit_code=exit_code,
                    )

            # Se não gerou WCS ou falhou
            err_msg = (
                proc.stderr
                or proc.stdout
                or "O ASTAP não conseguiu encontrar uma solução astronómica."
            ).strip()
            return PlateSolveResult(
                success=False,
                method="ASTAP",
                status="FALHOU",
                message="O ASTAP não conseguiu resolver a imagem.",
                error_detail=err_msg[-500:],
                duration_ms=duration_ms,
                exit_code=exit_code,
            )

        except subprocess.TimeoutExpired:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTAP",
                status="TIMEOUT",
                message=f"O processo ASTAP excedeu o tempo limite de {timeout} segundos.",
                error_detail=f"Timeout atingido após {timeout}s.",
                duration_ms=duration_ms,
            )
        except Exception as e:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTAP",
                status="FALHOU",
                message=f"Erro ao executar o ASTAP: {type(e).__name__}",
                error_detail=str(e),
                duration_ms=duration_ms,
            )


class AstrometryNetPlateSolver:
    """Adaptador responsável pela comunicação segura e resiliente com a API do Astrometry.net."""

    @classmethod
    def _base_url(cls) -> str:
        """URL base da API, respeitando ASTROMETRY_URL configurado (HTTPS por defeito)."""
        return get_astrometry_base_url()

    @classmethod
    def solve(
        cls,
        image_path: str,
        api_key: str,
        timeout: int = 300,
        poll_interval: int = 10,
        ra_hint: float | None = None,
        dec_hint: float | None = None,
        radius_hint: float | None = None,
    ) -> PlateSolveResult:
        """Executa a resolução remota através da API do Astrometry.net."""
        start_time = time.time()
        base_url = cls._base_url()

        if not api_key or not str(api_key).strip():
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="API_NAO_CONFIGURADA",
                message="Chave de API do Astrometry.net não configurada na base de dados.",
                error_detail="Chave de API ausente ou vazia.",
                duration_ms=duration_ms,
            )

        if not os.path.exists(image_path):
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="FALHA_SUBMISSAO",
                message="Ficheiro de imagem não encontrado.",
                error_detail=f"Caminho inexistente: {image_path}",
                duration_ms=duration_ms,
            )

        # 1. Autenticação na API
        session_id = None
        try:
            login_url = f"{base_url}/login"
            login_payload = {"request-json": json.dumps({"apikey": api_key.strip()})}
            resp = requests.post(login_url, data=login_payload, timeout=20)
            if resp.status_code != 200:
                duration_ms = int((time.time() - start_time) * 1000)
                return PlateSolveResult(
                    success=False,
                    method="ASTROMETRY_NET",
                    status="FALHA_AUTENTICACAO",
                    message="Falha de autenticação na API do Astrometry.net (código HTTP inválido).",
                    error_detail=f"Status HTTP {resp.status_code} no endpoint /login",
                    duration_ms=duration_ms,
                )

            data = resp.json()
            if data.get("status") != "success" or not data.get("session"):
                err_msg = data.get("errormessage", "Sessão recusada pela API.")
                duration_ms = int((time.time() - start_time) * 1000)
                return PlateSolveResult(
                    success=False,
                    method="ASTROMETRY_NET",
                    status="FALHA_AUTENTICACAO",
                    message=f"Falha de autenticação no Astrometry.net: {err_msg}",
                    error_detail="Credenciais inválidas ou rejeitadas pelo servidor.",
                    duration_ms=duration_ms,
                )
            session_id = data["session"]
        except requests.Timeout:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="TIMEOUT",
                message="Timeout durante a autenticação no Astrometry.net.",
                error_detail="Timeout ao contactar endpoint /login",
                duration_ms=duration_ms,
            )
        except requests.RequestException as e:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="FALHA_AUTENTICACAO",
                message="Erro de comunicação com o Astrometry.net.",
                error_detail=f"Erro de rede: {type(e).__name__}",
                duration_ms=duration_ms,
            )

        # 2. Submissão da imagem
        sub_id = None
        try:
            upload_url = f"{base_url}/upload"
            upload_args: dict[str, Any] = {"session": session_id, "allow_commercial_use": "d"}
            if ra_hint is not None and dec_hint is not None:
                upload_args["center_ra"] = ra_hint
                upload_args["center_dec"] = dec_hint
                if radius_hint is not None:
                    upload_args["radius"] = radius_hint

            with open(image_path, "rb") as f:
                files = {"file": f}
                req_data = {"request-json": json.dumps(upload_args)}
                up_resp = requests.post(upload_url, files=files, data=req_data, timeout=60)

            if up_resp.status_code != 200:
                duration_ms = int((time.time() - start_time) * 1000)
                return PlateSolveResult(
                    success=False,
                    method="ASTROMETRY_NET",
                    status="FALHA_SUBMISSAO",
                    message=f"Falha no envio da imagem para o Astrometry.net (HTTP {up_resp.status_code}).",
                    error_detail=f"Resposta HTTP {up_resp.status_code}",
                    duration_ms=duration_ms,
                )

            up_data = up_resp.json()
            if up_data.get("status") != "success" or not up_data.get("subid"):
                err_msg = up_data.get("errormessage", "Erro na submissão.")
                duration_ms = int((time.time() - start_time) * 1000)
                return PlateSolveResult(
                    success=False,
                    method="ASTROMETRY_NET",
                    status="FALHA_SUBMISSAO",
                    message=f"Astrometry.net rejeitou a imagem: {err_msg}",
                    error_detail=err_msg,
                    duration_ms=duration_ms,
                )
            sub_id = up_data["subid"]
        except requests.RequestException as e:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="FALHA_SUBMISSAO",
                message="Falha de rede durante o upload para o Astrometry.net.",
                error_detail=f"Exceção de rede: {type(e).__name__}",
                duration_ms=duration_ms,
            )

        # 3. Polling de Submission para obter Job ID
        job_id = None
        poll_start = time.time()
        while time.time() - poll_start < timeout:
            try:
                sub_status_url = f"{base_url}/submissions/{sub_id}"
                sub_resp = requests.get(sub_status_url, timeout=15)
                if sub_resp.status_code == 200:
                    sub_info = sub_resp.json()
                    jobs = sub_info.get("jobs", [])
                    if jobs and jobs[0] is not None:
                        job_id = jobs[0]
                        break
            except Exception:
                logger.debug(
                    "Falha ao consultar o estado de submissão no Astrometry.net.", exc_info=True
                )
            time.sleep(poll_interval)

        if not job_id:
            duration_ms = int((time.time() - start_time) * 1000)
            return PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="TIMEOUT",
                message="Tempo limite esgotado a aguardar atribuição de tarefa no Astrometry.net.",
                error_detail=f"Submission {sub_id} não gerou Job ID dentro de {timeout}s.",
                remote_id=f"sub_{sub_id}",
                duration_ms=duration_ms,
            )

        # 4. Polling do Job
        while time.time() - poll_start < timeout:
            try:
                job_url = f"{base_url}/jobs/{job_id}"
                job_resp = requests.get(job_url, timeout=15)
                if job_resp.status_code == 200:
                    job_data = job_resp.json()
                    status = job_data.get("status")
                    if status == "success":
                        # Obter dados de calibração
                        calib_url = f"{base_url}/jobs/{job_id}/calibration"
                        calib_resp = requests.get(calib_url, timeout=20)
                        if calib_resp.status_code == 200:
                            calib_data = calib_resp.json()
                            ra = calib_data.get("ra")
                            dec = calib_data.get("dec")
                            pixscale = calib_data.get("pixscale")
                            orientation = calib_data.get("orientation")
                            radius = calib_data.get("radius")

                            duration_ms = int((time.time() - start_time) * 1000)
                            return PlateSolveResult(
                                success=True,
                                method="ASTROMETRY_NET",
                                status="SUCESSO",
                                message=f"Imagem resolvida com sucesso via Astrometry.net (RA: {ra:.4f}°, Dec: {dec:.4f}°).",
                                ra=float(ra) if ra is not None else None,
                                dec=float(dec) if dec is not None else None,
                                scale_arcsec_per_pixel=round(float(pixscale), 4)
                                if pixscale is not None
                                else None,
                                orientation_deg=round(float(orientation), 2)
                                if orientation is not None
                                else None,
                                fov_width_deg=round(float(radius) * 2.0, 4)
                                if radius is not None
                                else None,
                                fov_height_deg=round(float(radius) * 2.0, 4)
                                if radius is not None
                                else None,
                                remote_id=str(job_id),
                                duration_ms=duration_ms,
                                metadata={"job_id": job_id, "submission_id": sub_id},
                            )
                        break
                    elif status == "failure":
                        duration_ms = int((time.time() - start_time) * 1000)
                        return PlateSolveResult(
                            success=False,
                            method="ASTROMETRY_NET",
                            status="FALHA_PROCESSAMENTO_REMOTO",
                            message="O Astrometry.net não conseguiu resolver o campo da imagem.",
                            error_detail=f"Job {job_id} terminou em estado failure.",
                            remote_id=str(job_id),
                            duration_ms=duration_ms,
                        )
            except Exception:
                logger.debug("Falha ao consultar o estado do job no Astrometry.net.", exc_info=True)
            time.sleep(poll_interval)

        duration_ms = int((time.time() - start_time) * 1000)
        return PlateSolveResult(
            success=False,
            method="ASTROMETRY_NET",
            status="TIMEOUT",
            message=f"Tempo limite de {timeout} segundos excedido no processamento do Astrometry.net.",
            error_detail=f"Job {job_id} ainda não concluído após {timeout}s.",
            remote_id=str(job_id),
            duration_ms=duration_ms,
        )


class PlateSolveService:
    """Orquestrador principal de Plate Solving: ASTAP (1º) -> Astrometry.net (2º sob conectividade e chave)."""

    def __init__(self, app: Any = None):
        self.app = app

    def solve_image(
        self,
        image_path: str,
        image_id: int | None = None,
        observation_id: int | None = None,
        user_id: int | None = None,
        ra_hint: float | None = None,
        dec_hint: float | None = None,
        fov_hint: float | None = None,
        force_method: str | None = None,
    ) -> PlateSolveResult:
        """Executa o pipeline completo de resolução astronómica com registo de auditoria e fallback."""
        filename = Path(image_path).name
        app_ctx = self.app or current_app

        astap_path = app_ctx.config.get("ASTAP_CLI_PATH", "/usr/bin/astap")
        catalog_path = app_ctx.config.get("ASTAP_CATALOG_PATH", "/opt/astap/d80")

        # -----------------------------------------------------------------
        # TENTATIVA 1: Solucionador local ASTAP (a menos que seja forçado online)
        # -----------------------------------------------------------------
        if force_method != "ASTROMETRY_NET":
            attempt_1 = PlateSolveAttemptRepository.record_start(
                image_path=image_path,
                method="ASTAP",
                attempt_order=1,
                filename=filename,
                image_id=image_id,
                observation_id=observation_id,
                user_id=user_id,
            )

            res_astap = AstapPlateSolver.solve(
                image_path=image_path,
                astap_cli_path=astap_path,
                catalog_path=catalog_path,
                ra_hint=ra_hint,
                dec_hint=dec_hint,
                fov_hint=fov_hint,
            )

            PlateSolveAttemptRepository.record_finish(attempt_1.id, res_astap)

            # Se ASTAP resolveu com sucesso, conclui imediatamente
            if res_astap.success:
                if image_id:
                    self._update_gallery_image(image_id, res_astap)
                return res_astap

            # Se force_method == 'ASTAP', não tenta fallback
            if force_method == "ASTAP":
                return res_astap

        # -----------------------------------------------------------------
        # FALLBACK: Avaliar condições para tentar Astrometry.net
        # -----------------------------------------------------------------
        # Condição A: Ligação à Internet
        has_internet = ConnectivityService.check_internet()
        if not has_internet:
            # Registar tentativa informando falta de Internet
            attempt_net = PlateSolveAttemptRepository.record_start(
                image_path=image_path,
                method="ASTROMETRY_NET",
                attempt_order=2,
                filename=filename,
                image_id=image_id,
                observation_id=observation_id,
                user_id=user_id,
            )
            res_no_net = PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="SEM_INTERNET",
                message="O ASTAP não conseguiu resolver e não existe ligação à Internet para recorrer ao Astrometry.net.",
                error_detail="Falha na verificação de conectividade à Internet (ConnectivityService).",
                duration_ms=0,
            )
            PlateSolveAttemptRepository.record_finish(attempt_net.id, res_no_net)
            return res_no_net

        # Condição B: Chave de API configurada
        user = User.query.get(user_id) if user_id else None
        api_key = AstrometrySettingsService.get_api_key(user=user, app=app_ctx)
        if not api_key:
            attempt_no_key = PlateSolveAttemptRepository.record_start(
                image_path=image_path,
                method="ASTROMETRY_NET",
                attempt_order=2,
                filename=filename,
                image_id=image_id,
                observation_id=observation_id,
                user_id=user_id,
            )
            res_no_key = PlateSolveResult(
                success=False,
                method="ASTROMETRY_NET",
                status="API_NAO_CONFIGURADA",
                message="O ASTAP falhou e a chave da API do Astrometry.net não está configurada.",
                error_detail="Astrometry.net API Key ausente na base de dados.",
                duration_ms=0,
            )
            PlateSolveAttemptRepository.record_finish(attempt_no_key.id, res_no_key)
            return res_no_key

        # -----------------------------------------------------------------
        # TENTATIVA 2: Solucionador remoto Astrometry.net
        # -----------------------------------------------------------------
        attempt_2 = PlateSolveAttemptRepository.record_start(
            image_path=image_path,
            method="ASTROMETRY_NET",
            attempt_order=2,
            filename=filename,
            image_id=image_id,
            observation_id=observation_id,
            user_id=user_id,
        )

        res_online = AstrometryNetPlateSolver.solve(
            image_path=image_path,
            api_key=api_key,
            ra_hint=ra_hint,
            dec_hint=dec_hint,
        )

        PlateSolveAttemptRepository.record_finish(attempt_2.id, res_online)

        if res_online.success and image_id:
            self._update_gallery_image(image_id, res_online)

        return res_online

    @staticmethod
    def _update_gallery_image(image_id: int, result: PlateSolveResult) -> None:
        """Atualiza o registo da GalleryImage na base de dados após resolução bem-sucedida."""
        image = GalleryImage.query.get(image_id)
        if image:
            image.ra = result.ra
            image.dec = result.dec
            image.plate_solved = True
            image.astrometry_job_id = None
            db.session.commit()
