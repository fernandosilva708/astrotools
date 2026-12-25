# SPDX-License-Identifier: GPL-2.0-only
"""Testes de cobertura de ``app/backup/routes.py``.

Cobrem os helpers de ficheiros/dispositivos, a limpeza do ponto de montagem,
a detecção do Seestar por USB (com ``Path``/``open`` isolados), as tarefas
USB/WiFi (com o hardware simulado) e as rotas HTTP do cartão de monitorização.
Nenhum teste toca hardware ou rede real.
"""

import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import db
from app.backup import routes as backup_routes
from app.backup.routes import (
    SEESTAR_USB_JOB_KEY,
    SEESTAR_WIFI_JOB_KEY,
    _is_safe_device_path,
    _local_file_exists,
    _resolve_block_device_for_mount,
    _stderr_detail,
    detect_seestar_usb,
    run_seestar_usb_task,
    run_seestar_wifi_task,
    sync_and_unmount_seestar,
)
from app.gallery.ingest import InsufficientSpaceError
from app.jobs import BackgroundJobService
from app.models import GalleryImage, User


def _create_user(username: str, *, is_admin: bool = False, password: str = "password123") -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "password123"):
    return client.post("/auth/login", data={"username": username, "password": password})


# ---------------------------------------------------------------------------
# Helpers de ficheiros e dispositivos
# ---------------------------------------------------------------------------
def test_local_file_exists_variants(tmp_path):
    """``_local_file_exists`` lida com None, vazio, relativo e absoluto."""
    assert _local_file_exists(None) is False
    assert _local_file_exists("") is False

    ficheiro = tmp_path / "presente.jpg"
    ficheiro.write_bytes(b"x")
    assert _local_file_exists(str(ficheiro)) is True
    assert _local_file_exists(str(tmp_path / "ausente.jpg")) is False

    # Caminho relativo resolvido contra a raiz do projecto (não existe → False)
    assert _local_file_exists("uploads/nao_existe.jpg") is False


def test_stderr_detail_bytes_and_str_branches():
    """``_stderr_detail`` decodifica bytes e trata stderr textual."""
    assert _stderr_detail(SimpleNamespace(stderr=b"falha grave")) == ": falha grave"
    assert _stderr_detail(SimpleNamespace(stderr="texto")) == ": texto"
    assert _stderr_detail(SimpleNamespace(stderr=None)) == ""
    # Limitação a 100 caracteres
    detalhe = _stderr_detail(SimpleNamespace(stderr=b"x" * 300))
    assert len(detalhe) == 2 + 100


def test_resolve_block_device_for_mount_match_and_error(tmp_path, monkeypatch):
    """A procura em /proc/mounts encontra o dispositivo ou tolera falhas."""
    import builtins

    # O alvo é escrito na forma nativa da plataforma porque a função o
    # normaliza com ``str(Path(...))`` (em Windows usa backslashes).
    target = str(Path("/media/pi/SEESTAR"))
    mounts = tmp_path / "mounts"
    mounts.write_text(f"/dev/sdb1 {target} ext4 rw 0 0\nother /mnt/x ext4 rw 0 0\n")
    real_open = builtins.open

    def fake_open(file, *args, **kwargs):
        if str(file) == "/proc/mounts":
            return real_open(mounts, *args, **kwargs)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    assert _resolve_block_device_for_mount("/media/pi/SEESTAR") == "/dev/sdb1"
    assert _resolve_block_device_for_mount("/ponto/inexistente") is None

    # Falha de abertura do /proc/mounts → None sem excepção
    def boom(file, *args, **kwargs):
        raise OSError("sem acesso")

    monkeypatch.setattr(builtins, "open", boom)
    assert _resolve_block_device_for_mount("/media/pi/SEESTAR") is None


def test_is_safe_device_path_rejects_control_chars():
    """Caminhos com caracteres de controlo são rejeitados sem excepção."""
    assert _is_safe_device_path("/dev/sdb1\x00") is False


# ---------------------------------------------------------------------------
# Limpeza do ponto de montagem
# ---------------------------------------------------------------------------
def test_sync_and_unmount_generic_sync_exception():
    """Uma excepção genérica no sync é reportada e o umount continua."""
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command == ["sync"]:
            raise RuntimeError("sync rebentou")
        return SimpleNamespace(returncode=0, stderr=b"")

    with patch("app.backup.routes.subprocess.run", side_effect=fake_run):
        warning = sync_and_unmount_seestar("/mnt/seestar")

    assert warning is not None
    assert "sync falhou: sync rebentou" in warning
    assert calls[-1] == ["sudo", "-n", "umount", "/mnt/seestar"]


def test_sync_and_unmount_umount_timeout_and_exception():
    """Timeout e erro genérico no umount são ambos reportados."""
    import subprocess as real_subprocess

    with patch(
        "app.backup.routes.subprocess.run",
        side_effect=[
            SimpleNamespace(returncode=0, stderr=b""),
            real_subprocess.TimeoutExpired("umount", 30),
        ],
    ):
        warning = sync_and_unmount_seestar("/mnt/seestar")
    assert warning is not None
    assert "timeout no umount" in warning

    with patch(
        "app.backup.routes.subprocess.run",
        side_effect=[
            SimpleNamespace(returncode=0, stderr=b""),
            OSError("umount indisponível"),
        ],
    ):
        warning = sync_and_unmount_seestar("/mnt/seestar")
    assert warning is not None
    assert "umount falhou: umount indisponível" in warning


# ---------------------------------------------------------------------------
# Detecção do Seestar por USB
# ---------------------------------------------------------------------------
def _patch_fake_paths(monkeypatch, tmp_path, special):
    """Substitui ``Path`` no módulo por uma fábrica que redirecciona caminhos especiais.

    As chaves de ``special`` são caminhos Linux (``/media``, ``/dev/disk/by-label``);
    a comparação normaliza os separadores para funcionar também em runners Windows.
    """
    real_path = Path

    def fake_path(value):
        resolved = real_path(str(value))
        candidates = {str(resolved), str(resolved).replace("\\", "/")}
        for key, mapped in special.items():
            if key in candidates:
                return real_path(mapped)
        return resolved

    monkeypatch.setattr(backup_routes, "Path", fake_path)


