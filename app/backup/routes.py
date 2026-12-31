# SPDX-License-Identifier: GPL-2.0-only
import logging
import shutil
import subprocess
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from app import db, get_runtime_config
from app.astrometry.solver import schedule_auto_solve
from app.backup.database import (
    DATABASE_BACKUP_JOB_KEY,
    SnapshotListError,
    _get_keep_count,
    list_remote_snapshots,
    run_database_backup,
)
from app.backup.sync import BACKUP_JOB_KEY, list_sessions, pipeline_status, run_phase_b
from app.decorators import admin_required
from app.gallery.ingest import (
    SEESTAR_EXTENSIONS,
    InsufficientSpaceError,
    _copy_and_fsync,
    _hash_stream,
    _remove_original_safely,
    cleanup_partials,
    extract_image_metadata,
    free_space_gb,
    ingest_seestar_folder,
    unique_destination_path,
)
from app.jobs import BackgroundJobService
from app.models import GalleryImage
from app.seestar import SeestarController
from app.seestar_wifi import (
    SeestarAuthenticationError,
    SeestarConfigError,
    SeestarConnectionError,
    SeestarWifiClient,
)
from app.utils import (
    flash_i18n,
    get_gallery_upload_dir,
    get_min_free_gb,
    resolve_project_path,
    validate_directory_setting,
    validate_path_text,
)

# Mapas de estado/origem das sessões de backup para chaves i18n (o histórico em
# /backup traduz o valor guardado na BD; valores desconhecidos caem no próprio
# token). Constantes Python: as chaves ficam visíveis à guarda de i18n.
SESSION_STATUS_KEYS = {
    "running": "backup_session_running",
    "completed": "backup_session_completed",
    "partial": "backup_session_partial",
    "failed": "backup_session_failed",
    "timeout": "backup_session_timeout",
}
SESSION_SOURCE_KEYS = {
    "ui": "backup_source_ui",
    "timer": "backup_source_timer",
    "cli": "backup_source_cli",
}


def _local_file_exists(filepath: str | None) -> bool:
    """Indica se o ficheiro local de uma imagem ainda existe em disco."""
    if not filepath:
        return False
    candidate = Path(filepath).expanduser()
    if not candidate.is_absolute():
        candidate = resolve_project_path(candidate)
    return candidate.is_file()


logger = logging.getLogger(__name__)

backup_bp = Blueprint("backup", __name__)

SEESTAR_USB_JOB_KEY = "seestar_usb"
SEESTAR_WIFI_JOB_KEY = "seestar_wifi"


def get_backup_status() -> dict[str, Any]:
    """Devolve o estado atual do backup a partir da tabela partilhada ``background_jobs``."""
    return BackgroundJobService.get_status(BACKUP_JOB_KEY, default_result="Nenhuma cópia efetuada.")


def get_seestar_usb_status() -> dict[str, Any]:
    """Devolve o estado atual do Seestar USB a partir da tabela partilhada ``background_jobs``."""
    return BackgroundJobService.get_status(
        SEESTAR_USB_JOB_KEY, default_result="Nenhuma transferência efetuada."
    )


def get_seestar_wifi_status() -> dict[str, Any]:
    """Devolve o estado atual da importação WiFi do Seestar (``background_jobs``)."""
    return BackgroundJobService.get_status(
        SEESTAR_WIFI_JOB_KEY, default_result="Nenhuma transferência efetuada."
    )


def get_database_backup_status() -> dict[str, Any]:
    """Devolve o estado atual da cópia da base de dados (``background_jobs``)."""
    return BackgroundJobService.get_status(
        DATABASE_BACKUP_JOB_KEY, default_result="Nenhuma cópia efetuada."
    )


def run_rclone_task(app_context, triggered_by: str = "ui", user_id: int | None = None):
    """Tarefa em segundo plano: Fase B do pipeline de cópia (lock partilhado)."""
    with app_context:
        run_phase_b(triggered_by=triggered_by, user_id=user_id)


def run_database_backup_task(app_context, triggered_by: str = "ui", user_id: int | None = None):
    """Tarefa em segundo plano: cópia da base de dados (lock próprio)."""
    with app_context:
        run_database_backup(triggered_by=triggered_by, user_id=user_id)


def _stderr_detail(result: Any) -> str:
    """Extrai stderr legível de um resultado de subprocesso, limitado a 100 caracteres."""
    stderr_data = getattr(result, "stderr", b"")
    if isinstance(stderr_data, bytes):
        stderr = stderr_data.decode(errors="replace").strip()
    else:
        stderr = str(stderr_data or "").strip()
    return f": {stderr[:100]}" if stderr else ""


