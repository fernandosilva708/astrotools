# SPDX-License-Identifier: GPL-2.0-only
"""Testes da consistência disco↔BD da galeria (página /gallery/consistency).

Cobre ``check_gallery_consistency`` (relatório de ficheiros não registados e
registos sem ficheiro) e as rotas admin de consulta/registo. O registo reusa
``register_existing_images`` (deduplicação sha256 já testada em
``test_register_gallery.py``).
"""

from app import db
from app.gallery.register import check_gallery_consistency
from app.models import GalleryImage, User


def _create_user(username: str, *, is_admin: bool = False, password: str = "password123") -> User:
    user = User(username=username, email=f"{username}@example.com", is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, username: str, password: str = "password123"):
    return client.post("/auth/login", data={"username": username, "password": password})


def _make_record(app, tmp_path, name: str, *, write_file: bool = True) -> GalleryImage:
    """Cria um registo de galeria; por omissão escreve também o ficheiro."""
    ficheiro = tmp_path / name
    if write_file:
        ficheiro.write_bytes(b"DADOS")
    image = GalleryImage(
        filename=name,
        filepath=str(ficheiro),
        user_id=1,
        upload_status="pending",
    )
    db.session.add(image)
    db.session.commit()
    return image


# ---------------------------------------------------------------------------
# Unidade: check_gallery_consistency
# ---------------------------------------------------------------------------
def test_consistency_deteta_nao_registados_e_em_falta(app, tmp_path):
    with app.app_context():
        _create_user("cons_user")
        # Ficheiro no disco sem registo.
        (tmp_path / "orfao.fit").write_bytes(b"AAA")
        # Registo sem ficheiro no disco.
        _make_record(app, tmp_path, "perdido.fit", write_file=False)
        # Par perfeito: ficheiro + registo.
        _make_record(app, tmp_path, "ok.fit")

        report = check_gallery_consistency(folder=tmp_path)

    assert report["files_on_disk"] == 2  # orfao.fit + ok.fit
    assert report["db_total"] == 2
    assert report["unregistered_total"] == 1
    assert [item["filename"] for item in report["unregistered"]] == ["orfao.fit"]
    assert report["missing_total"] == 1
    assert [item["filename"] for item in report["missing"]] == ["perdido.fit"]


def test_consistency_ignora_derivados_e_auxiliares(app, tmp_path):
    with app.app_context():
        _create_user("cons_deriv")
        thumbs = tmp_path / "thumbs"
        thumbs.mkdir()
        (thumbs / "2160.jpg").write_bytes(b"T")
        (tmp_path / "metadata.ini").write_text("[s]")
        (tmp_path / "escrita.part").write_bytes(b"P")

        report = check_gallery_consistency(folder=tmp_path)

    assert report["files_on_disk"] == 0
    assert report["unregistered_total"] == 0


def test_consistency_lista_truncada_totais_completos(app, tmp_path):
    """Com list_limit=2, só 2 itens são listados mas os totais contam todos."""
    with app.app_context():
        _create_user("cons_limite")
        for i in range(5):
            (tmp_path / f"novo_{i}.fit").write_bytes(bytes([i]))

        report = check_gallery_consistency(folder=tmp_path, list_limit=2)

    assert report["unregistered_total"] == 5
    assert len(report["unregistered"]) == 2
    assert report["list_limit"] == 2


def test_consistency_pasta_inexistente_falha(app, tmp_path):
    with app.app_context():
        import pytest

        with pytest.raises(FileNotFoundError):
            check_gallery_consistency(folder=tmp_path / "nao_existe")


# ---------------------------------------------------------------------------
# Rotas HTTP
# ---------------------------------------------------------------------------
def test_consistency_rota_acesso(client, app, tmp_path, monkeypatch):
    """Anónimo → 302; não-admin → 403; admin → 200 com o relatório."""
    monkeypatch.setattr("app.gallery.register.get_gallery_upload_dir", lambda: tmp_path)

    # Anónimo.
    assert client.get("/gallery/consistency").status_code == 302

    # Utilizador normal.
    _create_user("cons_plain")
    _login(client, "cons_plain")
    assert client.get("/gallery/consistency").status_code == 403
    client.get("/auth/logout")

    # Administrador.
    _create_user("cons_admin", is_admin=True)
    _login(client, "cons_admin")
    (tmp_path / "visivel.fit").write_bytes(b"V")
    resp = client.get("/gallery/consistency")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Consistência da Galeria" in html
    assert "visivel.fit" in html