def _patch_fake_mounts(monkeypatch, responses):
    """Substitui ``builtins.open``; /proc/mounts devolve as respostas em sequência."""
    import builtins

    real_open = builtins.open
    state = {"index": 0}

    def fake_open(file, *args, **kwargs):
        if str(file) == "/proc/mounts":
            content = responses[min(state["index"], len(responses) - 1)]
            state["index"] += 1
            return io.StringIO(content)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)


def test_detect_seestar_usb_media_scan(tmp_path, monkeypatch):
    """A varredura de /media encontra uma montagem com estrutura esperada."""
    media = tmp_path / "media"
    user_dir = media / "pi"
    mount_dir = user_dir / "Seestar"
    (mount_dir / "MyPhotos").mkdir(parents=True)
    _patch_fake_paths(monkeypatch, tmp_path, {"/media": str(media)})

    mnt, by_us = detect_seestar_usb()
    assert mnt == str(mount_dir)
    assert by_us is False


def test_detect_seestar_usb_by_label_mounted(tmp_path, monkeypatch):
    """Um dispositivo por rótulo já montado é devolvido a partir de /proc/mounts."""
    by_label = tmp_path / "by-label"
    by_label.mkdir()
    label_file = by_label / "SEESTAR"
    label_file.write_bytes(b"")
    # O app compara com ``str(label_path.resolve())``; usa a mesma forma
    # normalizada para o teste ser válido em qualquer plataforma.
    mounts = f"{label_file.resolve()} /media/pi/SEESTAR ext4 rw 0 0\n"
    _patch_fake_paths(monkeypatch, tmp_path, {"/dev/disk/by-label": str(by_label)})
    _patch_fake_mounts(monkeypatch, [mounts])

    mnt, by_us = detect_seestar_usb()
    assert mnt == "/media/pi/SEESTAR"
    assert by_us is False


def test_detect_seestar_usb_mounts_error_falls_through(app, tmp_path, monkeypatch):
    """Falha ao ler /proc/mounts não impede a tentativa de montagem."""
    import builtins

    def boom(file, *args, **kwargs):
        raise OSError("sem acesso")

    monkeypatch.setattr(builtins, "open", boom)
    by_label = tmp_path / "by-label"
    by_label.mkdir()
    (by_label / "SEESTAR").write_bytes(b"")
    _patch_fake_paths(monkeypatch, tmp_path, {"/dev/disk/by-label": str(by_label)})
    # Sem udisksctl e sem mount funcional → não detetado
    monkeypatch.setattr(backup_routes.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        backup_routes.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(OSError("mount falhou")),
    )

    mnt, by_us = detect_seestar_usb()
    assert mnt is None
    assert by_us is False


# ---------------------------------------------------------------------------
# Tarefa de importação USB
# ---------------------------------------------------------------------------
def _patch_usb_env(monkeypatch, tmp_path, *, min_free=0.0, free=100.0):
    """Direciona a tarefa USB para pastas temporárias e espaço abundante."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: min_free)
    monkeypatch.setattr(backup_routes, "free_space_gb", lambda _p: free)
    monkeypatch.setattr(backup_routes, "extract_image_metadata", lambda _p: {})
    return uploads


def test_usb_task_telescope_not_detected(app, monkeypatch):
    """Sem telescópio detetado a tarefa falha com mensagem clara."""
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (None, False))

    run_seestar_usb_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "não detetado" in status["last_result"]


def test_usb_task_insufficient_space(app, tmp_path, monkeypatch):
    """Espaço livre abaixo do mínimo aborta a importação."""
    _patch_usb_env(monkeypatch, tmp_path, min_free=10.0, free=1.0)
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(tmp_path), False))

    run_seestar_usb_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "espaço livre insuficiente" in status["last_result"]


def test_usb_task_no_files(app, tmp_path, monkeypatch):
    """Montagem sem imagens conclui sem transferências."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "notas.txt").write_text("irrelevante")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    run_seestar_usb_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert "Nenhum ficheiro" in status["last_result"]


def test_usb_task_success_copies_and_deletes_original(app, tmp_path, monkeypatch):
    """Cópia verificada para a Galeria e remoção segura do original."""
    uploads = _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    origem = mount / "M31.jpg"
    origem.write_bytes(b"dados-da-m31")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("usbok")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        imagem = db.session.query(GalleryImage).filter_by(user_id=user.id).one()
        assert imagem.filename == "M31.jpg"
        assert Path(imagem.filepath).parent == uploads
        assert Path(imagem.filepath).is_file()
        assert imagem.sha256 == hashlib.sha256(b"dados-da-m31").hexdigest()
        # O original no telescópio foi removido após o commit
        assert not origem.exists()

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert "1 imagens transferidas" in status["last_result"]
    assert status["last_count"] == 1


def test_usb_task_duplicate_sha256_removes_original(app, tmp_path, monkeypatch):
    """Duplicado por sha256 com cópia local verificada não cria nova linha."""
    uploads = _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    origem = mount / "duplicada.jpg"
    origem.write_bytes(b"conteudo-igual")

    user = _create_user("dupusb")
    existente = GalleryImage(
        filename="duplicada.jpg",
        title="duplicada",
        filepath=str(uploads / "duplicada.jpg"),
        user_id=user.id,
        sha256=hashlib.sha256(b"conteudo-igual").hexdigest(),
        upload_status="uploaded",
    )
    db.session.add(existente)
    db.session.commit()
    (uploads / "duplicada.jpg").write_bytes(b"conteudo-igual")

    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 1
        # O original duplicado foi removido do telescópio
        assert not origem.exists()

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 0


def test_usb_task_critical_failure_reports_internal_error(app, tmp_path, monkeypatch):
    """Uma excepção inesperada resulta em 'failed' com mensagem genérica."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "foto.jpg").write_bytes(b"x")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    def boom(*args, **kwargs):
        raise RuntimeError("falha crítica simulada")

    monkeypatch.setattr(backup_routes, "cleanup_partials", boom)
    run_seestar_usb_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Falha interna" in status["last_result"]


def test_usb_task_unmounts_when_we_mounted(app, tmp_path, monkeypatch):
    """Quando a montagem foi feita pela app, a limpeza é executada no finally."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), True))
    monkeypatch.setattr(
        backup_routes, "sync_and_unmount_seestar", lambda _p: "sync falhou (código 1)"
    )

    run_seestar_usb_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert "Aviso:" in status["last_result"]
    assert "sync falhou" in status["last_result"]