def _resolve_block_device_for_mount(mount_path: str) -> str | None:
    """Procura em ``/proc/mounts`` o dispositivo de bloco montado em ``mount_path``."""
    try:
        target = str(Path(mount_path))
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == target and parts[0].startswith("/dev/"):
                    return parts[0]
    except OSError:
        pass
    return None


def _build_unmount_command(mount_path: str) -> list[str]:
    """Escolhe o comando de desmontagem sem root (udisks2) com fallback para umount."""
    device = _resolve_block_device_for_mount(mount_path)
    if device and shutil.which("udisksctl"):
        return ["udisksctl", "unmount", "-b", device, "--no-user-interaction"]
    return ["sudo", "-n", "umount", str(mount_path)]


def sync_and_unmount_seestar(mount_path: str) -> str | None:
    """Sincroniza e desmonta o Seestar via udisks2/umount, mesmo se o sync falhar.

    Devolve uma descrição de aviso em caso de falha ou ``None`` se tudo correr bem.
    """
    warnings: list[str] = []
    try:
        res_sync = subprocess.run(["sync"], capture_output=True, timeout=120)
        if res_sync.returncode != 0:
            detail = _stderr_detail(res_sync)
            warnings.append(f"sync falhou (código {res_sync.returncode}){detail}")
    except subprocess.TimeoutExpired:
        warnings.append("timeout no sync (120s)")
    except Exception as exc:
        warnings.append(f"sync falhou: {str(exc)[:80]}")

    try:
        res = subprocess.run(
            _build_unmount_command(mount_path),
            capture_output=True,
            timeout=30,
        )
        if res.returncode != 0:
            detail = _stderr_detail(res)
            warnings.append(f"umount falhou (código {res.returncode}){detail}")
    except subprocess.TimeoutExpired:
        warnings.append("timeout no umount (30s)")
    except Exception as exc:
        warnings.append(f"umount falhou: {str(exc)[:80]}")

    return "; ".join(warnings) if warnings else None


def _is_safe_device_path(path: str) -> bool:
    """Valida que um caminho de dispositivo contém apenas caracteres seguros."""
    try:
        resolved = Path(path).resolve()
        # Normaliza separadores: num host Windows os caminhos absolutos são
        # representados com "\" mas o caminho validado é um dispositivo Linux
        # (/dev/...); sem a normalização os backslashes seriam rejeitados.
        resolved_str = str(resolved).replace("\\", "/")
        # Apenas alfanuméricos, /, _, -, ., :, n são permitidos
        if not all(c.isalnum() or c in "/_-.:" for c in resolved_str):
            return False
        return True
    except (OSError, ValueError):
        return False


