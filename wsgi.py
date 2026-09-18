# SPDX-License-Identifier: GPL-2.0-only
"""Ponto de entrada WSGI para execução em produção da aplicação AstroTools."""

import os

from app import create_app

# Obtém o ambiente de execução pretendido (predefinição em produção para WSGI)
env_name = os.getenv("APP_ENV", "production")
app = create_app(env_name)

if __name__ == "__main__":
    host = app.config.get("HOST", "0.0.0.0")
    port = app.config.get("PORT", 5000)
    app.run(host=host, port=port)