# ---------------------------------------------------------------------------
# Tarefa de importação WiFi
# ---------------------------------------------------------------------------
class _FakeWifiClient:
    """Cliente WiFi simulado: listagem e transferência controláveis."""

    last_instance = None
    # Atributos de classe: os testes configuram-nos antes da execução da tarefa
    remote_files: list = []
    list_error = None
    download_error = None
    list_calls = 0

    def __init__(self, host, key_path=None, **kwargs):
        type(self).last_instance = self
        type(self).list_calls = 0
        self.host = host
        self.key_path = key_path
        self.downloads = []

    def list_files(self, extensions):
        type(self).list_calls += 1
        if self.list_error is not None:
            raise self.list_error
        return list(self.remote_files)

    def download_file(self, remote_path, dest):
        if self.download_error is not None:
            raise self.download_error
        dest.write_bytes(b"wifi-foto")
        self.downloads.append(remote_path)


def _patch_wifi_env(monkeypatch, tmp_path, *, host="192.168.88.50", free=100.0, min_free=0.0):
    """Direciona a tarefa WiFi para pastas temporárias e espaço abundante."""
    uploads = tmp_path / "uploads"
    uploads.mkdir(exist_ok=True)
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: min_free)
    monkeypatch.setattr(backup_routes, "free_space_gb", lambda _p: free)
    monkeypatch.setattr(
        backup_routes,
        "get_runtime_config",
        lambda key, default="": {"SEESTAR_HOST": host, "SEESTAR_KEY_PATH": ""}.get(key, default),
    )
    monkeypatch.setattr(backup_routes, "SeestarWifiClient", _FakeWifiClient)
    _FakeWifiClient.last_instance = None
    _FakeWifiClient.remote_files = []
    _FakeWifiClient.list_error = None
    _FakeWifiClient.download_error = None
    _FakeWifiClient.list_calls = 0
    return uploads


def test_wifi_task_missing_host(app, tmp_path, monkeypatch):
    """Sem SEESTAR_HOST a tarefa falha com mensagem de configuração."""
    _patch_wifi_env(monkeypatch, tmp_path, host="")

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "não está configurado" in status["last_result"]


def test_wifi_task_insufficient_space(app, tmp_path, monkeypatch):
    """Espaço livre abaixo do mínimo aborta antes de ligar ao telescópio."""
    _patch_wifi_env(monkeypatch, tmp_path, free=1.0, min_free=10.0)

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "espaço livre insuficiente" in status["last_result"]
    # A listagem remota nunca chega a ser pedida
    assert _FakeWifiClient.list_calls == 0


def test_wifi_task_all_already_imported(app, tmp_path, monkeypatch):
    """Ficheiros cujos nomes já existem na Galeria não são transferidos."""
    _patch_wifi_env(monkeypatch, tmp_path)
    user = _create_user("wifidupe")
    db.session.add(
        GalleryImage(
            filename="ja_tem.jpg", title="ja_tem", filepath="/x/ja_tem.jpg", user_id=user.id
        )
    )
    db.session.commit()

    _FakeWifiClient.remote_files = [{"name": "ja_tem.jpg", "remote_path": "/photos/ja_tem.jpg"}]

    run_seestar_wifi_task(app.app_context(), user_id=user.id)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert "já estão importadas" in status["last_result"]
    client = _FakeWifiClient.last_instance
    assert client is not None and client.downloads == []


def test_wifi_task_success_ingests_and_solves(app, tmp_path, monkeypatch):
    """Transferência bem sucedida ingere na Galeria e agenda auto-solve."""
    _patch_wifi_env(monkeypatch, tmp_path)
    user = _create_user("wifik")
    _FakeWifiClient.remote_files = [{"name": "nova.jpg", "remote_path": "/photos/nova.jpg"}]

    ingest_calls = []

    def fake_ingest(staging_dir, **kwargs):
        ingest_calls.append(Path(staging_dir))
        kwargs["collect_ids"].append(42)
        return 1

    solve_calls = []
    monkeypatch.setattr(backup_routes, "ingest_seestar_folder", fake_ingest)
    monkeypatch.setattr(
        backup_routes, "schedule_auto_solve", lambda app_obj, ids: solve_calls.append(ids)
    )

    run_seestar_wifi_task(app.app_context(), user_id=user.id)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert "1 imagens importadas" in status["last_result"]
    assert len(ingest_calls) == 1
    # A pasta de staging foi removida no finally
    assert not ingest_calls[0].exists()
    assert solve_calls == [[42]]
    client = _FakeWifiClient.last_instance
    assert client is not None
    assert client.downloads == ["/photos/nova.jpg"]


def test_wifi_task_all_downloads_fail(app, tmp_path, monkeypatch):
    """Se todas as transferências falham, a tarefa reporta falha."""
    from app.seestar_wifi import SeestarConnectionError

    _patch_wifi_env(monkeypatch, tmp_path)
    user = _create_user("wififalha")
    _FakeWifiClient.remote_files = [{"name": "a.jpg", "remote_path": "/photos/a.jpg"}]
    _FakeWifiClient.download_error = SeestarConnectionError("ligação recusada")

    run_seestar_wifi_task(app.app_context(), user_id=user.id)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "nenhum ficheiro foi transferido" in status["last_result"]


def test_wifi_task_config_error(app, tmp_path, monkeypatch):
    """Erros de configuração do cliente WiFi são reportados dedicadamente."""
    from app.seestar_wifi import SeestarConfigError

    _patch_wifi_env(monkeypatch, tmp_path)
    _FakeWifiClient.list_error = SeestarConfigError("endereço inválido")

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Erro de configuração" in status["last_result"]


def test_wifi_task_authentication_error(app, tmp_path, monkeypatch):
    """Erros de autenticação no handshake RSA são reportados."""
    from app.seestar_wifi import SeestarAuthenticationError

    _patch_wifi_env(monkeypatch, tmp_path)
    _FakeWifiClient.list_error = SeestarAuthenticationError("chave inválida")

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Erro de autenticação" in status["last_result"]


def test_wifi_task_connection_error(app, tmp_path, monkeypatch):
    """Falhas de ligação ao telescópio são reportadas."""
    from app.seestar_wifi import SeestarConnectionError

    _patch_wifi_env(monkeypatch, tmp_path)
    _FakeWifiClient.list_error = SeestarConnectionError("timeout")

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Erro de ligação" in status["last_result"]


def test_wifi_task_insufficient_space_error(app, tmp_path, monkeypatch):
    """A ingestão pode abortar por espaço e a tarefa propaga a mensagem."""
    _patch_wifi_env(monkeypatch, tmp_path)
    user = _create_user("wifispaco")
    _FakeWifiClient.remote_files = [{"name": "b.jpg", "remote_path": "/photos/b.jpg"}]

    def fake_ingest(staging_dir, **kwargs):
        raise InsufficientSpaceError("sem espaço no disco")

    monkeypatch.setattr(backup_routes, "ingest_seestar_folder", fake_ingest)

    run_seestar_wifi_task(app.app_context(), user_id=user.id)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "sem espaço no disco" in status["last_result"]


def test_wifi_task_critical_failure(app, tmp_path, monkeypatch):
    """Uma excepção inesperada resulta em mensagem genérica de falha interna."""
    _patch_wifi_env(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise RuntimeError("falha crítica WiFi")

    monkeypatch.setattr(backup_routes, "ingest_seestar_folder", boom)
    _FakeWifiClient.remote_files = [{"name": "c.jpg", "remote_path": "/photos/c.jpg"}]

    run_seestar_wifi_task(app.app_context(), user_id=1)

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Falha interna" in status["last_result"]


# ---------------------------------------------------------------------------
# Rotas HTTP do cartão de monitorização
# ---------------------------------------------------------------------------
class _FakeThread:
    """Thread simulada: regista o alvo sem executar."""

    instances = []

    def __init__(self, target=None, args=(), kwargs=None):
        self.target = target
        self.args = args
        self.daemon = False
        _FakeThread.instances.append(self)

    def start(self):
        pass


def _patch_thread(monkeypatch):
    _FakeThread.instances = []
    monkeypatch.setattr(backup_routes, "threading", SimpleNamespace(Thread=_FakeThread))
    return _FakeThread.instances


def test_backup_index_requires_login(client):
    """O cartão de backup exige sessão iniciada."""
    response = client.get("/backup/", follow_redirects=False)
    assert response.status_code == 302


def test_backup_index_renders_for_logged_user(app, client):
    """Utilizador autenticado (não admin) vê o cartão de backup."""
    _create_user("viewer")
    _login(client, "viewer")
    response = client.get("/backup/")
    assert response.status_code == 200


def test_backup_index_polling_script_admin_only(app, client):
    """O polling do estado (backup_status.js) só é carregado por administradores.

    O endpoint /backup/status.json é admin_required; um utilizador comum que
    visse o script receberia 403 em cada ciclo. Os ids dos cartões existem
    para ambos (renderização server-side), mas o script não.
    """
    _create_user("viewer_poll")
    _login(client, "viewer_poll")
    html = client.get("/backup/").get_data(as_text=True)
    assert "backup_status.js" not in html
    # Os ids de polling existem na renderização base (úteis para depuração).
    assert 'id="backup-sync-card"' in html
    assert 'id="backup-sync-status"' in html

    client.get("/auth/logout")
    _create_user("admin_poll", is_admin=True)
    _login(client, "admin_poll")
    html = client.get("/backup/").get_data(as_text=True)
    assert "backup_status.js" in html
    assert 'data-status-url="/backup/status.json"' in html


def test_backup_index_remote_control_admin_only(app, client):
    """O cartão de controlo remoto do Seestar só aparece a administradores.

    Os endpoints /backup/seestar/* são admin_required; mostrar o cartão a
    utilizadores comuns geraria erros 403 na interface.
    """
    _create_user("viewer_remote")
    _login(client, "viewer_remote")
    html = client.get("/backup/").get_data(as_text=True)
    assert 'id="seestar-remote-status"' not in html
    assert 'id="seestar-remote-details"' not in html
    assert "seestar_remote.js" not in html

    client.get("/auth/logout")
    _create_user("admin_remote", is_admin=True)
    _login(client, "admin_remote")
    html = client.get("/backup/").get_data(as_text=True)
    assert 'id="seestar-remote-status"' in html
    assert 'id="seestar-remote-details"' in html
    assert 'id="seestar-remote-check"' in html
    assert 'data-seestar-action="park"' in html
    assert 'data-seestar-action="abort"' in html
    assert 'data-seestar-action="capture"' in html
    assert 'data-seestar-action="slew"' in html
    # O módulo dedicado é carregado via block scripts (nível superior).
    assert "seestar_remote.js" in html


def test_status_json_admin_only(app, client):
    """``/backup/status.json`` é restrito à administração."""
    _create_user("naoadmin")
    _login(client, "naoadmin")
    assert client.get("/backup/status.json").status_code == 403

    _create_user("adminstatus", is_admin=True)
    client.get("/auth/logout")
    _login(client, "adminstatus")
    response = client.get("/backup/status.json")
    assert response.status_code == 200
    data = response.get_json()
    assert "running" in data


def _patch_rclone_config(monkeypatch, remote="onedrive", path=None):
    monkeypatch.setattr(
        backup_routes,
        "get_runtime_config",
        lambda key, default="": {"RCLONE_REMOTE": remote, "RCLONE_PATH": path or ""}.get(
            key, default
        ),
    )


def test_run_backup_missing_config_redirects(app, client, monkeypatch):
    """Sem RCLONE_REMOTE/PATH a rota informa e redireciona."""
    _create_user("adminrun", is_admin=True)
    _login(client, "adminrun")
    _patch_rclone_config(monkeypatch, remote="", path="")

    response = client.post("/backup/run", follow_redirects=False)
    assert response.status_code == 302


def test_run_backup_invalid_path_redirects(app, client, monkeypatch, tmp_path):
    """Um caminho com traversal é rejeitado com mensagem de erro."""
    _create_user("adminrun2", is_admin=True)
    _login(client, "adminrun2")
    _patch_rclone_config(monkeypatch, remote="onedrive", path=str(tmp_path / ".." / "x"))

    response = client.post("/backup/run", follow_redirects=False)
    assert response.status_code == 302


def test_run_backup_already_running_redirects(app, client, monkeypatch):
    """Com uma cópia em curso a rota não inicia outra."""
    _create_user("adminrun3", is_admin=True)
    _login(client, "adminrun3")
    _patch_rclone_config(monkeypatch, remote="onedrive", path="/tmp")
    monkeypatch.setattr(backup_routes, "get_backup_status", lambda: {"running": True})
    threads = _patch_thread(monkeypatch)

    response = client.post("/backup/run", follow_redirects=False)
    assert response.status_code == 302
    assert threads == []


def test_run_backup_starts_thread(app, client, monkeypatch, tmp_path):
    """Configuração válida inicia a Fase B em segundo plano."""
    _create_user("adminrun4", is_admin=True)
    _login(client, "adminrun4")
    _patch_rclone_config(monkeypatch, remote="onedrive", path=str(tmp_path))
    monkeypatch.setattr(backup_routes, "get_backup_status", lambda: {"running": False})
    threads = _patch_thread(monkeypatch)

    response = client.post("/backup/run", follow_redirects=False)
    assert response.status_code == 302
    assert len(threads) == 1
    assert threads[0].target is backup_routes.run_rclone_task
    assert threads[0].args[1] == "ui"


def test_seestar_usb_run_lock_busy(app, client, monkeypatch):
    """Com lock activo a rota recusa uma segunda transferência."""
    _create_user("adminusb", is_admin=True)
    _login(client, "adminusb")
    monkeypatch.setattr(
        backup_routes.BackgroundJobService,
        "acquire",
        classmethod(lambda cls, **kwargs: None),
    )

    response = client.post("/backup/seestar-usb/run", follow_redirects=False)
    assert response.status_code == 302


def test_seestar_usb_run_starts_thread(app, client, monkeypatch):
    """Sem lock a rota inicia a tarefa USB em segundo plano."""
    admin = _create_user("adminusb2", is_admin=True)
    _login(client, "adminusb2")
    threads = _patch_thread(monkeypatch)

    response = client.post("/backup/seestar-usb/run", follow_redirects=False)
    assert response.status_code == 302
    assert len(threads) == 1
    assert threads[0].target is backup_routes.run_seestar_usb_task
    assert threads[0].args[1] == admin.id


def test_seestar_wifi_run_missing_host(app, client, monkeypatch):
    """Sem SEESTAR_HOST a rota WiFi informa e redireciona."""
    _create_user("adminwifi", is_admin=True)
    _login(client, "adminwifi")
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "")

    response = client.post("/backup/seestar-wifi/run", follow_redirects=False)
    assert response.status_code == 302


def test_seestar_wifi_run_lock_busy(app, client, monkeypatch):
    """Com lock WiFi activo a rota recusa uma segunda importação."""
    _create_user("adminwifi2", is_admin=True)
    _login(client, "adminwifi2")
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(
        backup_routes.BackgroundJobService,
        "acquire",
        classmethod(lambda cls, **kwargs: None),
    )

    response = client.post("/backup/seestar-wifi/run", follow_redirects=False)
    assert response.status_code == 302


def test_seestar_wifi_run_starts_thread(app, client, monkeypatch):
    """Sem lock a rota inicia a tarefa WiFi com o id do utilizador."""
    admin = _create_user("adminwifi3", is_admin=True)
    _login(client, "adminwifi3")
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    threads = _patch_thread(monkeypatch)

    response = client.post("/backup/seestar-wifi/run", follow_redirects=False)
    assert response.status_code == 302
    assert len(threads) == 1
    assert threads[0].target is backup_routes.run_seestar_wifi_task
    assert threads[0].args[1] == admin.id


# ---------------------------------------------------------------------------
# Estado e acções remotas do Seestar
# ---------------------------------------------------------------------------
class _FakeSeestarController:
    """Controlador Seestar simulado com comportamento configurável."""

    last_instance = None
    status: dict | None = {"state": "connected"}
    constructor_error: BaseException | None = None
    action_result = True
    action_error: BaseException | None = None

    def __init__(self, host):
        error = type(self).constructor_error
        if error is not None:
            raise error
        type(self).last_instance = self
        self.host = host

    def get_status(self):
        return type(self).status

    def park(self, *args, **kwargs):
        error = type(self).action_error
        if error is not None:
            raise error
        return type(self).action_result

    abort = park
    slew_to_coordinates = park
    capture_image = park


def _login_admin(client):
    admin = _create_user("seestaradmin", is_admin=True)
    _login(client, "seestaradmin")
    return admin


def test_seestar_remote_status_requires_host(app, client, monkeypatch):
    """Sem SEESTAR_HOST o endpoint devolve 400."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "")
    # Força a config vazia mesmo se o .env do ambiente de desenvolvimento o definir
    monkeypatch.setitem(app.config, "SEESTAR_HOST", "")

    response = client.get("/backup/seestar/status")
    assert response.status_code == 400
    data = response.get_json()
    assert data["connected"] is False
    # error_key permite ao cliente (UI de controlo remoto) traduzir o erro.
    assert data["error_key"] == "seestar_host_not_configured"


def test_seestar_remote_status_success(app, client, monkeypatch):
    """Estado devolvido pelo controlador é encaminhado com connected=True.

    A forma do payload reflete a que a UI de controlo remoto consome:
    ``tracking``/``slewing`` para a linha de detalhes e ``ra``/``dec``
    para as coordenadas atuais do telescópio.
    """
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    real_status = {
        "connected": True,
        "slewing": False,
        "tracking": True,
        "ra": 12.5,
        "dec": -30.0,
    }
    _FakeSeestarController.status = real_status
    _FakeSeestarController.constructor_error = None

    response = client.get("/backup/seestar/status")
    assert response.status_code == 200
    data = response.get_json()
    assert data["connected"] is True
    assert data["status"] == real_status


def test_seestar_remote_status_unavailable(app, client, monkeypatch):
    """Controlador sem estado devolve 503."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.status = None

    response = client.get("/backup/seestar/status")
    assert response.status_code == 503
    assert response.get_json()["error_key"] == "seestar_unavailable"