def test_consistency_regista_ficheiros(client, app, tmp_path, monkeypatch):
    """POST explícito do admin regista os ficheiros não indexados."""
    monkeypatch.setattr("app.gallery.register.get_gallery_upload_dir", lambda: tmp_path)
    _create_user("cons_reg", is_admin=True)
    _login(client, "cons_reg")
    (tmp_path / "novo_a.fit").write_bytes(b"A")
    (tmp_path / "novo_b.jpg").write_bytes(b"B")

    with app.app_context():
        assert GalleryImage.query.count() == 0

    resp = client.post("/gallery/consistency/register", follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        imagens = GalleryImage.query.order_by(GalleryImage.filename).all()
        assert [i.filename for i in imagens] == ["novo_a.fit", "novo_b.jpg"]
        # Todos atribuídos ao admin que clicou o botão.
        assert all(i.user_id == 1 for i in imagens)
    # A flash de confirmação aparece na página de destino.
    assert "registada(s) na galeria" in resp.get_data(as_text=True)


def test_consistency_regista_rejeita_nao_admin(client, app, tmp_path, monkeypatch):
    monkeypatch.setattr("app.gallery.register.get_gallery_upload_dir", lambda: tmp_path)
    _create_user("cons_noadmin")
    _login(client, "cons_noadmin")
    (tmp_path / "x.fit").write_bytes(b"X")

    resp = client.post("/gallery/consistency/register")
    assert resp.status_code == 403
    with app.app_context():
        assert GalleryImage.query.count() == 0


def test_galeria_link_consistency_so_admin(client, app, tmp_path, monkeypatch):
    """O link de consistência na galeria só aparece para administradores."""
    monkeypatch.setattr("app.gallery.register.get_gallery_upload_dir", lambda: tmp_path)
    _create_user("link_plain")
    _login(client, "link_plain")
    html = client.get("/gallery/").get_data(as_text=True)
    assert "gallery.consistency" not in html
    assert "/gallery/consistency" not in html

    client.get("/auth/logout")
    _create_user("link_admin", is_admin=True)
    _login(client, "link_admin")
    html = client.get("/gallery/").get_data(as_text=True)
    assert "/gallery/consistency" in html


def test_consistency_repair_marca_apenas_verificados_no_backup(client, app, tmp_path, monkeypatch):
    """Só registos sem ficheiro e com backup confirmado passam a 'purged'."""
    monkeypatch.setattr("app.gallery.register.get_gallery_upload_dir", lambda: tmp_path)
    _create_user("cons_repair", is_admin=True)
    _login(client, "cons_repair")

    with app.app_context():
        backed_up = GalleryImage(
            filename="no_backup.fit",
            filepath=str(tmp_path / "no_backup.fit"),
            user_id=1,
            backup_status=True,
            remote_path="proton:AstroTools/gallery/no_backup.fit",
            upload_status="pending",
        )
        not_backed_up = GalleryImage(
            filename="sem_backup.fit",
            filepath=str(tmp_path / "sem_backup.fit"),
            user_id=1,
            backup_status=False,
            upload_status="pending",
        )
        db.session.add_all([backed_up, not_backed_up])
        db.session.commit()

    resp = client.post("/gallery/consistency/repair", follow_redirects=True)
    assert resp.status_code == 200
    with app.app_context():
        assert (
            GalleryImage.query.filter_by(filename="no_backup.fit").one().upload_status == "purged"
        )
        assert (
            GalleryImage.query.filter_by(filename="sem_backup.fit").one().upload_status == "pending"
        )
    assert "marcado(s) como no backup" in resp.get_data(as_text=True)


def test_consistency_repair_rejeita_nao_admin(client, app):
    _create_user("cons_repair_plain")
    _login(client, "cons_repair_plain")
    assert client.post("/gallery/consistency/repair").status_code == 403
