# SPDX-License-Identifier: GPL-2.0-only
import csv
import io
import logging
from datetime import UTC, datetime

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import db
from app.ephemeris.moon import moon_altaz_at, moon_phase_at, moon_rise_set_at
from app.ephemeris.target import target_altitude_at
from app.models import GalleryImage, Observation
from app.observations.stats import collect_observation_stats
from app.observations.suggestions import user_target_suggestions
from app.timezone_utils import (
    format_hm_local,
    get_user_timezone,
    local_input_to_utc_naive,
    to_local_time,
    utc_now_naive,
)
from app.utils import LocationService, audit_action, flash_i18n, format_exposure
from app.weather.history import fetch_observation_weather

logger = logging.getLogger(__name__)
observations_bp = Blueprint("observations", __name__)


def safe_float(val):
    """Converte com segurança uma string para float ou None."""
    try:
        if val is None or str(val).strip() == "":
            return None
        return float(val)
    except (ValueError, TypeError):
        return None


def _prefill_coord(raw):
    """Normaliza uma coordenada de query para pré-preenchimento do formulário.

    Devolve a coordenada com 4 casas decimais quando é um número válido; caso
    contrário devolve string vazia (evita pré-preencher lixo no campo numérico).
    """
    value = safe_float(raw)
    if value is None:
        return ""
    return f"{value:.4f}"


@observations_bp.route("/")
@login_required
def index():
    """Apresenta o histórico de observações registadas pelo utilizador."""
    # Paginação unificada (mesmo padrão da galeria): evita carregar todo o
    # histórico de uma só vez num Raspberry Pi com muitas observações.
    page = request.args.get("page", 1, type=int)
    query = request.args.get("q", "").strip()
    base_query = Observation.query.filter_by(user_id=current_user.id)
    # Pesquisa por alvo ou notas (mesmo padrão ilike da galeria).
    if query:
        search = f"%{query}%"
        base_query = base_query.filter(
            (Observation.target.ilike(search)) | (Observation.notes.ilike(search))
        )
    pagination = base_query.order_by(Observation.observed_at.desc()).paginate(
        page=page, per_page=25, error_out=False
    )
    # Contagem de imagens por observação numa única consulta agrupada
    # (evita o N+1 do lazy-load ``obs.images`` linha a linha).
    obs_ids = [obs.id for obs in pagination.items]
    image_counts: dict[int, int] = {}
    if obs_ids:
        rows = (
            db.session.query(GalleryImage.observation_id, db.func.count(GalleryImage.id))
            .filter(GalleryImage.observation_id.in_(obs_ids))
            .group_by(GalleryImage.observation_id)
            .all()
        )
        image_counts = {obs_id: count for obs_id, count in rows}
    return render_template(
        "observations/index.html",
        observations=pagination.items,
        pagination=pagination,
        image_counts=image_counts,
        search_query=query,
    )


@observations_bp.route("/details/<int:obs_id>")
@login_required
def details(obs_id):
    """Apresenta uma observação do diário com as imagens associadas.

    Página de consulta (leitura) complementar à edição: mostra os metadados da
    observação e as imagens ligadas, servindo de destino para o link "ver no
    diário" da galeria e para a lista do diário.
    """
    obs = Observation.query.get_or_404(obs_id)
    if obs.user_id != current_user.id:
        abort(403)
    # Imagens associadas numa consulta única, mais recentes primeiro.
    images = (
        GalleryImage.query.filter_by(observation_id=obs.id)
        .order_by(GalleryImage.created_at.desc())
        .all()
    )
    # Fase da Lua no instante da observação (registo clássico do diário
    # astronómico). Degradação graciosa: sem data ou sem escala de tempo
    # disponível, a secção da Lua fica omitida em vez de rebentar a página.
    moon_info = None
    if obs.observed_at is not None:
        try:
            moon_info = moon_phase_at(obs.observed_at)
            # Altitude/azimute da Lua nesse instante (kernel DE440): avalia se
            # a Lua estava acima do horizonte durante a observação. Degradação
            # graciosa: sem kernel, os campos de posição são omitidos (a fase
            # continua visível, pois não depende do kernel).
            loc = LocationService.get_current_location()
            pos = moon_altaz_at(
                obs.observed_at,
                float(loc.latitude),
                float(loc.longitude),
                float(loc.elevation or 0.0),
            )
            if pos is not None:
                moon_info["altitude"] = f"{pos[0]:.1f}°"
                moon_info["azimuth"] = f"{pos[1]:.1f}°"
                moon_info["up"] = pos[0] > 0
            # Nascer/pôr da Lua nas 24 horas seguintes ao instante da
            # observação (kernel DE440), no fuso da localização do
            # utilizador. Degradação graciosa: sem kernel ou sem cruzamento
            # na janela, os campos ficam de fora e a linha é omitida.
            rise, moon_set = moon_rise_set_at(
                obs.observed_at, float(loc.latitude), float(loc.longitude)
            )
            if rise is not None or moon_set is not None:
                local_tz = get_user_timezone(current_user)
                moon_info["rise"] = format_hm_local(rise, local_tz)
                moon_info["set"] = format_hm_local(moon_set, local_tz)
        except Exception:
            logger.warning("Falha ao calcular a fase da Lua da observação.", exc_info=True)
    # Qualidade óptica do instante registado: altitude do alvo e masa de aire
    # a partir das coordenadas guardadas após o plate solving (RA/Dec em
    # graus decimais). Degradação graciosa: sem coordenadas, sem localização
    # ou sem kernel DE440, as linhas são omitidas em vez de rebentar a página.
    target_info = None
    if obs.observed_at is not None and obs.ra is not None and obs.dec is not None:
        try:
            loc = LocationService.get_current_location()
            if loc is not None:
                result = target_altitude_at(
                    obs.observed_at,
                    float(loc.latitude),
                    float(loc.longitude),
                    float(obs.ra),
                    float(obs.dec),
                )
                if result is not None:
                    target_info = {"altitude": f"{result[0]:.1f}°"}
                    # Abaixo do horizonte a masa de aire não tem significado
                    # físico (a fórmula não vale lá) e a linha é omitida.
                    if result[1] is not None:
                        target_info["airmass"] = f"{result[1]:.2f}"
        except Exception:
            logger.warning("Falha ao calcular a altitude do alvo da observação.", exc_info=True)
    # Condições meteorológicas no instante da observação (dados históricos
    # do Open-Meteo Archive, com cache persistente). Degradação graciosa:
    # sem localização, sem internet ou dados ainda não publicados, a secção
    # fica omitida em vez de rebentar a página.
    weather_info = None
    if obs.observed_at is not None:
        try:
            loc = LocationService.get_current_location()
            if loc is not None:
                weather_info = fetch_observation_weather(
                    obs.observed_at, float(loc.latitude), float(loc.longitude)
                )
        except Exception:
            logger.warning(
                "Falha ao obter as condições meteorológicas da observação.", exc_info=True
            )
    return render_template(
        "observations/details.html",
        obs=obs,
        images=images,
        moon_info=moon_info,
        weather_info=weather_info,
        target_info=target_info,
    )


