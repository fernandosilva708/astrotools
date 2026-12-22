# SPDX-License-Identifier: GPL-2.0-only
"""Decoradores de autorização partilhados entre os blueprints."""

from functools import wraps

from flask import abort
from flask_login import current_user


def admin_required(view):
    """Restringe a rota a utilizadores autenticados com privilégios de admin."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401)
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapper
