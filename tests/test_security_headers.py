# SPDX-License-Identifier: GPL-2.0-only
"""Testes de validação dos headers de segurança HTTP aplicados em todas as respostas."""


def test_security_headers_present_on_html_page(client):
    """Headers base presentes numa página HTML pública (login)."""
    response = client.get("/auth/login")
    assert response.status_code == 200
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("X-Frame-Options") == "DENY"
    assert response.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_content_security_policy_present(client):
    """A CSP predefinida bloqueia recursos externos não confiáveis e framing."""
    response = client.get("/auth/login")
    csp = response.headers.get("Content-Security-Policy")
    assert csp is not None
    assert "default-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "base-uri 'self'" in csp
    assert "form-action 'self'" in csp
    # Chart.js é servido localmente: nenhuma origem externa de scripts é necessária.
    assert "https://cdn.jsdelivr.net" not in csp
    script_src = next(
        (part for part in csp.split(";") if part.strip().startswith("script-src")), ""
    )
    assert "'self'" in script_src


def test_csp_script_src_has_no_unsafe_inline(client):
    """R2-3/R2-4: script-src e style-src não permitem 'unsafe-inline'.

    O tema escuro (R2-8) não requer relaxamento: theme.js define o atributo
    data-theme via setAttribute (não é conteúdo inline) e a folha usa
    seletores de atributo simples num ficheiro externo.
    """
    response = client.get("/auth/login")
    csp = response.headers.get("Content-Security-Policy")
    script_src = next(
        (part for part in csp.split(";") if part.strip().startswith("script-src")), ""
    )
    assert "'unsafe-inline'" not in script_src
    # R2-4: style-src também já não permite 'unsafe-inline' (atributos style="..."
    # migrados para classes CSS; guarda de regressão em test_no_inline_handlers.py).
    style_src = next((part for part in csp.split(";") if part.strip().startswith("style-src")), "")
    assert "'unsafe-inline'" not in style_src


def test_permissions_policy_present(client):
    """O Permissions-Policy desativa APIs do navegador não utilizadas pela app."""
    response = client.get("/auth/login")
    permissions = response.headers.get("Permissions-Policy")
    assert permissions is not None
    assert "camera=()" in permissions
    assert "microphone=()" in permissions
    assert "geolocation=()" in permissions


def test_headers_on_json_api_responses(client):
    """Os headers de segurança também são aplicados a respostas JSON."""
    response = client.get("/api/recurso-inexistente", headers={"Accept": "application/json"})
    assert response.status_code == 404
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("Content-Security-Policy") is not None


def test_hsts_not_set_over_plain_http(client):
    """HSTS não é enviado sobre HTTP plano (evita quebrar desenvolvimento local)."""
    response = client.get("/auth/login")
    assert "Strict-Transport-Security" not in response.headers


def test_hsts_set_over_https(app):
    """HSTS é enviado quando o pedido chega por HTTPS."""
    https_client = app.test_client()
    response = https_client.get("/auth/login", base_url="https://localhost")
    assert response.headers.get("Strict-Transport-Security") == (
        "max-age=31536000; includeSubDomains"
    )


def test_csp_can_be_customised_per_app(app):
    """A política é lida de app.config, permitindo ajuste por ambiente."""
    app.config["CONTENT_SECURITY_POLICY"] = "default-src 'none'"
    app.config["PERMISSIONS_POLICY"] = ""
    scoped_client = app.test_client()
    response = scoped_client.get("/auth/login")
    assert response.headers.get("Content-Security-Policy") == "default-src 'none'"
    # Política vazia desativa o header correspondente
    assert "Permissions-Policy" not in response.headers