@observations_bp.route("/add", methods=["GET", "POST"])
@login_required
def add():
    """Permite adicionar uma nova entrada ao diário de observações."""
    if request.method == "POST":
        target = request.form.get("target", "").strip()
        notes = request.form.get("notes", "").strip()
        observed_at_str = request.form.get("observed_at", "").strip()
        ra = safe_float(request.form.get("ra"))
        dec = safe_float(request.form.get("dec"))
        image_ids = request.form.getlist("image_ids")

        if not target:
            flash_i18n("observation_target_required", "O nome do alvo é obrigatório.", "warning")
            return redirect(url_for("observations.add"))

        try:
            user_tz = get_user_timezone(current_user)
            if observed_at_str:
                observed_at_local = datetime.strptime(observed_at_str, "%Y-%m-%dT%H:%M")
                observed_at = local_input_to_utc_naive(observed_at_local, user_tz)
            else:
                observed_at = utc_now_naive()

            obs = Observation(
                target=target,
                notes=notes,
                observed_at=observed_at,
                ra=ra,
                dec=dec,
                user_id=current_user.id,
            )
            db.session.add(obs)
            db.session.commit()

            if image_ids:
                images = GalleryImage.query.filter(
                    GalleryImage.id.in_(image_ids), GalleryImage.user_id == current_user.id
                ).all()
                for img in images:
                    img.observation_id = obs.id
                db.session.commit()

            flash_i18n("observation_saved", "Observação registada com sucesso.", "success")
            return redirect(url_for("observations.index"))
        except Exception:
            db.session.rollback()
            logger.exception("Erro ao guardar observação para o utilizador %s", current_user.id)
            flash_i18n(
                "observation_save_failed",
                "Não foi possível guardar a observação. Verifique os dados introduzidos.",
                "danger",
            )

    # Apenas as colunas necessárias à lista de seleção (id/título/ficheiro);
    # evita carregar ``description`` e o resto da linha numa página que pode
    # ter muitas imagens por associar (Raspberry Pi com diário longo).
    available_images = (
        db.session.query(GalleryImage.id, GalleryImage.title, GalleryImage.filename)
        .filter(GalleryImage.user_id == current_user.id, GalleryImage.observation_id.is_(None))
        .all()
    )
    user_tz = get_user_timezone(current_user)
    now_local = to_local_time(datetime.now(UTC), user_tz)
    now_str = now_local.strftime("%Y-%m-%dT%H:%M") if now_local else ""

    # R1-6: pré-preenchimento a partir de uma imagem da galeria (?from_image=<id>).
    from_image_id = request.args.get("from_image", type=int)
    from_image = None
    # Pré-preenchimento via query: ?target=/?ra=/?dec= vêm do botão "Registar"
    # do planeador (coordenadas já em graus decimais); o caso ?from_image=
    # sobrepõe com os dados da imagem quando existem.
    prefill_target = request.args.get("target", "").strip()
    prefill_ra = _prefill_coord(request.args.get("ra"))
    prefill_dec = _prefill_coord(request.args.get("dec"))
    observed_value = now_str
    if from_image_id:
        from_image = GalleryImage.query.get(from_image_id)
        if from_image is None or from_image.user_id != current_user.id:
            abort(404)
        if from_image.observation_id is not None:
            flash_i18n(
                "observation_image_already_linked",
                "Esta imagem já está associada a uma observação no diário.",
                "warning",
            )
            return redirect(url_for("gallery.details", image_id=from_image.id))
        prefill_target = from_image.target_name or from_image.title or prefill_target
        if from_image.ra is not None:
            prefill_ra = f"{from_image.ra:.4f}"
        if from_image.dec is not None:
            prefill_dec = f"{from_image.dec:.4f}"
        if from_image.captured_at is not None:
            captured_local = to_local_time(from_image.captured_at, user_tz)
            if captured_local is not None:
                observed_value = captured_local.strftime("%Y-%m-%dT%H:%M")

    return render_template(
        "observations/add.html",
        now=now_str,
        available_images=available_images,
        target_suggestions=user_target_suggestions(current_user.id),
        prefill_target=prefill_target,
        prefill_ra=prefill_ra,
        prefill_dec=prefill_dec,
        observed_value=observed_value,
        from_image_id=from_image_id if from_image else None,
    )


@observations_bp.route("/edit/<int:obs_id>", methods=["GET", "POST"])
@login_required
def edit(obs_id):
    """Permite corrigir uma entrada existente do diário de observações."""
    obs = Observation.query.get_or_404(obs_id)
    if obs.user_id != current_user.id:
        abort(403)

    if request.method == "POST":
        target = request.form.get("target", "").strip()
        notes = request.form.get("notes", "").strip()
        observed_at_str = request.form.get("observed_at", "").strip()
        ra = safe_float(request.form.get("ra"))
        dec = safe_float(request.form.get("dec"))

        if not target:
            flash_i18n("observation_target_required", "O nome do alvo é obrigatório.", "warning")
            return redirect(url_for("observations.edit", obs_id=obs.id))

        try:
            user_tz = get_user_timezone(current_user)
            if observed_at_str:
                observed_at_local = datetime.strptime(observed_at_str, "%Y-%m-%dT%H:%M")
                observed_at = local_input_to_utc_naive(observed_at_local, user_tz)
            else:
                observed_at = obs.observed_at or utc_now_naive()

            obs.target = target
            obs.notes = notes
            obs.observed_at = observed_at
            obs.ra = ra
            obs.dec = dec
            db.session.commit()
            flash_i18n("observation_updated", "Observação atualizada com sucesso.", "success")
            return redirect(url_for("observations.index"))
        except Exception:
            db.session.rollback()
            logger.exception(
                "Erro ao atualizar observação %s do utilizador %s", obs.id, current_user.id
            )
            flash_i18n(
                "observation_save_failed",
                "Não foi possível guardar a observação. Verifique os dados introduzidos.",
                "danger",
            )

    # Pré-preenchimento com os valores atuais, convertidos para o fuso local.
    user_tz = get_user_timezone(current_user)
    observed_local = to_local_time(obs.observed_at, user_tz) if obs.observed_at else None
    observed_value = observed_local.strftime("%Y-%m-%dT%H:%M") if observed_local else ""
    return render_template(
        "observations/edit.html",
        obs=obs,
        observed_value=observed_value,
        target_suggestions=user_target_suggestions(current_user.id),
        prefill_ra=f"{obs.ra:.4f}" if obs.ra is not None else "",
        prefill_dec=f"{obs.dec:.4f}" if obs.dec is not None else "",
    )