def test_seestar_remote_status_value_error(app, client, monkeypatch):
    """Host inválido (ValueError do construtor) devolve 400."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.constructor_error = ValueError("host malformado")

    response = client.get("/backup/seestar/status")
    assert response.status_code == 400
    assert "host malformado" in response.get_json()["error"]


def test_seestar_remote_status_generic_error(app, client, monkeypatch):
    """Qualquer outra excepção devolve 502."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.constructor_error = RuntimeError("rede caída")

    response = client.get("/backup/seestar/status")
    assert response.status_code == 502
    assert response.get_json()["error_key"] == "seestar_contact_error"


def test_seestar_action_missing_host(app, client, monkeypatch):
    """Acção sem SEESTAR_HOST devolve 400."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "")
    monkeypatch.setitem(app.config, "SEESTAR_HOST", "")

    response = client.post("/backup/seestar/action", json={"action": "park"})
    assert response.status_code == 400
    assert response.get_json()["error_key"] == "seestar_host_not_configured"


def test_seestar_action_invalid_action(app, client, monkeypatch):
    """Acção desconhecida devolve 400."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)

    response = client.post("/backup/seestar/action", json={"action": "dançar"})
    assert response.status_code == 400
    assert "inválida" in response.get_json()["error"]
    assert response.get_json()["error_key"] == "seestar_invalid_action"


def test_seestar_action_park_success_and_failure(app, client, monkeypatch):
    """Park devolve 200 quando tem sucesso e 502 quando o controlador falha."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.constructor_error = None
    _FakeSeestarController.action_error = None

    _FakeSeestarController.action_result = True
    assert client.post("/backup/seestar/action", json={"action": "PARK"}).status_code == 200

    _FakeSeestarController.action_result = False
    response = client.post("/backup/seestar/action", json={"action": "abort"})
    assert response.status_code == 502
    # Acção aceite mas não confirmada pelo telescópio: chave traduzível.
    assert response.get_json()["error_key"] == "seestar_action_failed"


def test_seestar_action_slew_validation(app, client, monkeypatch):
    """Slew exige coordenadas válidas dentro dos limites."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.constructor_error = None
    _FakeSeestarController.action_error = None
    _FakeSeestarController.action_result = True

    # Sem coordenadas
    response = client.post("/backup/seestar/action", json={"action": "slew"})
    assert response.status_code == 400
    assert "falta" in response.get_json()["error"]
    assert response.get_json()["error_key"] == "seestar_missing_coords"

    # Ra fora de limites
    response = client.post(
        "/backup/seestar/action", json={"action": "slew", "ra": 25.0, "dec": 10.0}
    )
    assert response.status_code == 400
    assert "limites" in response.get_json()["error"]
    assert response.get_json()["error_key"] == "seestar_coords_out_of_range"

    # Coordenadas válidas
    response = client.post(
        "/backup/seestar/action", json={"action": "slew", "ra": 12.5, "dec": -30.0}
    )
    assert response.status_code == 200

    # Valor não numérico → ValueError → 400
    response = client.post(
        "/backup/seestar/action", json={"action": "slew", "ra": "abc", "dec": 1.0}
    )
    assert response.status_code == 400


def test_seestar_action_capture_validation(app, client, monkeypatch):
    """Capture valida o tempo de exposição e propaga erros do controlador."""
    _login_admin(client)
    monkeypatch.setattr(backup_routes, "get_runtime_config", lambda key, default="": "10.0.0.5")
    monkeypatch.setattr(backup_routes, "SeestarController", _FakeSeestarController)
    _FakeSeestarController.constructor_error = None
    _FakeSeestarController.action_error = None
    _FakeSeestarController.action_result = True

    # Exposição fora dos limites
    response = client.post("/backup/seestar/action", json={"action": "capture", "exposure": 0.0})
    assert response.status_code == 400
    assert "exposição" in response.get_json()["error"]
    assert response.get_json()["error_key"] == "seestar_invalid_exposure"

    # Exposição válida
    response = client.post("/backup/seestar/action", json={"action": "capture", "exposure": 30.0})
    assert response.status_code == 200

    # Erro genérico do controlador → 502 com chave traduzível
    _FakeSeestarController.action_error = RuntimeError("hardware indisponível")
    response = client.post("/backup/seestar/action", json={"action": "park"})
    assert response.status_code == 502
    assert response.get_json()["error_key"] == "seestar_comm_error"
    _FakeSeestarController.action_error = None


def test_seestar_action_requires_admin(app, client):
    """Utilizador não admin não executa acções remotas."""
    _create_user("usercomum")
    _login(client, "usercomum")
    response = client.post("/backup/seestar/action", json={"action": "park"})
    assert response.status_code == 403


# ---------------------------------------------------------------------------
# Linhas remanescentes: detecção USB avançada e casos-limite da tarefa USB
# ---------------------------------------------------------------------------
def test_detect_seestar_usb_media_scan_sem_estrutura(tmp_path, monkeypatch):
    """Um directório com nome seestar é devolvido mesmo sem MyPhotos/EMMC."""
    media = tmp_path / "media"
    mount_dir = media / "pi" / "SeestarS50"
    mount_dir.mkdir(parents=True)
    _patch_fake_paths(monkeypatch, tmp_path, {"/media": str(media)})

    mnt, by_us = detect_seestar_usb()
    assert mnt == str(mount_dir)
    assert by_us is False


def test_detect_seestar_usb_udisks_mount_reinspecting_mounts(tmp_path, monkeypatch):
    """Após montagem udisks sem caminho na saída, /proc/mounts é reinspeccionado."""
    by_label = tmp_path / "by-label"
    by_label.mkdir()
    label_file = by_label / "SEESTAR"
    label_file.write_bytes(b"")
    device = str(label_file.resolve())

    media = tmp_path / "media"
    media.mkdir()
    _patch_fake_paths(
        monkeypatch, tmp_path, {"/media": str(media), "/dev/disk/by-label": str(by_label)}
    )
    # Primeira leitura: não montado; segunda (pós-udisks): dispositivo aparece montado
    _patch_fake_mounts(
        monkeypatch,
        ["", f"{device} /media/pi/SEESTAR ext4 rw 0 0\n"],
    )
    monkeypatch.setattr(backup_routes.shutil, "which", lambda name: "/usr/bin/udisksctl")
    monkeypatch.setattr(
        backup_routes.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="Mounted /dev/sdb1", stderr=b""),
    )

    mnt, by_us = detect_seestar_usb()
    assert mnt == "/media/pi/SEESTAR"
    assert by_us is True


