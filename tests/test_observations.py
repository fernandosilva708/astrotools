# SPDX-License-Identifier: GPL-2.0-only
from unittest.mock import patch

import pytest

from app import db
from app.models import GalleryImage, Observation, User
from app.timezone_utils import utc_now_naive


@pytest.fixture(autouse=True)
def _sem_meteorologia_externa():
    """Evita pedidos de rede à API Archive nos testes deste módulo.

    A secção meteorológica dos detalhes é testada em
    ``tests/test_observation_weather.py`` com a API simulada.
    """
    with patch("app.observations.routes.fetch_observation_weather", return_value=None):
        yield


def create_user(app, username, email):
    with app.app_context():
        u = User(username=username, email=email)
        u.set_password("pass123")
        db.session.add(u)
        db.session.commit()
        return u.id


def test_observation_add_and_list(client, app):
    """Testa a criação e listagem de observações no diário de bordo."""
    u_id = create_user(app, "observador1", "obs1@example.com")
    client.post("/auth/login", data={"username": "observador1", "password": "pass123"})

    resp = client.post(
        "/observations/add",
        data={
            "target": "M31 Galaxia de Andromeda",
            "notes": "Noite limpa com boa transparencia.",
            "ra": "0.712",
            "dec": "41.269",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Andromeda" in resp.data

    with app.app_context():
        obs = Observation.query.filter_by(user_id=u_id).first()
        assert obs is not None
        assert obs.target == "M31 Galaxia de Andromeda"
        assert obs.ra == 0.712
        assert obs.dec == 41.269


def test_observation_index_paginacao(client, app):
    """O diário pagina por 25 observações com navegação Anterior/Próximo."""
    from datetime import datetime, timedelta

    u_id = create_user(app, "obs_pagina", "pag@example.com")
    client.post("/auth/login", data={"username": "obs_pagina", "password": "pass123"})

    base = datetime(2026, 12, 1, 22, 0, 0)
    with app.app_context():
        obs_list = [
            Observation(
                target=f"Alvo-{i}",
                observed_at=base - timedelta(minutes=i),
                user_id=u_id,
            )
            for i in range(26)
        ]
        db.session.add_all(obs_list)
        db.session.commit()

    # Página 1: 25 registos (Alvo-0 a Alvo-24) + controlos de paginação.
    resp = client.get("/observations/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert html.count("<tr>") >= 26  # 25 dados + cabeçalho
    assert "Alvo-0" in html
    assert "Alvo-25" not in html  # o mais antigo cai na página 2
    assert 'data-i18n="nav_next"' in html

    # Página 2: o registo remanescente.
    resp = client.get("/observations/?page=2")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Alvo-25" in html
    assert 'data-i18n="nav_prev"' in html


def test_observation_delete_security(client, app):
    """Testa se apenas o autor da observação consegue eliminá-la via POST."""
    u1_id = create_user(app, "autor_obs", "autor@example.com")
    create_user(app, "outro_obs", "outro@example.com")

    with app.app_context():
        obs = Observation(target="Jupiter", notes="Quatro luas galileanas visiveis.", user_id=u1_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    # Iniciar sessão com o utilizador 2 e tentar eliminar a observação do utilizador 1
    client.post("/auth/login", data={"username": "outro_obs", "password": "pass123"})
    resp = client.post(f"/observations/delete/{obs_id}")
    assert resp.status_code == 403

    with app.app_context():
        assert db.session.get(Observation, obs_id) is not None

    # Iniciar sessão com o autor legítimo e eliminar
    client.get("/auth/logout")
    client.post("/auth/login", data={"username": "autor_obs", "password": "pass123"})
    resp = client.post(f"/observations/delete/{obs_id}", follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        assert db.session.get(Observation, obs_id) is None


def test_observation_delete_regista_auditoria(client, app):
    """A eliminação de uma observação emite um registo de auditoria."""
    u_id = create_user(app, "audit_obs", "audit_obs@example.com")
    with app.app_context():
        obs = Observation(target="M42", notes="Teste auditoria", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "audit_obs", "password": "pass123"})
    with patch("app.utils.audit_logger.info") as mock_audit:
        resp = client.post(f"/observations/delete/{obs_id}", follow_redirects=True)
    assert resp.status_code == 200
    mock_audit.assert_called_once()
    extra = mock_audit.call_args.kwargs["extra"]["audit"]
    assert extra["action"] == "observation_delete"
    assert extra["actor"] == "audit_obs"


def test_observation_details_pagina_completa(client, app):
    """A página de detalhes mostra os metadados e as imagens associadas."""
    u_id = create_user(app, "detalhes_obs", "detalhes@example.com")
    with app.app_context():
        obs = Observation(
            target="M42",
            notes="Nebulosa de Orion com boa transparência.",
            ra=83.8221,
            dec=-5.3911,
            user_id=u_id,
        )
        db.session.add(obs)
        db.session.commit()
        db.session.add(
            GalleryImage(
                filename="orion.fits",
                filepath="uploads/orion.fits",
                title="M42 Light",
                user_id=u_id,
                observation_id=obs.id,
            )
        )
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "detalhes_obs", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Metadados visíveis.
    assert "M42" in body
    assert "Nebulosa de Orion" in body
    assert "83.8221" in body
    # A imagem associada aparece com link para a ficha da galeria.
    assert "M42 Light" in body
    assert "/gallery/details/" in body
    # O alvo no cabeçalho liga às efemérides do objecto (ciclo 32).
    assert "/ephemeris/?target=M42" in body


def test_observation_details_sem_imagens(client, app):
    """Uma observação sem imagens mostra a mensagem "sem imagens associadas"."""
    u_id = create_user(app, "sem_img_obs", "semimg@example.com")
    with app.app_context():
        obs = Observation(target="Vénus", notes="Fase gibosa.", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "sem_img_obs", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Vénus" in body
    # A mensagem de "sem imagens" é renderizada (chave i18n com fallback PT).
    assert "obs_detail_no_images" in body


def test_observation_details_acesso_negado(client, app):
    """A página de detalhes de outra pessoa devolve 403."""
    u1_id = create_user(app, "proprio_det", "proprio@example.com")
    create_user(app, "estranho_det", "estranho@example.com")
    with app.app_context():
        obs = Observation(target="Saturno", user_id=u1_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "estranho_det", "password": "pass123"})
    resp = client.get(f"/observations/details/{obs_id}")
    assert resp.status_code == 403


def test_observation_details_inexistente_404(client, app):
    """Um id inexistente devolve 404."""
    create_user(app, "det404_obs", "det404@example.com")
    client.post("/auth/login", data={"username": "det404_obs", "password": "pass123"})
    resp = client.get("/observations/details/999999")
    assert resp.status_code == 404


def test_observation_index_tem_botao_detalhes(client, app):
    """A lista do diário liga cada registo à sua página de detalhes."""
    u_id = create_user(app, "idx_det_obs", "idxdet@example.com")
    with app.app_context():
        obs = Observation(target="M13", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "idx_det_obs", "password": "pass123"})
    resp = client.get("/observations/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert f"/observations/details/{obs_id}" in body


def test_observation_export_csv(client, app):
    """A exportação CSV devolve apenas as observações do utilizador autenticado."""
    u1_id = create_user(app, "autor_csv", "autor_csv@example.com")
    u2_id = create_user(app, "outro_csv", "outro_csv@example.com")

    with app.app_context():
        obs = Observation(
            target="M42 Névoa de Órion",
            notes="Boa transparencia.",
            ra=5.588,
            dec=-5.391,
            user_id=u1_id,
        )
        db.session.add(obs)
        # Observação de outro utilizador não deve aparecer no CSV
        obs_other = Observation(target="Saturno", notes="Outro utilizador.", user_id=u2_id)
        db.session.add(obs_other)
        db.session.commit()

    client.post("/auth/login", data={"username": "autor_csv", "password": "pass123"})
    resp = client.get("/observations/export.csv")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert "attachment" in resp.headers.get("Content-Disposition", "")

    content = resp.data.decode("utf-8")
    assert "M42" in content
    assert "Saturno" not in content
    assert "5.588" in content


def test_observation_export_csv_requires_login(client, app):
    """Sem sessão, a exportação redirecciona para o início de sessão."""
    resp = client.get("/observations/export.csv", follow_redirects=False)
    assert resp.status_code in (302, 401)


def test_observation_export_csv_conta_imagens(client, app):
    """A coluna 'Imagens' do CSV reflete o número de imagens associadas.

    A contagem passou de ``obs.images.count()`` (uma consulta por linha, N+1)
    para uma única consulta agrupada; o teste confirma que os totais continuam
    correctos, incluindo observações sem imagens (0).
    """
    u_id = create_user(app, "autor_img", "autor_img@example.com")

    with app.app_context():
        obs_com = Observation(target="M31", notes="Com imagens.", user_id=u_id)
        obs_sem = Observation(target="Vénus", notes="Sem imagens.", user_id=u_id)
        db.session.add_all([obs_com, obs_sem])
        db.session.commit()
        db.session.add_all(
            [
                GalleryImage(
                    filename="a.fits",
                    filepath="uploads/a.fits",
                    user_id=u_id,
                    observation_id=obs_com.id,
                ),
                GalleryImage(
                    filename="b.fits",
                    filepath="uploads/b.fits",
                    user_id=u_id,
                    observation_id=obs_com.id,
                ),
            ]
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "autor_img", "password": "pass123"})
    resp = client.get("/observations/export.csv")
    assert resp.status_code == 200
    rows = resp.data.decode("utf-8").strip().splitlines()
    # Cabeçalho + 2 observações; a última coluna é o número de imagens.
    assert len(rows) == 3
    assert rows[0].endswith("Imagens")
    contagens = sorted(row.rsplit(",", 1)[-1] for row in rows[1:])
    assert contagens == ["0", "2"]


def test_safe_float_valores_invalidos():
    """Valores não numéricos devolvem None em vez de rebentar."""
    from app.observations.routes import safe_float

    assert safe_float("banana") is None
    assert safe_float([]) is None  # TypeError capturado
    assert safe_float("") is None
    assert safe_float(None) is None
    assert safe_float("12.5") == 12.5


def test_observation_add_alvo_vazio_redireciona(client, app):
    """Sem alvo, o formulário não é gravado e volta ao editor com aviso."""
    u_id = create_user(app, "alvo_user", "alvo@example.com")
    client.post("/auth/login", data={"username": "alvo_user", "password": "pass123"})

    resp = client.post(
        "/observations/add",
        data={"target": "   ", "notes": "sem alvo"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "O nome do alvo é obrigatório." in resp.get_data(as_text=True)
    with app.app_context():
        assert Observation.query.filter_by(user_id=u_id).count() == 0


def test_observation_add_erro_de_gravacao_devolve_aviso(client, app):
    """Uma falha na gravação faz rollback e mostra o aviso de erro."""
    from unittest.mock import patch

    u_id = create_user(app, "erro_user", "erro@example.com")
    client.post("/auth/login", data={"username": "erro_user", "password": "pass123"})

    with patch(
        "app.observations.routes.local_input_to_utc_naive",
        side_effect=ValueError("data inválida"),
    ):
        resp = client.post(
            "/observations/add",
            data={"target": "M42", "observed_at": "2026-12-25T22:00"},
        )
    # Sem redirect: o formulário é reaberto com o flash de erro.
    assert resp.status_code == 200
    assert "Não foi possível guardar a observação." in resp.get_data(as_text=True)
    with app.app_context():
        assert Observation.query.filter_by(user_id=u_id).count() == 0


def test_observation_add_from_image_preenche_ra_dec(client, app):
    """O pré-preenchimento a partir de uma imagem inclui RA/Dec quando existem."""
    from app.models import GalleryImage

    u_id = create_user(app, "prefill_user", "prefill@example.com")
    client.post("/auth/login", data={"username": "prefill_user", "password": "pass123"})

    with app.app_context():
        image = GalleryImage(
            filename="M42_light.fits",
            filepath="/tmp/M42_light.fits",
            user_id=u_id,
            target_name="M42",
            ra=10.1234,
            dec=-5.6789,
        )
        db.session.add(image)
        db.session.commit()
        image_id = image.id

    resp = client.get(f"/observations/add?from_image={image_id}")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'value="10.1234"' in body
    assert 'value="-5.6789"' in body


def test_observation_add_preenche_alvo_do_planeador(client, app):
    """O parâmetro ?target= (enviado pelo botão "Registar" do planeador) pré-preenche o alvo."""
    create_user(app, "planner_target", "planner_target@example.com")
    client.post("/auth/login", data={"username": "planner_target", "password": "pass123"})

    resp = client.get("/observations/add?target=M42")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # O campo alvo recebe o valor pesquisado no planeador.
    assert 'name="target" value="M42"' in body


def test_observation_add_preenche_coordenadas_do_planeador(client, app):
    """Os parâmetros ?ra=/?dec= (graus decimais do planeador) pré-preenchem as coordenadas."""
    create_user(app, "planner_coords", "planner_coords@example.com")
    client.post("/auth/login", data={"username": "planner_coords", "password": "pass123"})

    resp = client.get("/observations/add?target=M42&ra=83.8221&dec=-5.3911")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert 'name="ra" value="83.8221"' in body
    assert 'name="dec" value="-5.3911"' in body


def test_observation_add_coordenada_invalida_nao_pre_preenche(client, app):
    """Uma coordenada de query não numérica é ignorada (não polui o campo numérico)."""
    create_user(app, "planner_badcoord", "planner_badcoord@example.com")
    client.post("/auth/login", data={"username": "planner_badcoord", "password": "pass123"})

    resp = client.get("/observations/add?target=M42&ra=banana&dec=abc")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    # Sem valor inválido refletido nos campos numéricos.
    assert 'name="ra" value="banana"' not in body
    assert 'name="dec" value="abc"' not in body


def test_observation_add_lista_imagens_disponiveis_render(client, app):
    """A lista de seleção de imagens renderiza id/título/ficheiro via named tuples.

    A rota consulta apenas ``id``/``title``/``filename`` (não carrega
    ``description``); este teste garante que o template continua a receber
    linhas com esses atributos e exclui imagens já associadas.
    """
    from app.models import GalleryImage

    u_id = create_user(app, "imgs_user", "imgs@example.com")
    client.post("/auth/login", data={"username": "imgs_user", "password": "pass123"})

    with app.app_context():
        livre = GalleryImage(
            filename="livre.fits", filepath="uploads/livre.fits", title="Nebulosa", user_id=u_id
        )
        associada = GalleryImage(
            filename="usada.fits", filepath="uploads/usada.fits", title="Já usada", user_id=u_id
        )
        db.session.add_all([livre, associada])
        db.session.commit()
        livre_id, associada_id = livre.id, associada.id
        obs = Observation(target="M31", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        associada.observation_id = obs.id
        db.session.commit()

    resp = client.get("/observations/add")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert f'name="image_ids" value="{livre_id}"' in body
    assert "Nebulosa" in body
    # Imagem já associada não volta a aparecer na lista de disponíveis.
    assert f'name="image_ids" value="{associada_id}"' not in body


def test_observation_index_coluna_imagens_liga_a_galeria(client, app):
    """A coluna 'Imagens' do diário mostra a contagem e liga à galeria filtrada."""
    u_id = create_user(app, "diag_user", "diag_user@example.com")
    with app.app_context():
        obs_com = Observation(target="M31", notes="Com imagens.", user_id=u_id)
        obs_sem = Observation(target="Vénus", notes="Sem imagens.", user_id=u_id)
        db.session.add_all([obs_com, obs_sem])
        db.session.commit()
        db.session.add_all(
            [
                GalleryImage(
                    filename="a.fits",
                    filepath="uploads/a.fits",
                    user_id=u_id,
                    observation_id=obs_com.id,
                ),
                GalleryImage(
                    filename="b.fits",
                    filepath="uploads/b.fits",
                    user_id=u_id,
                    observation_id=obs_com.id,
                ),
            ]
        )
        db.session.commit()
        obs_com_id = obs_com.id

    client.post("/auth/login", data={"username": "diag_user", "password": "pass123"})
    resp = client.get("/observations/")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert 'data-i18n="obs_images_col"' in body
    # Contagem 2 com link para a galeria filtrada pela observação.
    assert f'href="/gallery/?obs={obs_com_id}"' in body
    # Observação sem imagens mostra traço, sem link.
    assert "Vénus" in body


def test_gallery_index_filtro_por_observacao(client, app):
    """O parâmetro ?obs=<id> restringe a galeria às imagens dessa observação."""
    u_id = create_user(app, "galfilt_user", "galfilt_user@example.com")
    outro_id = create_user(app, "galfilt_outro", "galfilt_outro@example.com")
    with app.app_context():
        obs = Observation(target="M42", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
        db.session.add_all(
            [
                GalleryImage(
                    filename="minha.fits",
                    filepath="uploads/minha.fits",
                    user_id=u_id,
                    observation_id=obs_id,
                ),
                GalleryImage(
                    filename="sem_obs.fits",
                    filepath="uploads/sem_obs.fits",
                    user_id=u_id,
                ),
                GalleryImage(
                    filename="de_outro.fits",
                    filepath="uploads/de_outro.fits",
                    user_id=outro_id,
                    observation_id=obs_id,  # observação de outro utilizador
                ),
            ]
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "galfilt_user", "password": "pass123"})
    resp = client.get(f"/gallery/?obs={obs_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "minha.fits" in body
    assert "sem_obs.fits" not in body
    # A imagem de outro utilizador nunca aparece, mesmo com a mesma obs_id.
    assert "de_outro.fits" not in body

    # Indicador do filtro ativo: mostra a observação e link para limpar.
    assert 'data-i18n="gallery_obs_filter_active"' in body
    assert "M42" in body  # alvo da observação visível no indicador
    assert 'data-i18n="gallery_obs_filter_clear"' in body
    # O formulário de filtros preserva obs num input hidden.
    assert 'name="obs"' in body

    # obs inválido (não numérico) é ignorado: galeria completa.
    resp2 = client.get("/gallery/?obs=abc")
    assert resp2.status_code == 200
    assert "sem_obs.fits" in resp2.data.decode()
    # Sem filtro ativo, não há indicador.
    assert 'data-i18n="gallery_obs_filter_active"' not in resp2.data.decode()


def test_delete_observacao_liberta_imagens_sem_as_danar(client, app):
    """Eliminar uma observação com imagens associadas não as apaga nem rebenta.

    O FK ``gallery_images.observation_id`` não tem ``ondelete`` no esquema
    (NO ACTION), mas a única eliminação existente passa pelo ORM
    (``db.session.delete``), onde o SQLAlchemy faz deassign do FK (SET NULL)
    antes do DELETE — mesmo com ``PRAGMA foreign_keys=ON``. Este teste fixa
    esse comportamento: as imagens sobrevivem com ``observation_id`` NULL e
    voltam a aparecer como "não associadas" na galeria.
    """
    u_id = create_user(app, "delobs_user", "delobs_user@example.com")
    with app.app_context():
        obs = Observation(target="M45", notes="Plêiades.", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        db.session.add(
            GalleryImage(
                filename="pleiades.fits",
                filepath="uploads/pleiades.fits",
                user_id=u_id,
                observation_id=obs.id,
            )
        )
        db.session.commit()
        obs_id = obs.id
        img = GalleryImage.query.filter_by(filename="pleiades.fits").first()
        assert img is not None
        img_id = img.id

    client.post("/auth/login", data={"username": "delobs_user", "password": "pass123"})
    resp = client.post(f"/observations/delete/{obs_id}", follow_redirects=True)
    assert resp.status_code == 200

    with app.app_context():
        assert db.session.get(Observation, obs_id) is None
        image = db.session.get(GalleryImage, img_id)
        assert image is not None  # a imagem sobrevive
        assert image.observation_id is None  # o link é libertado


def test_observation_index_target_liga_a_efemerides(client, app):
    """O alvo de cada observação liga às efemérides com o campo pré-preenchido."""
    u_id = create_user(app, "ephlink_user", "ephlink_user@example.com")
    with app.app_context():
        obs = Observation(target="M42", user_id=u_id)
        db.session.add(obs)
        db.session.commit()

    client.post("/auth/login", data={"username": "ephlink_user", "password": "pass123"})
    resp = client.get("/observations/")
    assert resp.status_code == 200
    assert 'href="/ephemeris/?target=M42"' in resp.data.decode()


def test_observation_index_pesquisa_por_alvo_e_notas(client, app):
    """?q= pesquisa por alvo ou notas (case-insensitive) e preserva na paginação."""
    u_id = create_user(app, "pesq_user", "pesq_user@example.com")
    with app.app_context():
        db.session.add_all(
            [
                Observation(target="M31", notes="Galáxia de Andrómeda.", user_id=u_id),
                Observation(target="M42", notes="Nebulosa de Órion.", user_id=u_id),
                Observation(target="Vénus", notes="Fase gibosa.", user_id=u_id),
            ]
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "pesq_user", "password": "pass123"})

    # Pesquisa por alvo (minúsculas também encontra maiúsculas).
    resp = client.get("/observations/?q=m31")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert "M31" in body
    assert "Nebulosa de Órion" not in body

    # Pesquisa por notas.
    resp2 = client.get("/observations/?q=gibosa")
    assert "Vénus" in resp2.data.decode()
    assert "M31" not in resp2.data.decode()

    # O valor pesquisado mantém-se no campo de pesquisa.
    assert 'value="gibosa"' in resp2.data.decode()

    # Pesquisa sem resultados mostra mensagem específica.
    resp3 = client.get("/observations/?q=naoexiste")
    assert resp3.status_code == 200
    assert 'data-i18n="obs_no_search_results"' in resp3.data.decode()

    # Sem pesquisa são listadas todas as observações (campo vazio).
    resp4 = client.get("/observations/")
    body4 = resp4.data.decode()
    assert "M31" in body4
    assert "Vénus" in body4
    assert 'value=""' in body4


def test_observation_edit_atualiza_campos(client, app):
    """A rota /observations/edit/<id> corrige alvo, notas, data e coordenadas."""
    u_id = create_user(app, "edit_user", "edit_user@example.com")
    with app.app_context():
        obs = Observation(target="M31", notes="Nota antiga.", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "edit_user", "password": "pass123"})

    # GET mostra o formulário pré-preenchido.
    resp = client.get(f"/observations/edit/{obs_id}")
    assert resp.status_code == 200
    body = resp.data.decode()
    assert 'value="M31"' in body
    assert "Nota antiga." in body
    assert 'data-i18n="obs_edit_title"' in body

    # POST corrige os campos.
    resp2 = client.post(
        f"/observations/edit/{obs_id}",
        data={
            "target": "NGC 7000",
            "notes": "Nota corrigida.",
            "observed_at": "2026-12-20T22:30",
            "ra": "315.3",
            "dec": "30.2",
        },
        follow_redirects=True,
    )
    assert resp2.status_code == 200
    with app.app_context():
        updated = db.session.get(Observation, obs_id)
        assert updated is not None
        assert updated.target == "NGC 7000"
        assert updated.notes == "Nota corrigida."
        assert updated.ra == 315.3
        assert updated.dec == 30.2


def test_observation_edit_alvo_vazio_redireciona(client, app):
    """Sem alvo o POST não guarda e volta ao formulário de edição."""
    u_id = create_user(app, "edit_user2", "edit_user2@example.com")
    with app.app_context():
        obs = Observation(target="M42", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "edit_user2", "password": "pass123"})
    resp = client.post(f"/observations/edit/{obs_id}", data={"target": "  "})
    assert resp.status_code == 302
    assert f"/observations/edit/{obs_id}" in resp.headers["Location"]
    with app.app_context():
        unchanged = db.session.get(Observation, obs_id)
        assert unchanged is not None
        assert unchanged.target == "M42"  # não foi alterado


def test_observation_edit_sem_permissao(client, app):
    """Editar uma observação de outro utilizador devolve 403."""
    u_id = create_user(app, "edit_owner", "edit_owner@example.com")
    create_user(app, "edit_intruder", "edit_intruder@example.com")
    with app.app_context():
        obs = Observation(target="Vénus", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "edit_intruder", "password": "pass123"})
    assert client.get(f"/observations/edit/{obs_id}").status_code == 403
    assert client.post(f"/observations/edit/{obs_id}", data={"target": "X"}).status_code == 403


def test_observation_edit_data_invalida_rollback(client, app):
    """Uma data em formato inválido activa o rollback e a flash de falha."""
    u_id = create_user(app, "edit_bad_date", "edit_bad_date@example.com")
    with app.app_context():
        obs = Observation(target="M13", observed_at=utc_now_naive(), user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id
        original_dt = obs.observed_at

    client.post("/auth/login", data={"username": "edit_bad_date", "password": "pass123"})
    resp = client.post(
        f"/observations/edit/{obs_id}",
        data={"target": "M13", "observed_at": "20/12/2026 22:30"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    with app.app_context():
        unchanged = db.session.get(Observation, obs_id)
        assert unchanged is not None
        # Nada foi gravado: a transacção foi revertida.
        assert unchanged.target == "M13"
        assert unchanged.observed_at == original_dt


def test_observation_index_botao_editar(client, app):
    """O diário mostra o botão 'Editar' em cada linha."""
    u_id = create_user(app, "edit_btn_user", "edit_btn_user@example.com")
    with app.app_context():
        obs = Observation(target="Jupiter", user_id=u_id)
        db.session.add(obs)
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "edit_btn_user", "password": "pass123"})
    resp = client.get("/observations/")
    assert resp.status_code == 200
    assert f'href="/observations/edit/{obs_id}"' in resp.data.decode()


def test_observation_export_csv_respeita_pesquisa(client, app):
    """A exportação CSV aplica o filtro de pesquisa activo (mesmo ilike do índice)."""
    u_id = create_user(app, "autor_filt", "autor_filt@example.com")
    with app.app_context():
        db.session.add_all(
            [
                Observation(target="M42", notes="Céu limpo.", user_id=u_id),
                Observation(target="Saturno", notes="Anéis visíveis.", user_id=u_id),
            ]
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "autor_filt", "password": "pass123"})
    resp = client.get("/observations/export.csv?q=M42")
    assert resp.status_code == 200
    content = resp.data.decode("utf-8")
    assert "M42" in content
    # A observação fora do filtro não é exportada.
    assert "Saturno" not in content

    # Sem filtro, volta ao histórico completo.
    resp_full = client.get("/observations/export.csv")
    content_full = resp_full.data.decode("utf-8")
    assert "M42" in content_full
    assert "Saturno" in content_full


def test_observation_export_button_passa_filtro(client, app):
    """O botão Exportar do índice transmite o filtro de pesquisa activo."""
    u_id = create_user(app, "autor_btn", "autor_btn@example.com")
    with app.app_context():
        db.session.add(Observation(target="M31", notes="Galáxia.", user_id=u_id))
        db.session.commit()

    client.post("/auth/login", data={"username": "autor_btn", "password": "pass123"})
    body = client.get("/observations/?q=M31").data.decode()
    assert "export.csv?q=M31" in body


def test_observation_add_sugere_alvos_anteriores(client, app):
    """O formulário de registo sugere os alvos já observados (datalist)."""
    from datetime import timedelta

    u_id = create_user(app, "sugestoes", "sugestoes@example.com")
    with app.app_context():
        agora = utc_now_naive()
        db.session.add_all(
            [
                Observation(target="M31", observed_at=agora - timedelta(days=2), user_id=u_id),
                Observation(target="M42", observed_at=agora - timedelta(days=1), user_id=u_id),
                # Duplicado: aparece uma única vez na lista de sugestões.
                Observation(target="M31", observed_at=agora, user_id=u_id),
                # Alvo vazio: nunca é sugerido.
                Observation(target="   ", observed_at=agora, user_id=u_id),
            ]
        )
        db.session.commit()

    client.post("/auth/login", data={"username": "sugestoes", "password": "pass123"})
    body = client.get("/observations/add").data.decode("utf-8")
    assert 'list="obs-target-suggestions"' in body
    assert 'id="obs-target-suggestions"' in body
    # Os alvos distintos aparecem como opções do datalist.
    assert '<option value="M31"></option>' in body
    assert '<option value="M42"></option>' in body
    # O alvo vazio não é sugerido.
    assert '<option value="   "></option>' not in body


def test_observation_add_sugestoes_limitadas_e_por_utilizador(client, app):
    """As sugestões limitam-se ao utilizador actual e respeitam o limite."""
    u_id = create_user(app, "sug_limite", "sug_limite@example.com")
    outro_id = create_user(app, "sug_outro", "sug_outro@example.com")
    with app.app_context():
        agora = utc_now_naive()
        # 25 alvos distintos para o utilizador actual + 1 para outro.
        db.session.add_all(
            [Observation(target=f"Alvo{i:02d}", observed_at=agora, user_id=u_id) for i in range(25)]
        )
        db.session.add(Observation(target="AlvoDeOutro", observed_at=agora, user_id=outro_id))
        db.session.commit()

    client.post("/auth/login", data={"username": "sug_limite", "password": "pass123"})
    body = client.get("/observations/add").data.decode("utf-8")
    # Limite de 20 sugestões: os 5 alvos mais recentes não chegam a aparecer
    # (ordenados por data mais recente; todos têm a mesma data, logo o
    # desempate é alfabético ascendente — os primeiros 20 são Alvo00..Alvo19).
    assert body.count('<option value="Alvo') == 20
    assert '<option value="Alvo20"></option>' not in body
    # As observações de outro utilizador nunca são sugeridas.
    assert "AlvoDeOutro" not in body


def test_observation_edit_sugere_alvos_anteriores(client, app):
    """O formulário de edição também sugere os alvos já observados."""
    u_id = create_user(app, "sug_edit", "sug_edit@example.com")
    with app.app_context():
        obs = Observation(target="M45", user_id=u_id)
        db.session.add(obs)
        db.session.add(Observation(target="M13", user_id=u_id))
        db.session.commit()
        obs_id = obs.id

    client.post("/auth/login", data={"username": "sug_edit", "password": "pass123"})
    body = client.get(f"/observations/edit/{obs_id}").data.decode("utf-8")
    assert 'list="obs-target-suggestions"' in body
    assert '<option value="M13"></option>' in body
    assert '<option value="M45"></option>' in body