@observations_bp.route("/stats")
@login_required
def stats():
    """Página de estatísticas do diário: totais e gráficos por mês/alvo.

    Os cartões são pintados no servidor (funcionam sem JavaScript); os
    gráficos são desenhados por ``observations_stats.js`` a partir de
    ``/observations/stats.json``.
    """
    stats_data = collect_observation_stats(current_user.id, get_user_timezone(current_user))
    return render_template(
        "observations/stats.html",
        stats=stats_data,
        exposure_label=format_exposure(stats_data["total_exposure_seconds"]),
    )


@observations_bp.route("/stats.json")
@login_required
def stats_json():
    """Dados das estatísticas em JSON, consumidos pelos gráficos da página."""
    stats_data = collect_observation_stats(current_user.id, get_user_timezone(current_user))
    return jsonify(stats_data)


@observations_bp.route("/export.csv")
@login_required
def export_csv():
    """Exporta o diário de observações do utilizador em formato CSV.

    As datas são convertidas para o fuso horário local do utilizador; os
    valores de RA/Dec são incluídos em graus decimais quando existem.
    """
    user_tz = get_user_timezone(current_user)
    base_query = Observation.query.filter_by(user_id=current_user.id)
    # Respeita o filtro de pesquisa activo (mesmo ilike do índice), para que
    # "Exportar CSV" exporte o que o utilizador vê e não o histórico completo.
    query = request.args.get("q", "").strip()
    if query:
        search = f"%{query}%"
        base_query = base_query.filter(
            (Observation.target.ilike(search)) | (Observation.notes.ilike(search))
        )
    observations = base_query.order_by(Observation.observed_at.desc()).all()

    # Contagem de imagens por observação numa única consulta agrupada (evita
    # o N+1 de ``obs.images.count()`` por linha — relevante no Raspberry Pi
    # com diários longos).
    image_counts = dict(
        db.session.query(GalleryImage.observation_id, db.func.count(GalleryImage.id))
        .filter(GalleryImage.observation_id.isnot(None))
        .group_by(GalleryImage.observation_id)
        .all()
    )

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Data", "Alvo", "RA", "Dec", "Notas", "Imagens"])
    for obs in observations:
        local_dt = to_local_time(obs.observed_at, user_tz) if obs.observed_at else None
        writer.writerow(
            [
                local_dt.strftime("%Y-%m-%d %H:%M") if local_dt else "",
                obs.target,
                obs.ra if obs.ra is not None else "",
                obs.dec if obs.dec is not None else "",
                obs.notes or "",
                image_counts.get(obs.id, 0),
            ]
        )

    response = Response(buffer.getvalue(), mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = (
        f"attachment; filename=observacoes_{datetime.now(UTC).strftime('%Y%m%d')}.csv"
    )
    return response


@observations_bp.route("/delete/<int:obs_id>", methods=["POST"])
@login_required
def delete(obs_id):
    """Elimina em segurança um registo do diário de observações via método POST."""
    obs = Observation.query.get_or_404(obs_id)
    if obs.user_id != current_user.id:
        abort(403)

    db.session.delete(obs)
    db.session.commit()
    audit_action(
        "observation_delete",
        actor=current_user.username,
        count=1,
        reason=f"observação {obs.id}",
    )
    flash_i18n("observation_deleted", "Observação eliminada com sucesso.", "success")
    return redirect(url_for("observations.index"))
