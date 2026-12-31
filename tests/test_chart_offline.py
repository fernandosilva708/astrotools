# SPDX-License-Identifier: GPL-2.0-only
"""Guardas para o Chart.js servido localmente (sem dependência de CDN)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR_DIR = ROOT / "app" / "static" / "js" / "vendor"
CHART_JS = VENDOR_DIR / "chart.umd.min.js"
CHART_LICENSE = VENDOR_DIR / "LICENSE.chartjs.md"
TEMPLATES = (
    ROOT / "app" / "templates" / "planner" / "index.html",
    ROOT / "app" / "templates" / "gallery" / "stats.html",
    ROOT / "app" / "templates" / "observations" / "stats.html",
)


def test_chart_js_local_existe_com_licenca():
    """O bundle UMD e a licença MIT estão versionados no repositório."""
    assert CHART_JS.is_file()
    assert "Chart.js" in CHART_JS.read_text(encoding="utf-8")[:200]
    assert CHART_LICENSE.is_file()
    assert "MIT License" in CHART_LICENSE.read_text(encoding="utf-8")


def test_templates_nao_usam_cdn_para_chart_js():
    """Os três templates com gráficos carregam o assets local via url_for."""
    for template in TEMPLATES:
        content = template.read_text(encoding="utf-8")
        assert "https://cdn.jsdelivr.net" not in content
        assert "js/vendor/chart.umd.min.js" in content


def test_chart_js_e_servido_pela_app(client):
    """O ficheiro é servido por /static com o tipo MIME de JavaScript."""
    response = client.get("/static/js/vendor/chart.umd.min.js")
    assert response.status_code == 200
    assert "javascript" in response.content_type
