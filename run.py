# SPDX-License-Identifier: GPL-2.0-only
"""Ponto de entrada para desenvolvimento local e arranque rápido do AstroTools."""

import os

from app import create_app

# Por predefinição no run.py, assume o perfil de desenvolvimento
env_name = os.getenv("APP_ENV", "development")
app = create_app(env_name)

if __name__ == "__main__":
    host = os.getenv("HOST", app.config.get("HOST", "127.0.0.1"))
    port = int(os.getenv("PORT", app.config.get("PORT", 5000)))
    debug_mode = os.getenv("DEBUG", "").lower() in ("1", "true", "yes") or app.config.get(
        "DEBUG", False
    )

    app.run(host=host, port=port, debug=debug_mode)
