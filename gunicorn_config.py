# SPDX-License-Identifier: GPL-2.0-only
"""Configuração do servidor WSGI Gunicorn para o AstroTools.

Otimizado para execução em Raspberry Pi 5 (Debian ARM64) e WSL Debian,
com suporte a variáveis de ambiente e valores por defeito seguros.
"""

import multiprocessing
import os

# Endereço e porta de escuta da aplicação
host = os.getenv("HOST", "0.0.0.0")
port = os.getenv("PORT", "5000")
bind = f"{host}:{port}"

# Número de processos de trabalho (workers):
# O Raspberry Pi 5 dispõe de 4 núcleos Cortex-A76 de alto desempenho e 4GB/8GB RAM.
# Permitir parametrização por WORKERS ou calcular dinamicamente.
default_workers = min(4, max(2, multiprocessing.cpu_count()))
workers = int(os.getenv("WORKERS", default_workers))

# Timeout generoso para operações pesadas (processamento FITS e resolução ASTAP)
timeout = int(os.getenv("GUNICORN_TIMEOUT", "600"))

# Registo de acessos e erros direccionado para stdout/stderr (capturado pelo journalctl)
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()

# Em produção, o recarregamento automático deve permanecer inativo
reload = os.getenv("APP_ENV", "production").lower() == "development"
