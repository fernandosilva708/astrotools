# SPDX-License-Identifier: GPL-2.0-only
"""Testes do controlador Alpaca/REST do Seestar S50 (``app/seestar.py``)."""

from unittest.mock import MagicMock, patch

import pytest

from app.seestar import SeestarController


@pytest.fixture
def seestar():
    return SeestarController(ip_address="192.168.1.100")


@patch("requests.get")
def test_get_connected(mock_get, seestar):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"Value": True, "ErrorNumber": 0}
    mock_get.return_value = mock_response

    assert seestar.get_connected() is True
    mock_get.assert_called_once()
    assert "telescope/0/connected" in mock_get.call_args[0][0]


@patch("requests.get")
def test_get_status_connected(mock_get, seestar):
    # Mock para 5 chamadas _get:
    # 1. connected
    # 2. slewing
    # 3. tracking
    # 4. rightascension
    # 5. declination
    responses = [
        {"Value": True, "ErrorNumber": 0},
        {"Value": False, "ErrorNumber": 0},
        {"Value": True, "ErrorNumber": 0},
        {"Value": 1.5, "ErrorNumber": 0},
        {"Value": 45.0, "ErrorNumber": 0},
    ]

    mock_get.side_effect = [MagicMock(status_code=200, json=lambda r=r: r) for r in responses]

    status = seestar.get_status()
    assert status is not None
    assert status["connected"] is True
    assert status["slewing"] is False
    assert status["tracking"] is True
    assert status["ra"] == 1.5
    assert status["dec"] == 45.0
    assert mock_get.call_count == 5


@patch("app.seestar.SeestarController.get_connected", return_value=False)
def test_get_status_disconnected(mock_connected, seestar):
    status = seestar.get_status()
    assert status is None


@patch("requests.put")
def test_slew_to_coordinates(mock_put, seestar):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"ErrorNumber": 0}
    mock_put.return_value = mock_response

    success = seestar.slew_to_coordinates(2.0, 50.0)
    assert success is True
    # Uma chamada para tracking, uma chamada para slewtocoordinatesasync
    assert mock_put.call_count == 2


@patch("requests.put")
def test_capture_image(mock_put, seestar):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"ErrorNumber": 0}
    mock_put.return_value = mock_response

    success = seestar.capture_image(5.0)
    assert success is True
    assert mock_put.call_count == 1
    assert "camera/0/startexposure" in mock_put.call_args[0][0]


@patch("requests.put")
def test_abort_and_park(mock_put, seestar):
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"ErrorNumber": 0}
    mock_put.return_value = mock_response

    assert seestar.abort() is True
    assert seestar.park() is True
    assert mock_put.call_count == 2


# ---------------------------------------------------------------------------
# Validação do construtor
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "host", ["", "   ", None, "192.168.1.1/evil", "a b", "host@x", "1.2.3.4?x"]
)
def test_construtor_rejeita_host_invalido(host):
    """Hosts vazios, com caracteres perigosos ou None são rejeitados."""
    with pytest.raises(ValueError, match="Endereço IP do Seestar inválido"):
        SeestarController(ip_address=host)


def test_construtor_rejeita_ip_nao_numerico():
    """Strings que não são endereços IPv4/IPv6 são rejeitadas."""
    with pytest.raises(ValueError, match="IPv4 ou IPv6"):
        SeestarController(ip_address="banana.local")


def test_construtor_aceita_ipv6_e_porte_personalizado():
    """IPv6 é válido e o porto fica registado na base_url."""
    ctrl = SeestarController(ip_address="::1", port=6000)
    assert ctrl.ip_address == "::1"
    assert ctrl.port == 6000
    assert ctrl.base_url == "http://::1:6000/api/v1"
    assert ctrl.client_id == 1
    assert ctrl.client_transaction_id == 1


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_construtor_rejeita_porta_invalida(port):
    """Portos fora do intervalo 1-65535 são rejeitados."""
    with pytest.raises(ValueError, match="Porto Alpaca do Seestar inválido"):
        SeestarController(ip_address="192.168.1.100", port=port)


def test_construtor_remove_espacos_ao_redor():
    """Espacos à volta do host são removidos antes da validação."""
    ctrl = SeestarController(ip_address="  192.168.1.5  ")
    assert ctrl.ip_address == "192.168.1.5"


# ---------------------------------------------------------------------------
# Ramos de erro de _get
# ---------------------------------------------------------------------------
@patch("requests.get")
def test_get_status_code_nao_200_devolve_none(mock_get, seestar):
    """Respostas sem status 200 resultam em None em vez de exceção."""
    mock_get.return_value = MagicMock(status_code=500)
    assert seestar._get("telescope", "connected") is None


@patch("requests.get")
def test_get_error_number_dispositivo_gera_excecao(mock_get, seestar):
    """ErrorNumber != 0 do dispositivo levanta Exception com a mensagem."""
    mock_get.return_value = MagicMock(
        status_code=200, json=lambda: {"ErrorNumber": 4, "ErrorMessage": "sem alimentação"}
    )
    with pytest.raises(Exception, match="Erro ao comunicar com Seestar.*sem alimentação"):
        seestar._get("telescope", "connected")


@patch("requests.get", side_effect=ConnectionError("rede caída"))
def test_get_falha_de_rede_envolvida(mock_get, seestar):
    """Falhas de rede são envelopadas numa Exception legível."""
    with pytest.raises(Exception, match="Erro ao comunicar com Seestar.*rede caída"):
        seestar._get("telescope", "connected")


@patch("requests.get")
def test_get_adiciona_params_e_incrementa_transacao(mock_get, seestar):
    """ClientID e ClientTransactionID são enviados e incrementados."""
    mock_get.return_value = MagicMock(status_code=200, json=lambda: {"Value": True})
    seestar._get("telescope", "connected")
    seestar._get("telescope", "connected")

    first_params = mock_get.call_args_list[0].kwargs["params"]
    second_params = mock_get.call_args_list[1].kwargs["params"]
    assert first_params["ClientID"] == 1
    assert first_params["ClientTransactionID"] == 1
    assert second_params["ClientTransactionID"] == 2
    assert seestar.client_transaction_id == 3


# ---------------------------------------------------------------------------
# Ramos de erro de _put
# ---------------------------------------------------------------------------
@patch("requests.put")
def test_put_status_code_nao_200_devolve_none(mock_put, seestar):
    """Respostas sem status 200 resultam em None em vez de exceção."""
    mock_put.return_value = MagicMock(status_code=503)
    assert seestar._put("camera", "startexposure") is None


@patch("requests.put")
def test_put_error_number_dispositivo_gera_excecao(mock_put, seestar):
    """ErrorNumber != 0 do dispositivo levanta Exception com a mensagem."""
    mock_put.return_value = MagicMock(
        status_code=200, json=lambda: {"ErrorNumber": 9, "ErrorMessage": "ocupado"}
    )
    with pytest.raises(Exception, match="Erro ao comunicar com Seestar.*ocupado"):
        seestar._put("camera", "startexposure")


@patch("requests.put", side_effect=TimeoutError("timeout"))
def test_put_falha_de_rede_envolvida(mock_put, seestar):
    """Falhas de rede são envelopadas numa Exception legível."""
    with pytest.raises(Exception, match="Erro ao comunicar com Seestar.*timeout"):
        seestar._put("camera", "startexposure")


# ---------------------------------------------------------------------------
# get_connected / get_status com falhas
# ---------------------------------------------------------------------------
@patch("app.seestar.SeestarController._get", side_effect=Exception("boom"))
def test_get_connected_falha_devolve_false(mock_get, seestar):
    """Qualquer falha de comunicação resulta em get_connected() == False."""
    assert seestar.get_connected() is False


@patch("requests.get")
def test_get_connected_sem_value_devolve_false(mock_get, seestar):
    """Resposta sem o campo Value devolve False."""
    mock_get.return_value = MagicMock(status_code=200, json=lambda: {"ErrorNumber": 0})
    assert seestar.get_connected() is False


@patch("app.seestar.SeestarController._get")
def test_get_status_property_none_devolve_none(mock_get, seestar):
    """Se uma propriedade devolve None (não-200), get_status() é None.

    Nota: as quatro propriedades são lidas antes da verificação, por isso o
    side_effect precisa de cobrir connected + as quatro propriedades.
    """
    mock_get.side_effect = [
        {"Value": True},  # connected
        None,  # slewing (não-200)
        {"Value": False},  # tracking
        {"Value": 1.0},  # rightascension
        {"Value": 2.0},  # declination
    ]
    assert seestar.get_status() is None


@patch("app.seestar.SeestarController._get")
def test_get_status_excecao_devolve_none(mock_get, seestar):
    """Falha na agregação de propriedades devolve None.

    A exceção tem de ocorrer depois de get_connected() ter sucesso; caso
    contrário get_status() sai já na verificação inicial (linha 81).
    """
    mock_get.side_effect = [{"Value": True}, Exception("boom")]
    assert seestar.get_status() is None


# ---------------------------------------------------------------------------
# Comandos de alto nível com falhas de rede
# ---------------------------------------------------------------------------
@patch("app.seestar.SeestarController._put", side_effect=Exception("boom"))
def test_slew_to_coordinates_falha_devolve_false(mock_put, seestar):
    """Falhas no slew são registadas e devolvem False."""
    assert seestar.slew_to_coordinates(1.0, 2.0) is False


@patch("app.seestar.SeestarController._put", side_effect=Exception("boom"))
def test_capture_image_falha_devolve_false(mock_put, seestar):
    """Falhas na captura são registadas e devolvem False."""
    assert seestar.capture_image(2.0) is False


@patch("app.seestar.SeestarController._put", side_effect=Exception("boom"))
def test_abort_falha_devolve_false(mock_put, seestar):
    """Falhas no abort devolvem False."""
    assert seestar.abort() is False


@patch("app.seestar.SeestarController._put", side_effect=Exception("boom"))
def test_park_falha_devolve_false(mock_put, seestar):
    """Falhas no park devolvem False."""
    assert seestar.park() is False


@patch("requests.put")
def test_capture_image_envia_duracao_e_gain(mock_put, seestar):
    """Duration e Light são enviados no corpo do pedido."""
    mock_put.return_value = MagicMock(status_code=200, json=lambda: {"ErrorNumber": 0})
    assert seestar.capture_image(exposure_seconds=3.5) is True
    sent = mock_put.call_args.kwargs["data"]
    assert sent["Duration"] == 3.5
    assert sent["Light"] == "True"
