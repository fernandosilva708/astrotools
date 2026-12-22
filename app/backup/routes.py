# SPDX-License-Identifier: GPL-2.0-only
import logging
import shutil
import subprocess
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
from app.decorators import admin_required
from app.gallery.ingest import (
    SEESTAR_EXTENSIONS,
    _remove_original_safely,
    extract_image_metadata,
    unique_destination_path,
)
from app.jobs import BackgroundJobService
from app.models import GalleryImage
from app.seestar import SeestarController
from app.utils import (
    get_gallery_upload_dir,
    resolve_project_path,
    validate_directory_setting,
    validate_path_text,
)

logger = logging.getLogger(__name__)

backup_bp = Blueprint("backup", __name__)

# Locks para controlo concorrente dos estados globais
backup_lock = threading.Lock()
seestar_usb_lock = threading.Lock()

# Estado global para monitorizar o backup
backup_status: dict[str, Any] = {
    "running": False,
    "last_result": "Nenhuma cópia efetuada.",
    "last_run": None,
}

# Estado global para monitorizar a importação do Seestar via USB
seestar_usb_status: dict[str, Any] = {
    "running": False,
    "last_result": "Nenhuma transferência efetuada.",
    "last_run": None,
}


BACKUP_JOB_KEY = "rclone_backup"
SEESTAR_USB_JOB_KEY = "seestar_usb"


def get_backup_status() -> dict[str, Any]:
    """Devolve o estado atual do backup a partir da tabela partilhada ``background_jobs``."""
    return BackgroundJobService.get_status(BACKUP_JOB_KEY, default_result="Nenhuma cópia efetuada.")


def get_seestar_usb_status() -> dict[str, Any]:
    """Devolve o estado atual do Seestar USB a partir da tabela partilhada ``background_jobs``."""
    return BackgroundJobService.get_status(
        SEESTAR_USB_JOB_KEY, default_result="Nenhuma transferência efetuada."
    )


def _mark_images_backed_up(backup_path: str) -> int:
    """Marca como salvaguardadas as imagens cujo ficheiro está em ``backup_path``."""
    try:
        root = resolve_project_path(backup_path).resolve()
        images = GalleryImage.query.filter_by(backup_status=False).all()
        updated = 0
        for image in images:
            if not image.filepath:
                continue
            candidate_path = Path(image.filepath).expanduser()
            if candidate_path.is_absolute():
                candidate = candidate_path.resolve()
            else:
                candidate = resolve_project_path(candidate_path).resolve()
            if candidate.is_relative_to(root):
                image.backup_status = True
                updated += 1
        if updated:
            db.session.commit()
        return updated
    except Exception as exc:
        db.session.rollback()
        logger.warning("Falha ao atualizar backup_status das imagens: %s", exc)
        return 0