def detect_seestar_usb():
    """Deteta automaticamente o ponto de montagem do telescópio Seestar S50 por USB.

    Verifica caminhos de automontagem comuns no Linux/Raspberry Pi. Se o dispositivo
    estiver presente mas não montado, tenta efetuar a montagem.
    """
    # 1. Verificar caminhos de automontagem comuns (/media/pi/<Label> ou /media/<user>/<Label>)
    media_dir = Path("/media")
    if media_dir.is_dir():
        for user_dir in media_dir.iterdir():
            if user_dir.is_dir():
                for mount_dir in user_dir.iterdir():
                    if "seestar" in mount_dir.name.lower() and mount_dir.is_dir():
                        # Verifica se contém a estrutura esperada
                        if (mount_dir / "MyPhotos").is_dir() or (mount_dir / "EMMC").is_dir():
                            return str(mount_dir), False
                        return str(mount_dir), False

    # 2. Verificar se o dispositivo está listado em /dev/disk/by-label/
    by_label_dir = Path("/dev/disk/by-label")
    seestar_device = None
    if by_label_dir.is_dir():
        for label_path in by_label_dir.iterdir():
            if "seestar" in label_path.name.lower():
                resolved = str(label_path.resolve())
                if _is_safe_device_path(resolved):
                    seestar_device = resolved
                break

    if seestar_device:
        # Verificar se já se encontra montado algures (lendo /proc/mounts)
        try:
            with open("/proc/mounts") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and (
                        parts[0] == seestar_device or parts[0].startswith("/dev/sd")
                    ):
                        mnt_pt = parts[1]
                        if "seestar" in mnt_pt.lower() or mnt_pt.startswith("/media/"):
                            return mnt_pt, False
        except Exception:
            logger.debug("Não foi possível ler /proc/mounts para detetar o Seestar.", exc_info=True)

        # 3. Preferir montagem sem privilégios de root através do udisks2 (udisksctl + udev/polkit)
        if shutil.which("udisksctl"):
            try:
                udisks_res = subprocess.run(
                    ["udisksctl", "mount", "-b", seestar_device, "--no-user-interaction"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if udisks_res.returncode == 0:
                    # A saída típica inclui "Mounted /dev/... at /media/... ."
                    output = udisks_res.stdout or ""
                    if " at " in output:
                        udisks_mount = output.split(" at ", 1)[1].strip().rstrip(".")
                        if udisks_mount and Path(udisks_mount).is_dir():
                            return udisks_mount, True
                    # Reinspecionar /proc/mounts caso a mensagem não inclua o caminho
                    with open("/proc/mounts") as f:
                        for line in f:
                            parts = line.split()
                            if len(parts) >= 2 and parts[0] == seestar_device:
                                return parts[1], True
            except (OSError, subprocess.TimeoutExpired):
                pass

        # 4. Fallback para montagem directa numa diretoria local da workspace
        mount_point = Path(current_app.root_path).parent / "instance" / "seestar_usb"
        mount_point.mkdir(parents=True, exist_ok=True)
        res = None
        try:
            res = subprocess.run(
                ["mount", seestar_device, str(mount_point)],
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            res = None

        if res is not None and res.returncode == 0:
            return str(mount_point), True

    return None, False


def run_seestar_usb_task(app_context, user_id):
    """Tarefa em segundo plano para importar as fotos do Seestar por USB e eliminá-las de seguida."""
    with app_context:
        # Variáveis de rastreamento explícitas (substituem o anti-pattern locals())
        final_usb_status: str = "failed"
        final_usb_result: str = "Nenhum resultado registado."
        copied_count: int = 0
        mounted_by_us = False
        mount_path = None

        try:
            # Detetar o telescópio
            mount_path, mounted_by_us = detect_seestar_usb()
            if not mount_path:
                # O bloco finally chama finish com estas variáveis; atualizá-las
                # garante que a mensagem específica substitui a genérica.
                final_usb_status = "failed"
                final_usb_result = "Erro: Telescópio Seestar não detetado por USB."
                return

            BackgroundJobService.update_progress(
                SEESTAR_USB_JOB_KEY,
                last_result="Telescópio detetado. A processar ficheiros...",
            )

            # Pasta de destino na Galeria do AstroTools
            dest_dir = get_gallery_upload_dir()
            mount_dir = Path(mount_path)

            # I4: guardião de espaço livre antes de qualquer cópia do telescópio.
            min_free_gb = get_min_free_gb()
            free_gb = free_space_gb(dest_dir)
            if free_gb < min_free_gb:
                final_usb_status = "failed"
                final_usb_result = (
                    f"Erro: espaço livre insuficiente ({free_gb:.1f} GB livres, "
                    f"mínimo {min_free_gb:.1f} GB). Importação abortada."
                )
                BackgroundJobService.finish(
                    SEESTAR_USB_JOB_KEY,
                    status="failed",
                    last_result=final_usb_result,
                    record_last_run=False,
                )
                return

            # I2: limpar parciais órfãos de execuções anteriores.
            cleanup_partials(dest_dir)

            # Procurar todos os ficheiros com extensões válidas no telescópio
            files_to_process = sorted(
                filepath
                for filepath in mount_dir.rglob("*")
                if filepath.is_file() and filepath.suffix.lower() in SEESTAR_EXTENSIONS
            )

            if not files_to_process:
                final_usb_status = "completed"
                final_usb_result = "Sucesso: Nenhum ficheiro para transferir."
                BackgroundJobService.finish(
                    SEESTAR_USB_JOB_KEY,
                    status="completed",
                    last_result=final_usb_result,
                )
                return

            deleted_count = 0
            pending: list[tuple[Path, Path]] = []
            duplicates: list[Path] = []

            def commit_pending() -> None:
                """Confirma o lote na BD e só depois remove os originais do Seestar."""
                nonlocal copied_count, deleted_count
                if not pending:
                    return
                db.session.commit()
                copied_count += len(pending)
                for source_path, _dest_path in pending:
                    _remove_original_safely(source_path, dest_dir)
                    deleted_count += 1
                pending.clear()

            try:
                for src_filepath in files_to_process:
                    filename = src_filepath.name

                    # I4: rever o espaço livre antes de cada cópia.
                    if free_space_gb(dest_dir) < min_free_gb:
                        logger.error(
                            "Espaço livre insuficiente; importação USB interrompida em %s.",
                            src_filepath,
                        )
                        break

                    # I3: deduplicação por conteúdo (sha256) antes de copiar.
                    src_hash, src_size = _hash_stream(src_filepath)
                    duplicate_row = (
                        db.session.query(GalleryImage)
                        .filter_by(user_id=user_id, sha256=src_hash)
                        .first()
                    )
                    if duplicate_row is not None:
                        # I1: o original do telescópio só pode ser eliminado se a
                        # cópia existente estiver verificada no remoto ou no disco.
                        if _local_file_exists(
                            duplicate_row.filepath
                        ) or duplicate_row.upload_status in {
                            "uploaded",
                            "purged",
                        }:
                            duplicates.append(src_filepath)
                        continue

                    # Verificar se a imagem já foi registada na BD para o utilizador
                    exists = (
                        db.session.query(GalleryImage.id)
                        .filter_by(filename=filename, user_id=user_id)
                        .first()
                        is not None
                    )

                    if exists:
                        # A eliminação do original fica para depois de confirmar o lote
                        duplicates.append(src_filepath)
                        continue

                    # Gerar nome único na pasta de destino
                    dest_filepath = unique_destination_path(dest_dir, filename)

                    try:
                        # Escrita atómica (.part + fsync + rename) e verificação
                        # de hash origem/destino antes de confirmar (I1).
                        dest_hash, dest_size = _copy_and_fsync(src_filepath, dest_filepath)
                        if dest_hash != src_hash or dest_size != src_size:
                            dest_filepath.unlink(missing_ok=True)
                            logger.error(
                                "Cópia verificada divergente para %s — ficheiro ignorado.",
                                src_filepath,
                            )
                            continue

                        # Extrair metadados técnicos (FITS ou EXIF conforme o tipo)
                        metadata = extract_image_metadata(str(dest_filepath))

                        # A data de captura vem dos metadados quando disponível;
                        # o mtime do ficheiro é apenas o recurso final.
                        captured_at = metadata.get("captured_at")
                        if captured_at is None:
                            captured_at = datetime.fromtimestamp(
                                src_filepath.stat().st_mtime, tz=UTC
                            ).replace(tzinfo=None)

                        img = GalleryImage(
                            filename=dest_filepath.name,
                            title=dest_filepath.stem,
                            filepath=str(dest_filepath),
                            user_id=user_id,
                            target_name=metadata.get("target_name"),
                            exposure_time=metadata.get("exposure_time"),
                            gain=metadata.get("gain"),
                            captured_at=captured_at,
                            plate_solved=False,
                            backup_status=False,
                            sha256=src_hash,
                            file_size=src_size,
                            file_mtime=datetime.fromtimestamp(
                                src_filepath.stat().st_mtime, tz=UTC
                            ).replace(tzinfo=None),
                            upload_status="pending",
                        )
                        db.session.add(img)
                        pending.append((src_filepath, dest_filepath))
                    except Exception as err:
                        try:
                            dest_filepath.unlink(missing_ok=True)
                        except OSError:
                            pass
                        logger.warning("Erro ao processar %s: %s", src_filepath, err)

                    if len(pending) >= 10:
                        commit_pending()

                commit_pending()
                # Só depois de todos os commits bem-sucedidos se removem duplicados
                # verificados (I1).
                for duplicate_path in duplicates:
                    _remove_original_safely(duplicate_path, dest_dir)
                    deleted_count += 1
            except Exception:
                db.session.rollback()
                for _source_path, dest_filepath in pending:
                    try:
                        dest_filepath.unlink(missing_ok=True)
                    except OSError:
                        pass
                pending.clear()
                raise

            final_usb_status = "completed"
            final_usb_result = f"Sucesso: {copied_count} imagens transferidas, {deleted_count} apagadas do Seestar."

        except Exception:
            logger.exception("Falha crítica na importação USB do Seestar")
            final_usb_status = "failed"
            final_usb_result = "Falha interna: consulte os registos do sistema."
        finally:
            cleanup_warning = None
            if mounted_by_us and mount_path:
                cleanup_warning = sync_and_unmount_seestar(mount_path)
            base_result = final_usb_result
            job_status = final_usb_status or "completed"
            if cleanup_warning:
                prefix = f"{base_result.strip()} Aviso: " if base_result.strip() else "Aviso: "
                base_result = f"{prefix}{cleanup_warning}"[:512]
            BackgroundJobService.finish(
                SEESTAR_USB_JOB_KEY,
                status=job_status,
                last_result=base_result,
                last_count=copied_count,
                record_last_run=(copied_count > 0 or bool(cleanup_warning)),
            )


def run_seestar_wifi_task(app_context, user_id):
    """Tarefa em segundo plano para importar as fotos do Seestar por WiFi.

    Listagem via JSON-RPC (porta 4700) e transferências HTTP (porta 80) para
    uma pasta de staging local; a ingestão na Galeria é atómica e verificada.
    Só são transferidas as fotos cujo nome ainda não existe na Galeria do
    utilizador e os ficheiros no telescópio nunca são apagados.
    """
    with app_context:
        final_status: str = "failed"
        final_result: str = "Nenhum resultado registado."
        copied_count: int = 0
        staging_dir: Path | None = None

        try:
            host = get_runtime_config("SEESTAR_HOST", "") or ""
            if not host:
                final_status = "failed"
                final_result = "Erro: o endereço do Seestar (SEESTAR_HOST) não está configurado."
                return

            key_path = get_runtime_config("SEESTAR_KEY_PATH", "") or ""
            client = SeestarWifiClient(host=host, key_path=key_path or None)

            # I4: guardião de espaço livre antes de qualquer transferência.
            # A pasta de staging vive dentro dos uploads da galeria (mesmo
            # sistema de ficheiros) e é removida no bloco finally.
            staging_dir = Path(
                tempfile.mkdtemp(prefix="seestar-wifi-", dir=str(get_gallery_upload_dir()))
            )
            min_free_gb = get_min_free_gb()
            free_gb = free_space_gb(staging_dir)
            if free_gb < min_free_gb:
                final_status = "failed"
                final_result = (
                    f"Erro: espaço livre insuficiente ({free_gb:.1f} GB livres, "
                    f"mínimo {min_free_gb:.1f} GB). Importação abortada."
                )
                return

            BackgroundJobService.update_progress(
                SEESTAR_WIFI_JOB_KEY,
                last_result="A ligar ao Seestar e a listar ficheiros...",
            )

            # Listagem paginada via JSON-RPC; erros de configuração,
            # autenticação e ligação são propagados para os exceptores abaixo.
            remote_files = client.list_files(SEESTAR_EXTENSIONS)

            # Pré-filtro por nome: o sha256 só é conhecido depois do download,
            # pelo que a deduplicação por conteúdo fica a cargo da ingestão.
            existing_names = {
                row[0]
                for row in db.session.query(GalleryImage.filename).filter_by(user_id=user_id).all()
            }
            missing = [
                file_info
                for file_info in remote_files
                if str(file_info.get("name") or "") not in existing_names
            ]

            if not missing:
                final_status = "completed"
                final_result = "Sucesso: todas as fotos do Seestar já estão importadas."
                return

            # Transferir apenas os ausentes para a pasta de staging.
            transferred = 0
            for index, file_info in enumerate(missing, start=1):
                remote_name = str(file_info.get("name") or "")
                BackgroundJobService.update_progress(
                    SEESTAR_WIFI_JOB_KEY,
                    last_result=f"A transferir {index}/{len(missing)}: {remote_name}",
                )
                try:
                    # Sanitizar o nome: um telescópio malicioso ou com firmware
                    # defeituoso não deve conseguir escrever fora do staging.
                    safe_name = Path(remote_name).name
                    client.download_file(file_info["remote_path"], staging_dir / safe_name)
                    transferred += 1
                except SeestarConnectionError as exc:
                    logger.warning("Falha ao transferir %s: %s", remote_name, exc)
                # I4: rever o espaço livre ao fim de cada transferência.
                if free_space_gb(staging_dir) < min_free_gb:
                    logger.error("Espaço livre insuficiente; transferência WiFi interrompida.")
                    break

            if transferred == 0:
                final_status = "failed"
                final_result = "Falha: nenhum ficheiro foi transferido do Seestar."
                return

            # Ingestão atómica na Galeria (cópia verificada + registo na BD).
            # O staging contém apenas ficheiros ausentes (pré-filtro por nome +
            # dedupe sha256 na ingestão), portanto pode processar tudo de uma
            # vez; o limite alto existe só como cota de segurança.
            import_ids: list[int] = []
            copied_count = ingest_seestar_folder(
                staging_dir,
                user_id=user_id,
                limit=100000,
                collect_ids=import_ids,
            )

            final_status = "completed"
            final_result = f"Sucesso: {copied_count} imagens importadas via WiFi."

            if copied_count and current_app.config.get("AUTO_SOLVE_AFTER_INGEST", True):
                schedule_auto_solve(current_app, import_ids)

        except SeestarConfigError as exc:
            final_status = "failed"
            final_result = f"Erro de configuração: {exc}"[:512]
        except SeestarAuthenticationError as exc:
            final_status = "failed"
            final_result = f"Erro de autenticação no Seestar: {exc}"[:512]
        except SeestarConnectionError as exc:
            final_status = "failed"
            final_result = f"Erro de ligação ao Seestar: {exc}"[:512]
        except InsufficientSpaceError as exc:
            final_status = "failed"
            final_result = str(exc)[:512]
        except Exception:
            logger.exception("Falha crítica na importação WiFi do Seestar")
            final_status = "failed"
            final_result = "Falha interna: consulte os registos do sistema."
        finally:
            if staging_dir is not None:
                shutil.rmtree(staging_dir, ignore_errors=True)
            BackgroundJobService.finish(
                SEESTAR_WIFI_JOB_KEY,
                status=final_status,
                last_result=final_result,
                last_count=copied_count,
                record_last_run=copied_count > 0,
            )


@backup_bp.route("/")
@login_required
def index():
    runtime_config = {
        "RCLONE_REMOTE": get_runtime_config("RCLONE_REMOTE", "") or "",
        "RCLONE_PATH": get_runtime_config("RCLONE_PATH", "") or "",
    }
    # Histórico de sessões: paginação estável e filtro opcional por estado
    # (valores fora de SESSION_STATUSES são ignorados por list_sessions).
    page = request.args.get("page", 1, type=int)
    status_filter = request.args.get("status", "") or ""
    sessions_pagination = list_sessions(page=page, status=status_filter or None)
    return render_template(
        "backup/index.html",
        status=get_backup_status(),
        seestar_status=get_seestar_usb_status(),
        seestar_wifi_status=get_seestar_wifi_status(),
        database_status=get_database_backup_status(),
        pipeline=pipeline_status(),
        config=runtime_config,
        sessions_pagination=sessions_pagination,
        status_filter=status_filter if status_filter in SESSION_STATUS_KEYS else "",
        status_keys=SESSION_STATUS_KEYS,
        source_keys=SESSION_SOURCE_KEYS,
    )


@backup_bp.route("/status.json")
@login_required
@admin_required
def status_json():
    """Endpoint de monitorização do pipeline de cópia (só administração).

    Inclui também o estado das importações do Seestar (USB e WiFi) para que o
    cliente ``backup_status.js`` possa actualizar todos os cartões com um
    único pedido de polling.
    """
    payload = pipeline_status()
    payload["seestar_usb"] = get_seestar_usb_status()
    payload["seestar_wifi"] = get_seestar_wifi_status()
    payload["database"] = get_database_backup_status()
    return jsonify(payload)


@backup_bp.route("/run", methods=["POST"])
@login_required
@admin_required
def run_backup():
    """Inicia a cópia de segurança em segundo plano com lock atómico persistente."""
    remote = get_runtime_config("RCLONE_REMOTE", "") or ""
    path = get_runtime_config("RCLONE_PATH", "") or ""

    if not remote or not path:
        flash_i18n(
            "backup_rclone_not_configured",
            "RCLONE_REMOTE e RCLONE_PATH devem estar definidos nas configurações.",
            "danger",
        )
        return redirect(url_for("backup.index"))

    try:
        remote = validate_path_text(remote, "Remote do rclone")
        path = validate_directory_setting(path, "Caminho do rclone")
    except ValueError as exc:
        # Mensagem de validação dinâmica (caminho/remote inválido) — mantida em PT.
        flash(str(exc), "danger")
        return redirect(url_for("backup.index"))

    # Verificação otimista; o lock atómico definitivo é adquirido em run_phase_b.
    if get_backup_status().get("running"):
        flash_i18n(
            "backup_already_running", "Já existe uma cópia de segurança em curso.", "warning"
        )
        return redirect(url_for("backup.index"))

    thread = threading.Thread(
        target=run_rclone_task,
        args=(current_app.app_context(), "ui", current_user.id),
    )
    thread.daemon = True
    thread.start()

    flash_i18n("backup_started", "Cópia de segurança iniciada em segundo plano.", "info")
    return redirect(url_for("backup.index"))


@backup_bp.route("/database", methods=["POST"])
@login_required
@admin_required
def run_database_backup_route():
    """Inicia a cópia da base de dados em segundo plano (snapshot + rclone verificado).

    O snapshot coerente da base (diário, utilizadores, configurações) é criado
    com a API ``backup`` do ``sqlite3``, enviado para a pasta ``backups`` do
    destino remoto e confirmado no remoto via ``lsjson``; o snapshot local é
    removido após a execução. Corre sob lock próprio (``backup_database``),
    paralelo com a cópia da galeria.
    """
    remote = get_runtime_config("RCLONE_REMOTE", "") or ""
    if not remote:
        flash_i18n(
            "backup_db_not_configured",
            "RCLONE_REMOTE deve estar definido nas configurações.",
            "danger",
        )
        return redirect(url_for("backup.index"))

    # Verificação otimista; o lock atómico definitivo é adquirido em run_database_backup.
    if get_database_backup_status().get("running"):
        flash_i18n(
            "backup_db_in_progress",
            "Já existe uma cópia da base de dados em curso.",
            "warning",
        )
        return redirect(url_for("backup.index"))

    thread = threading.Thread(
        target=run_database_backup_task,
        args=(current_app.app_context(), "ui", current_user.id),
    )
    thread.daemon = True
    thread.start()

    flash_i18n("backup_db_started", "Cópia da base de dados iniciada em segundo plano.", "info")
    return redirect(url_for("backup.index"))


@backup_bp.route("/database/snapshots.json")
@login_required
@admin_required
def database_snapshots_json():
    """Lista os snapshots da base de dados guardados no remoto (só administração).

    Devolve ``{snapshots: [{name, size, modified}], keep}`` ordenados do mais
    recente para o mais antigo; ``keep`` é o número configurado de snapshots a
    manter (0 = poda desligada). Falhas do rclone são traduzíveis via
    ``error_key`` para o cliente.
    """
    remote = get_runtime_config("RCLONE_REMOTE", "") or ""
    if not remote:
        return jsonify(
            {
                "error": "RCLONE_REMOTE deve estar definido nas configurações.",
                "error_key": "backup_db_not_configured",
            }
        ), 400
    try:
        snapshots = list_remote_snapshots(remote)
    except SnapshotListError:
        logger.warning("Falha ao listar snapshots remotos da base de dados.")
        return jsonify(
            {
                "error": "Falha ao listar os snapshots remotos.",
                "error_key": "backup_db_snapshots_error",
            }
        ), 502
    return jsonify({"snapshots": snapshots, "keep": _get_keep_count()})


@backup_bp.route("/seestar-usb/run", methods=["POST"])
@login_required
@admin_required
def run_seestar_usb():
    """Inicia a ligação e transferência do Seestar USB com lock atómico persistente."""
    job = BackgroundJobService.acquire(
        job_type="seestar_usb",
        resource_key=SEESTAR_USB_JOB_KEY,
        user_id=current_user.id,
        initial_result="A detetar telescópio...",
    )
    if job is None:
        flash_i18n(
            "backup_seestar_usb_in_progress",
            "Já existe uma transferência do Seestar em curso.",
            "warning",
        )
        return redirect(url_for("backup.index"))

    thread = threading.Thread(
        target=run_seestar_usb_task, args=(current_app.app_context(), current_user.id)
    )
    thread.daemon = True
    thread.start()

    flash_i18n(
        "backup_seestar_usb_started",
        "Ligação e transferência do Seestar USB iniciada em segundo plano.",
        "info",
    )
    return redirect(url_for("backup.index"))


@backup_bp.route("/seestar-wifi/run", methods=["POST"])
@login_required
@admin_required
def run_seestar_wifi():
    """Inicia a importação WiFi do Seestar com lock atómico persistente."""
    host = get_runtime_config("SEESTAR_HOST", "") or ""
    if not host:
        flash_i18n(
            "backup_seestar_host_not_configured",
            "O endereço do Seestar (SEESTAR_HOST) não está configurado nas configurações.",
            "danger",
        )
        return redirect(url_for("backup.index"))

    job = BackgroundJobService.acquire(
        job_type="seestar_wifi",
        resource_key=SEESTAR_WIFI_JOB_KEY,
        user_id=current_user.id,
        initial_result="A ligar ao Seestar...",
    )
    if job is None:
        flash_i18n(
            "backup_seestar_wifi_in_progress",
            "Já existe uma importação WiFi do Seestar em curso.",
            "warning",
        )
        return redirect(url_for("backup.index"))

    thread = threading.Thread(
        target=run_seestar_wifi_task, args=(current_app.app_context(), current_user.id)
    )
    thread.daemon = True
    thread.start()

    flash_i18n(
        "backup_seestar_wifi_started",
        "Importação WiFi do Seestar iniciada em segundo plano.",
        "info",
    )
    return redirect(url_for("backup.index"))


@backup_bp.route("/seestar/status")
@login_required
@admin_required
def seestar_remote_status():
    """Consulta o estado Alpaca/REST do telescópio Seestar configurado."""
    host = get_runtime_config("SEESTAR_HOST", "") or current_app.config.get("SEESTAR_HOST", "")
    if not host:
        return jsonify(
            {
                "connected": False,
                "error": "SEESTAR_HOST não configurado.",
                "error_key": "seestar_host_not_configured",
            }
        ), 400
    try:
        controller = SeestarController(str(host))
        status = controller.get_status()
        if status is None:
            # Telescópio inacessível ou a não reportar estado: o cliente traduz
            # a chave em vez de mostrar um payload vazio.
            return jsonify(
                {"connected": False, "status": None, "error_key": "seestar_unavailable"}
            ), 503
        return jsonify({"connected": True, "status": status})
    except ValueError as exc:
        # Erro de validação do endereço (dinâmico): mantém-se a mensagem PT.
        return jsonify({"connected": False, "error": str(exc)}), 400
    except Exception:
        logger.exception("Erro ao consultar estado remoto do Seestar")
        return jsonify(
            {
                "connected": False,
                "error": "Erro ao contactar o Seestar.",
                "error_key": "seestar_contact_error",
            }
        ), 502


@backup_bp.route("/seestar/action", methods=["POST"])
@login_required
@admin_required
def seestar_remote_action():
    """Executa uma acção remota Alpaca/REST (park/abort/slew/capture) no Seestar."""
    data = request.get_json(silent=True) or request.form or {}
    host = get_runtime_config("SEESTAR_HOST", "") or current_app.config.get("SEESTAR_HOST", "")
    action = str(data.get("action", "")).strip().lower()
    if not host:
        return jsonify(
            {
                "ok": False,
                "error": "SEESTAR_HOST não configurado.",
                "error_key": "seestar_host_not_configured",
            }
        ), 400
    if action not in {"park", "abort", "slew", "capture"}:
        return jsonify(
            {"ok": False, "error": "Acção Seestar inválida.", "error_key": "seestar_invalid_action"}
        ), 400

    try:
        controller = SeestarController(str(host))
        if action == "park":
            ok = controller.park()
        elif action == "abort":
            ok = controller.abort()
        elif action == "slew":
            raw_ra = data.get("ra")
            raw_dec = data.get("dec")
            if raw_ra is None or raw_dec is None:
                return jsonify(
                    {
                        "ok": False,
                        "error": "Coordenadas em falta.",
                        "error_key": "seestar_missing_coords",
                    }
                ), 400
            ra = float(raw_ra)
            dec = float(raw_dec)
            if not (0.0 <= ra <= 24.0 and -90.0 <= dec <= 90.0):
                return jsonify(
                    {
                        "ok": False,
                        "error": "Coordenadas fora dos limites.",
                        "error_key": "seestar_coords_out_of_range",
                    }
                ), 400
            ok = controller.slew_to_coordinates(ra, dec)
        else:
            exposure = float(data.get("exposure", 1.0))
            if not 0.001 <= exposure <= 3600.0:
                return jsonify(
                    {
                        "ok": False,
                        "error": "Tempo de exposição inválido.",
                        "error_key": "seestar_invalid_exposure",
                    }
                ), 400
            ok = controller.capture_image(exposure_seconds=exposure)
        if ok:
            return jsonify({"ok": True})
        # A acção foi aceite mas o telescópio não a confirmou: chave traduzível.
        return jsonify({"ok": False, "error_key": "seestar_action_failed"}), 502
    except (ValueError, TypeError) as exc:
        # Conversão numérica inválida (dinâmico): mantém-se a mensagem PT.
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception:
        logger.exception("Erro ao executar acção remota no Seestar")
        return jsonify(
            {
                "ok": False,
                "error": "Erro ao comunicar com o Seestar.",
                "error_key": "seestar_comm_error",
            }
        ), 502
