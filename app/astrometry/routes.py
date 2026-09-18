# SPDX-License-Identifier: GPL-2.0-only
import json
import os

import requests
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.models import GalleryImage

astrometry_bp = Blueprint("astrometry", __name__)


def solve_online(filepath, api_key):
    """Submete uma imagem à API pública do Astrometry.net com fecho seguro de ficheiros."""
    # 1. Autenticação na API
    login_url = "http://nova.astrometry.net/api/login"
    payload = {"request-json": json.dumps({"apikey": api_key})}
    resp = requests.post(login_url, data=payload, timeout=20)
    if resp.status_code != 200:
        return None
    session = resp.json().get("session")
    if not session:
        return None

    # 2. Carregamento do ficheiro com gestão de contexto
    upload_url = "http://nova.astrometry.net/api/upload"
    with open(filepath, "rb") as f:
        files = {"file": f}
        data = {"request-json": json.dumps({"session": session})}
        upload_resp = requests.post(upload_url, files=files, data=data, timeout=60)

    if upload_resp.status_code != 200:
        return None

    return upload_resp.json().get("subid")


@astrometry_bp.route("/")
@login_required
def index():
    """Apresenta a lista de imagens resolvidas e pendentes do utilizador autenticado."""
    unsolved = GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=False).all()
    solved = GalleryImage.query.filter_by(user_id=current_user.id, plate_solved=True).all()
    return render_template("astrometry/index.html", unsolved=unsolved, solved=solved)


@astrometry_bp.route("/submit/<int:image_id>", methods=["POST"])
@login_required
def submit(image_id):
    """Submete uma astrofotografia para resolução astrométrica (offline via ASTAP ou online)."""
    image = GalleryImage.query.get_or_404(image_id)
    if image.user_id != current_user.id:
        abort(403)

    mode = request.args.get("mode", "offline")

    # Verifica se a imagem já se encontra em processo de resolução
    if image.astrometry_job_id:
        flash("Esta imagem já se encontra em processo de resolução.", "warning")
        return redirect(url_for("astrometry.index"))

    # Verifica se o utilizador já tem alguma tarefa em execução
    user_running = GalleryImage.query.filter(
        GalleryImage.user_id == current_user.id, GalleryImage.astrometry_job_id.isnot(None)
    ).first()
    if user_running:
        flash("Já tem uma resolução astrométrica em curso. Aguarde a sua conclusão.", "warning")
        return redirect(url_for("astrometry.index"))

    if mode == "online":
        api_key = current_user.astrometry_api_key or current_app.config.get(
            "ASTROMETRY_API_KEY", ""
        )
        if not api_key:
            flash(
                "A chave da API da Astrometry.net não está configurada (verifique as Configurações).",
                "danger",
            )
            return redirect(url_for("astrometry.index"))
    else:
        # Modo Offline (ASTAP)
        if not os.path.exists(image.filepath):
            flash("Ficheiro de imagem não encontrado no sistema de ficheiros.", "danger")
            return redirect(url_for("astrometry.index"))

    from app.astrometry.solver import start_solving_thread

    success = start_solving_thread(current_app, image.id, mode=mode)
    if success:
        if mode == "online":
            flash("Resolução astrométrica online iniciada em segundo plano.", "info")
        else:
            flash("Resolução astrométrica local (ASTAP) iniciada em segundo plano.", "info")
    else:
        flash("Não foi possível iniciar o processo de resolução astrométrica.", "danger")

    return redirect(url_for("astrometry.index"))
