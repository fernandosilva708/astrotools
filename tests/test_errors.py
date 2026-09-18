# SPDX-License-Identifier: GPL-2.0-only
"""Testes de validação dos manipuladores semânticos de erro HTTP (404 e 500)."""


def test_404_html_error_page(client):
    """Testa a renderização do template 404 em pedidos de navegação web normal."""
    response = client.get("/pagina-que-seguramente-nao-existe-12345")
    assert response.status_code == 404
    assert "404" in response.get_data(as_text=True)
    assert "Objecto Celeste Não Encontrado" in response.get_data(as_text=True)


def test_404_json_error(client):
    """Testa a resposta JSON do 404 quando o pedido é explicitamente de API."""
    response = client.get("/api/recurso-inexistente", headers={"Accept": "application/json"})
    assert response.status_code == 404
    json_data = response.get_json()
    assert json_data is not None
    assert json_data.get("code") == 404