def test_detect_seestar_usb_udisks_excecao_cai_no_fallback(app, tmp_path, monkeypatch):
    """Se udisksctl lança OSError a exceção é capturada e tenta-se a montagem directa."""
    import shutil as real_shutil

    by_label = tmp_path / "by-label"
    by_label.mkdir()
    (by_label / "SEESTAR").write_bytes(b"")

    media = tmp_path / "media"
    media.mkdir()
    _patch_fake_paths(
        monkeypatch, tmp_path, {"/media": str(media), "/dev/disk/by-label": str(by_label)}
    )
    _patch_fake_mounts(monkeypatch, [""])
    monkeypatch.setattr(backup_routes.shutil, "which", lambda name: "/usr/bin/udisksctl")

    def fake_run(command, **kwargs):
        if command[0] == "udisksctl":
            raise OSError("udisksctl indisponível")
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

    monkeypatch.setattr(backup_routes.subprocess, "run", fake_run)

    mount_point = Path(app.root_path).parent / "instance" / "seestar_usb"
    try:
        mnt, by_us = detect_seestar_usb()
        # O mount directo também falhou (returncode=1) → telescópio não detetado.
        assert mnt is None
        assert by_us is False
    finally:
        real_shutil.rmtree(mount_point, ignore_errors=True)


def test_detect_seestar_usb_direct_mount_fallback(app, tmp_path, monkeypatch):
    """Sem udisksctl a app tenta montar directamente em instance/seestar_usb."""
    import shutil as real_shutil

    by_label = tmp_path / "by-label"
    by_label.mkdir()
    (by_label / "SEESTAR").write_bytes(b"")

    media = tmp_path / "media"
    media.mkdir()
    _patch_fake_paths(
        monkeypatch, tmp_path, {"/media": str(media), "/dev/disk/by-label": str(by_label)}
    )
    _patch_fake_mounts(monkeypatch, [""])
    monkeypatch.setattr(backup_routes.shutil, "which", lambda name: None)

    mount_calls = []

    def fake_run(command, **kwargs):
        mount_calls.append(command)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(backup_routes.subprocess, "run", fake_run)

    try:
        mnt, by_us = detect_seestar_usb()
        assert by_us is True
        assert mnt is not None
        # Normaliza separadores: em Windows o caminho usa backslashes
        assert mnt.replace("\\", "/").endswith("instance/seestar_usb")
        assert mount_calls and mount_calls[0][0] == "mount"
    finally:
        if mnt:
            real_shutil.rmtree(Path(mnt), ignore_errors=True)


def test_usb_task_existing_filename_dedup(app, tmp_path, monkeypatch):
    """Nome já registado na BD (conteúdo diferente) evita duplicar a linha."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    origem = mount / "mesmo_nome.jpg"
    origem.write_bytes(b"conteudo-novo")

    user = _create_user("namedup")
    db.session.add(
        GalleryImage(
            filename="mesmo_nome.jpg",
            title="mesmo_nome",
            filepath=str(tmp_path / "outras.jpg"),
            user_id=user.id,
            sha256=hashlib.sha256(b"outro-conteudo").hexdigest(),
            upload_status="pending",
        )
    )
    db.session.commit()

    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 1
        # Duplicado por nome: original removido após confirmação
        assert not origem.exists()

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 0


def test_usb_task_hash_mismatch_skips_file(app, tmp_path, monkeypatch):
    """Cópia com hash divergente é descartada e o ficheiro ignorado."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "divergente.jpg").write_bytes(b"dados")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))
    # A cópia "verificada" devolve hash/tamanho incorretos
    monkeypatch.setattr(backup_routes, "_copy_and_fsync", lambda src, dest: ("deadbeef", 999))

    user = _create_user("hashmismatch")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 0

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 0


def test_usb_task_metadata_error_continues(app, tmp_path, monkeypatch):
    """Erro na extracção de metadados não aborta a importação dos restantes."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "boa.jpg").write_bytes(b"bons-dados")
    (mount / "mau.jpg").write_bytes(b"dados-mau")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    def metadata_or_fail(path):
        if "mau" in path:
            raise ValueError("FITS corrompido")
        return {}

    monkeypatch.setattr(backup_routes, "extract_image_metadata", metadata_or_fail)

    user = _create_user("metaerr")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        imagens = db.session.query(GalleryImage).filter_by(user_id=user.id).all()
        assert len(imagens) == 1
        assert imagens[0].filename == "boa.jpg"


def test_usb_task_commits_in_batches_of_ten(app, tmp_path, monkeypatch):
    """Com mais de 10 ficheiros o lote é confirmado em tranches de 10."""
    _patch_usb_env(monkeypatch, tmp_path)
    mount = tmp_path / "seestar"
    mount.mkdir()
    for i in range(12):
        (mount / f"foto_{i:02d}.jpg").write_bytes(f"dados-{i}".encode())
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("lotes")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 12
        # Todos os originais removidos
        assert list(mount.rglob("*.jpg")) == []

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 12


def test_usb_task_space_check_stops_loop(app, tmp_path, monkeypatch):
    """A reverificação de espaço no ciclo interrompe a cópia a meio."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: 10.0)
    # Chamadas: verificação inicial, ficheiro 1 (ok), ficheiro 2 (sem espaço)
    calls = {"n": 0}

    def space_sequence(_p):
        calls["n"] += 1
        return [100.0, 100.0, 1.0][min(calls["n"] - 1, 2)]

    monkeypatch.setattr(backup_routes, "free_space_gb", space_sequence)
    monkeypatch.setattr(backup_routes, "extract_image_metadata", lambda _p: {})

    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "a.jpg").write_bytes(b"aaa")
    (mount / "b.jpg").write_bytes(b"bbb")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("espacoloop")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        imagens = db.session.query(GalleryImage).filter_by(user_id=user.id).all()
        assert len(imagens) == 1
        assert imagens[0].filename == "a.jpg"

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 1