def run_rclone_task(app_context, remote, path):
    """Tarefa em segundo plano para executar o rclone com estado persistido em BD."""
    with app_context:
        final_status = "completed"
        final_result = "Sucesso: Cópia concluída com êxito."
        record_run = True
        try:
            # rclone copy evita apagar dados no destino; --timeout limita cada transferência
            result = subprocess.run(
                ["rclone", "copy", path, remote, "--timeout", "10m"],
                capture_output=True,
                text=True,
                timeout=3600,
            )

            if result.returncode == 0:
                _mark_images_backed_up(path)
            else:
                final_status = "failed"
                final_result = f"Erro: {result.stderr[:150]}"
        except subprocess.TimeoutExpired:
            final_status = "timeout"
            final_result = "Erro: tempo limite da cópia excedido (3600s)."
        except Exception:
            logger.exception("Falha crítica na execução do backup rclone")
            final_status = "failed"
            final_result = "Falha interna: consulte os registos do sistema."
            record_run = False
        finally:
            now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            with backup_lock:
                backup_status["running"] = False
                backup_status["last_result"] = final_result
                if record_run:
                    backup_status["last_run"] = now_str
            BackgroundJobService.finish(
                BACKUP_JOB_KEY,
                status=final_status,
                last_result=final_result,
                record_last_run=record_run,
            )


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
        # Apenas alfanuméricos, /, _, -, ., :, n são permitidos
        if not all(c.isalnum() or c in "/_-.:" for c in str(resolved)):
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
            pass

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
                BackgroundJobService.finish(
                    SEESTAR_USB_JOB_KEY,
                    status="failed",
                    last_result="Erro: Telescópio Seestar não detetado por USB.",
                    record_last_run=False,
                )
                return

            BackgroundJobService.update_progress(
                SEESTAR_USB_JOB_KEY,
                last_result="Telescópio detetado. A processar ficheiros...",
            )

            # Pasta de destino na Galeria do AstroTools
            dest_dir = get_gallery_upload_dir()
            mount_dir = Path(mount_path)

            # Procurar todos os ficheiros com extensões válidas no telescópio
            files_to_process = sorted(
                filepath
                for filepath in mount_dir.rglob("*")
                if filepath.is_file() and filepath.suffix.lower() in SEESTAR_EXTENSIONS
            )

            if not files_to_process:
                BackgroundJobService.finish(
                    SEESTAR_USB_JOB_KEY,
                    status="completed",
                    last_result="Sucesso: Nenhum ficheiro para transferir.",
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
                        shutil.copy2(src_filepath, dest_filepath)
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
                # Só depois de todos os commits bem-sucedidos se removem duplicados antigos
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
            now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            with seestar_usb_lock:
                seestar_usb_status["last_result"] = final_usb_result
                seestar_usb_status["last_run"] = now_str

        except Exception:
            logger.exception("Falha crítica na importação USB do Seestar")
            final_usb_status = "failed"
            final_usb_result = "Falha interna: consulte os registos do sistema."
            with seestar_usb_lock:
                seestar_usb_status["last_result"] = final_usb_result
        finally:
            cleanup_warning = None
            if mounted_by_us and mount_path:
                cleanup_warning = sync_and_unmount_seestar(mount_path)
            current_job = get_seestar_usb_status()
            base_result = final_usb_result or current_job.get("last_result") or ""
            job_status = final_usb_status or current_job.get("status") or "completed"
            if cleanup_warning:
                prefix = f"{base_result.strip()} Aviso: " if base_result.strip() else "Aviso: "
                base_result = f"{prefix}{cleanup_warning}"[:512]
            with seestar_usb_lock:
                seestar_usb_status["last_result"] = base_result
                seestar_usb_status["running"] = False
            BackgroundJobService.finish(
                SEESTAR_USB_JOB_KEY,
                status=job_status,
                last_result=base_result,
                last_count=copied_count,
                record_last_run=(copied_count > 0 or bool(cleanup_warning)),
            )


@backup_bp.route("/")
@login_required
def index():
    runtime_config = {
        "RCLONE_REMOTE": get_runtime_config("RCLONE_REMOTE", "") or "",
        "RCLONE_PATH": get_runtime_config("RCLONE_PATH", "") or "",
    }
    return render_template(
        "backup/index.html",
        status=get_backup_status(),
        seestar_status=get_seestar_usb_status(),
        config=runtime_config,
    )


@backup_bp.route("/run", methods=["POST"])
@login_required
@admin_required
def run_backup():
    """Inicia a cópia de segurança em segundo plano com lock atómico persistente."""
    remote = get_runtime_config("RCLONE_REMOTE", "") or ""
    path = get_runtime_config("RCLONE_PATH", "") or ""

    if not remote or not path:
        flash("RCLONE_REMOTE e RCLONE_PATH devem estar definidos nas configurações.", "danger")
        return redirect(url_for("backup.index"))

    try:
        remote = validate_path_text(remote, "Remote do rclone")
        path = validate_directory_setting(path, "Caminho do rclone")
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("backup.index"))

    job = BackgroundJobService.acquire(
        job_type="backup",
        resource_key=BACKUP_JOB_KEY,
        user_id=current_user.id,
        initial_result="Em curso...",
    )
    if job is None:
        flash("Já existe uma cópia de segurança em curso.", "warning")
        return redirect(url_for("backup.index"))

    with backup_lock:
        backup_status["running"] = True
        backup_status["last_result"] = "Em curso..."

    thread = threading.Thread(
        target=run_rclone_task, args=(current_app.app_context(), remote, path)
    )
    thread.daemon = True
    thread.start()

    flash("Cópia de segurança iniciada em segundo plano.", "info")
    return redirect(url_for("backup.index"))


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
        flash("Já existe uma transferência do Seestar em curso.", "warning")
        return redirect(url_for("backup.index"))

    with seestar_usb_lock:
        seestar_usb_status["running"] = True
        seestar_usb_status["last_result"] = "A detetar telescópio..."

    thread = threading.Thread(
        target=run_seestar_usb_task, args=(current_app.app_context(), current_user.id)
    )
    thread.daemon = True
    thread.start()

    flash("Ligação e transferência do Seestar USB iniciada em segundo plano.", "info")
    return redirect(url_for("backup.index"))


@backup_bp.route("/seestar/status")
@login_required
@admin_required
def seestar_remote_status():
    """Consulta o estado Alpaca/REST do telescópio Seestar configurado."""
    host = get_runtime_config("SEESTAR_HOST", "") or current_app.config.get("SEESTAR_HOST", "")
    if not host:
        return jsonify({"connected": False, "error": "SEESTAR_HOST não configurado."}), 400
    try:
        controller = SeestarController(str(host))
        status = controller.get_status()
        if status is None:
            return jsonify({"connected": False, "status": None}), 503
        return jsonify({"connected": True, "status": status})
    except ValueError as exc:
        return jsonify({"connected": False, "error": str(exc)}), 400
    except Exception:
        logger.exception("Erro ao consultar estado remoto do Seestar")
        return jsonify({"connected": False, "error": "Erro ao contactar o Seestar."}), 502


@backup_bp.route("/seestar/action", methods=["POST"])
@login_required
@admin_required
def seestar_remote_action():
    """Executa uma acção remota Alpaca/REST (park/abort/slew/capture) no Seestar."""
    data = request.get_json(silent=True) or request.form or {}
    host = get_runtime_config("SEESTAR_HOST", "") or current_app.config.get("SEESTAR_HOST", "")
    action = str(data.get("action", "")).strip().lower()
    if not host:
        return jsonify({"ok": False, "error": "SEESTAR_HOST não configurado."}), 400
    if action not in {"park", "abort", "slew", "capture"}:
        return jsonify({"ok": False, "error": "Acção Seestar inválida."}), 400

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
                return jsonify({"ok": False, "error": "Coordenadas em falta."}), 400
            ra = float(raw_ra)
            dec = float(raw_dec)
            if not (0.0 <= ra <= 24.0 and -90.0 <= dec <= 90.0):
                return jsonify({"ok": False, "error": "Coordenadas fora dos limites."}), 400
            ok = controller.slew_to_coordinates(ra, dec)
        else:
            exposure = float(data.get("exposure", 1.0))
            if not 0.001 <= exposure <= 3600.0:
                return jsonify({"ok": False, "error": "Tempo de exposição inválido."}), 400
            ok = controller.capture_image(exposure_seconds=exposure)
        return jsonify({"ok": bool(ok)}), (200 if ok else 502)
    except (ValueError, TypeError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception:
        logger.exception("Erro ao executar acção remota no Seestar")
        return jsonify({"ok": False, "error": "Erro ao comunicar com o Seestar."}), 502
