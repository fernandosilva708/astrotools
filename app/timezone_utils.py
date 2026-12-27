# SPDX-License-Identifier: GPL-2.0-only
"""Utilitários de fuso horário IANA e conversão entre UTC e hora local."""

from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Europe/Lisbon"


def validate_timezone_name(name: str | None) -> str:
    """Valida e devolve um identificador de fuso horário IANA."""
    value = name.strip() if isinstance(name, str) else ""
    value = value or DEFAULT_TIMEZONE
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, TypeError) as exc:
        raise ValueError(f"Fuso horário IANA inválido: '{value}'.") from exc
    return value


def get_zoneinfo(name: str | None) -> ZoneInfo:
    """Devolve o fuso horário IANA pedido, com recurso seguro para Lisboa."""
    value = name.strip() if isinstance(name, str) else ""
    try:
        return ZoneInfo(value or DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def get_user_timezone(user) -> ZoneInfo:
    """Obtém o fuso horário da localização predefinida do utilizador."""
    location = getattr(user, "default_location", None) if user is not None else None
    return get_zoneinfo(getattr(location, "timezone", None))


def ensure_utc(value: datetime) -> datetime:
    """Associa UTC a um datetime ingénuo ou converte um datetime com fuso para UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def utc_now_naive() -> datetime:
    """Devolve a data/hora atual em UTC sem informação de fuso (armazenamento SQLite)."""
    return datetime.now(UTC).replace(tzinfo=None)


def to_local_time(value: datetime | None, tz: ZoneInfo) -> datetime | None:
    """Converte uma data/hora armazenada em UTC para o fuso indicado."""
    if value is None:
        return None
    return ensure_utc(value).astimezone(tz)


def format_local_datetime(value: datetime | None, tz: ZoneInfo, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Formata uma data/hora UTC no fuso local, devolvendo um traço quando ausente."""
    local_value = to_local_time(value, tz)
    if local_value is None:
        return "—"
    return local_value.strftime(fmt)


def format_hm_local(moment, tz: tzinfo) -> str:
    """Formata um instante como ``HH:MM`` no fuso local (traço quando ausente).

    Aceita ``Time`` de Skyfield (objecto com ``utc_datetime()``) ou datetime
    ingénuo/com fuso. Partilhado pelo planeador (nascer/pôr da Lua) e pelos
    detalhes do diário e da galeria.
    """
    if moment is None:
        return "—"
    try:
        if hasattr(moment, "utc_datetime"):
            moment = moment.utc_datetime()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return moment.astimezone(tz).strftime("%H:%M")
    except (ValueError, OverflowError):
        return "—"


def format_phase_when(moment: datetime | None, tz: ZoneInfo) -> str:
    """Formata o instante de uma fase lunar como ``DD/MM HH:MM`` no fuso local.

    Inclui o ano quando a fase cai num ano diferente do corrente (o calendário
    lunar cobre ~29,5 dias e atravessa facilmente a fronteira de ano novo).
    Partilhado pelo painel "Esta Noite" e pelo planeador de sessão.
    """
    local_value = to_local_time(moment, tz)
    if local_value is None:
        return "—"
    if local_value.year != datetime.now(tz).year:
        return local_value.strftime("%d/%m/%Y %H:%M")
    return local_value.strftime("%d/%m %H:%M")


def local_input_to_utc_naive(value: datetime, tz: ZoneInfo) -> datetime:
    """Interpreta uma data/hora de formulário no fuso local e converte para UTC ingénuo."""
    aware_local = value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)
    return aware_local.astimezone(UTC).replace(tzinfo=None)