def test_usb_task_rollback_unlinks_pending(app, tmp_path, monkeypatch):
    """Falha fora do ciclo interno faz rollback e remove as cópias pendentes."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: 0.0)

    calls = {"n": 0}

    def space_then_fail(_p):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("disco desapareceu")
        return 100.0

    monkeypatch.setattr(backup_routes, "free_space_gb", space_then_fail)
    monkeypatch.setattr(backup_routes, "extract_image_metadata", lambda _p: {})

    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "a.jpg").write_bytes(b"aaa")
    (mount / "b.jpg").write_bytes(b"bbb")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("rollback")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        # Rollback: nenhuma linha confirmada
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 0
        # A cópia pendente em uploads foi removida
        assert list(uploads.iterdir()) == []

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Falha interna" in status["last_result"]


def test_usb_task_erro_por_ficheiro_com_unlink_bloqueado(app, tmp_path, monkeypatch):
    """Falha ao processar um ficheiro cujo destino não pode ser removido não aborta."""
    _patch_usb_env(monkeypatch, tmp_path)

    class _DestinoInunlinkavel:
        """Simula um destino cujas remoções lançam OSError (ex.: permissões)."""

        name = "foto.jpg"
        stem = "foto"

        def __str__(self) -> str:
            return "foto.jpg"

        def unlink(self, missing_ok: bool = False) -> None:
            raise OSError("unlink bloqueado")

    monkeypatch.setattr(
        backup_routes, "unique_destination_path", lambda _d, _f: _DestinoInunlinkavel()
    )

    def _copy_fails(_src, _dest):
        raise RuntimeError("cópia simulada falhou")

    monkeypatch.setattr(backup_routes, "_copy_and_fsync", _copy_fails)

    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "foto.jpg").write_bytes(b"x")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("unlinkfail")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    # O erro por ficheiro é registado e tolerado; a tarefa conclui sem imagens.
    with app.app_context():
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 0
        status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
    assert status["last_count"] == 0


def test_usb_task_rollback_limpeza_com_unlink_bloqueado(app, tmp_path, monkeypatch):
    """Falha após lote pendente: a limpeza dos destinos também falha, mas é tolerada."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: 0.0)

    calls = {"n": 0}

    def space_then_fail(_p):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("disco desapareceu")
        return 100.0

    monkeypatch.setattr(backup_routes, "free_space_gb", space_then_fail)
    monkeypatch.setattr(backup_routes, "extract_image_metadata", lambda _p: {})

    class _DestinoInunlinkavel:
        """Destino simulado cuja remoção lança OSError (ex.: permissões)."""

        name = "a.jpg"
        stem = "a"

        def __str__(self) -> str:
            return "a.jpg"

        def unlink(self, missing_ok: bool = False) -> None:
            raise OSError("unlink bloqueado")

    monkeypatch.setattr(
        backup_routes, "unique_destination_path", lambda _d, _f: _DestinoInunlinkavel()
    )
    # A cópia "simulada" devolve o mesmo hash/tamanho do stream de origem para
    # passar na verificação de integridade antes do commit do lote.
    monkeypatch.setattr(backup_routes, "_hash_stream", lambda _p: ("deadbeef", 3))
    monkeypatch.setattr(backup_routes, "_copy_and_fsync", lambda _s, _d: ("deadbeef", 3))

    mount = tmp_path / "seestar"
    mount.mkdir()
    (mount / "a.jpg").write_bytes(b"aaa")
    (mount / "b.jpg").write_bytes(b"bbb")
    monkeypatch.setattr(backup_routes, "detect_seestar_usb", lambda: (str(mount), False))

    user = _create_user("rollbackunlink")
    run_seestar_usb_task(app.app_context(), user_id=user.id)

    with app.app_context():
        # Rollback: nenhuma linha confirmada mesmo com a limpeza a falhar
        assert db.session.query(GalleryImage).filter_by(user_id=user.id).count() == 0

    status = BackgroundJobService.get_status(SEESTAR_USB_JOB_KEY, default_result="x")
    assert status["status"] == "failed"
    assert "Falha interna" in status["last_result"]


def test_wifi_task_space_check_after_transfer(app, tmp_path, monkeypatch):
    """A reverificação de espaço após a transferência interrompe o ciclo."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(backup_routes, "get_gallery_upload_dir", lambda: uploads)
    monkeypatch.setattr(backup_routes, "get_min_free_gb", lambda: 10.0)
    calls = {"n": 0}

    def space_sequence(_p):
        calls["n"] += 1
        # 1ª: verificação inicial (ok); 2ª: pós-transferência (sem espaço)
        return 100.0 if calls["n"] == 1 else 1.0

    monkeypatch.setattr(backup_routes, "free_space_gb", space_sequence)
    monkeypatch.setattr(
        backup_routes,
        "get_runtime_config",
        lambda key, default="": {"SEESTAR_HOST": "10.0.0.5", "SEESTAR_KEY_PATH": ""}.get(
            key, default
        ),
    )
    monkeypatch.setattr(backup_routes, "SeestarWifiClient", _FakeWifiClient)
    _FakeWifiClient.last_instance = None
    _FakeWifiClient.remote_files = [
        {"name": "um.jpg", "remote_path": "/photos/um.jpg"},
        {"name": "dois.jpg", "remote_path": "/photos/dois.jpg"},
    ]
    _FakeWifiClient.list_error = None
    _FakeWifiClient.download_error = None
    _FakeWifiClient.list_calls = 0

    ingest_calls = []
    monkeypatch.setattr(
        backup_routes,
        "ingest_seestar_folder",
        lambda staging, **kwargs: (ingest_calls.append(staging), 1)[1],
    )
    monkeypatch.setattr(backup_routes, "schedule_auto_solve", lambda app_obj, ids: None)

    run_seestar_wifi_task(app.app_context(), user_id=1)

    # Apenas um ficheiro foi transferido antes da interrupção
    client = _FakeWifiClient.last_instance
    assert client is not None
    assert len(client.downloads) == 1
    assert len(ingest_calls) == 1

    with app.app_context():
        status = BackgroundJobService.get_status(SEESTAR_WIFI_JOB_KEY, default_result="x")
    assert status["status"] == "completed"
