# SPDX-License-Identifier: GPL-2.0-only
import ipaddress
import logging

import requests

logger = logging.getLogger(__name__)


class SeestarController:
    """Wrapper para comunicação com o Seestar S50 via protocolo Alpaca/REST."""

    def __init__(self, ip_address: str, port: int = 5555):
        host = str(ip_address or "").strip()
        if not host or any(ch in host for ch in ("/", "\\", " ", "@", "?")):
            raise ValueError("Endereço IP ou anfitrião do Seestar inválido.")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # Permite nomes locais simples (ex: seestar.local), rejeitando esquemas/portas embutidas
            if ":" in host:
                raise ValueError("Endereço do Seestar inválido.")
        if not 1 <= int(port) <= 65535:
            raise ValueError("Porto Alpaca do Seestar inválido.")

        self.ip_address = host
        self.port = int(port)
        self.base_url = f"http://{self.ip_address}:{self.port}/api/v1"
        self.client_id = 1
        self.client_transaction_id = 1

    def _get(self, device_type, endpoint, params=None):
        if params is None:
            params = {}
        params["ClientID"] = self.client_id
        params["ClientTransactionID"] = self.client_transaction_id
        self.client_transaction_id += 1

        try:
            resp = requests.get(
                f"{self.base_url}/{device_type}/0/{endpoint}", params=params, timeout=5
            )
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ErrorNumber", 0) != 0:
                    raise Exception(data.get("ErrorMessage", "Erro desconhecido do dispositivo."))
                return data
            return None
        except Exception as e:
            raise Exception(f"Erro ao comunicar com Seestar: {e}")

    def _put(self, device_type, endpoint, data=None):
        if data is None:
            data = {}
        data["ClientID"] = self.client_id
        data["ClientTransactionID"] = self.client_transaction_id
        self.client_transaction_id += 1

        try:
            resp = requests.put(f"{self.base_url}/{device_type}/0/{endpoint}", data=data, timeout=5)
            if resp.status_code == 200:
                result = resp.json()
                if result.get("ErrorNumber", 0) != 0:
                    raise Exception(result.get("ErrorMessage", "Erro desconhecido do dispositivo."))
                return result
            return None
        except Exception as e:
            raise Exception(f"Erro ao comunicar com Seestar: {e}")

    def get_connected(self):
        """Verifica se o telescópio se encontra ligado."""
        try:
            resp = self._get("telescope", "connected")
            return resp.get("Value", False) if resp else False
        except Exception:
            return False

    def get_status(self):
        """Verifica o estado completo do dispositivo (agregando propriedades do telescópio)."""
        if not self.get_connected():
            return None

        try:
            res_slew = self._get("telescope", "slewing")
            res_track = self._get("telescope", "tracking")
            res_ra = self._get("telescope", "rightascension")
            res_dec = self._get("telescope", "declination")

            if not res_slew or not res_track or not res_ra or not res_dec:
                return None

            return {
                "connected": True,
                "slewing": res_slew.get("Value", False),
                "tracking": res_track.get("Value", False),
                "ra": res_ra.get("Value", 0.0),
                "dec": res_dec.get("Value", 0.0),
            }
        except Exception:
            return None

    def slew_to_coordinates(self, ra_hours, dec_degrees):
        """Move o telescópio para as coordenadas celestes (RA em horas, DEC em graus)."""
        try:
            self._put("telescope", "tracking", {"Tracking": "True"})
            data = {"RightAscension": ra_hours, "Declination": dec_degrees}
            return self._put("telescope", "slewtocoordinatesasync", data) is not None
        except Exception as e:
            logger.warning("Erro no slew do Seestar: %s", e)
            return False

    def capture_image(self, exposure_seconds=1.0, gain=100):
        """Dispara uma captura de astrofotografia via câmara."""
        try:
            data = {"Duration": exposure_seconds, "Light": "True"}
            return self._put("camera", "startexposure", data) is not None
        except Exception as e:
            logger.warning("Erro na captura do Seestar: %s", e)
            return False

    def abort(self):
        """Aborta movimentos ativos do telescópio."""
        try:
            return self._put("telescope", "abortslew") is not None
        except Exception:
            return False

    def park(self):
        """Estaciona o telescópio na posição de repouso."""
        try:
            return self._put("telescope", "park") is not None
        except Exception:
            return False
