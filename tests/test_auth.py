# SPDX-License-Identifier: GPL-2.0-only
from app import db
from app.models import User


def test_register_success(client, app):
    """Testa o registo bem-sucedido de um novo utilizador."""
    response = client.post(
        "/auth/register",
        data={
            "username": "astronomo_novo",
            "email": "astronomo@example.com",
            "password": "segredo_forte_123",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    with app.app_context():
        user = User.query.filter_by(username="astronomo_novo").first()
        assert user is not None
        assert user.check_password("segredo_forte_123")


def test_register_validation_errors(client, app):
    """Testa validações de registo: campos em falta, email inválido e duplicados."""
    # 1. Campos vazios
    resp = client.post(
        "/auth/register", data={"username": "", "email": "", "password": ""}, follow_redirects=True
    )
    assert b"Todos os campos" in resp.data

    # 2. Email inválido
    resp = client.post(
        "/auth/register",
        data={"username": "user1", "email": "email_invalido", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"invalido" in resp.data or b"inv\xc3\xa1lido" in resp.data

    # 3. Criar utilizador base
    with app.app_context():
        u = User(username="existente", email="existente@example.com")
        u.set_password("AstroSegura123")
        db.session.add(u)
        db.session.commit()

    # 4. Username duplicado
    resp = client.post(
        "/auth/register",
        data={"username": "existente", "email": "outro@example.com", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"em uso" in resp.data

    # 5. Email duplicado
    resp = client.post(
        "/auth/register",
        data={"username": "outro", "email": "existente@example.com", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"registado" in resp.data or b"registrado" in resp.data


def test_login_and_logout(client, app):
    """Testa login com credenciais certas, erradas e logout."""
    with app.app_context():
        u = User(username="observador", email="obs@example.com")
        u.set_password("ceu_estrelado")
        db.session.add(u)
        db.session.commit()

    # Login com palavra-passe incorreta
    resp = client.post(
        "/auth/login", data={"username": "observador", "password": "errada"}, follow_redirects=True
    )
    assert b"invalidos" in resp.data or b"inv\xc3\xa1lidos" in resp.data

    # Login com sucesso
    resp = client.post(
        "/auth/login",
        data={"username": "observador", "password": "ceu_estrelado"},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # Logout
    resp = client.get("/auth/logout", follow_redirects=True)
    assert resp.status_code == 200
    assert "login" in resp.request.path or b"Iniciar" in resp.data


def test_login_lembrar_me_autentica_sessao_nova(client, app):
    """O checkbox 'Lembrar-me' cria cookie de remember e reautentica sessões novas.

    Sem o checkbox não é criado nenhum cookie de remember; com ele, uma
    sessão sem cookie (browser novo) é reautenticada a partir do remember.
    """
    _criar_user(app, username="lembrar_user")

    # Login sem 'Lembrar-me': não deve criar cookie de remember.
    resp = client.post(
        "/auth/login",
        data={"username": "lembrar_user", "password": "ceu_estrelado"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert client.get_cookie("remember_token") is None
    client.get("/auth/logout")

    # Login com 'Lembrar-me': cookie de remember criado.
    resp = client.post(
        "/auth/login",
        data={"username": "lembrar_user", "password": "ceu_estrelado", "remember": "1"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert client.get_cookie("remember_token") is not None

    # Browser novo (sessão apagada): a página protegida reautentica via remember.
    client.delete_cookie("session")
    resp = client.get("/", follow_redirects=True)
    assert resp.status_code == 200
    assert b"/auth/logout" in resp.data  # dashboard autenticado, não o login


# ---------------------------------------------------------------------------
# Ramos defensivos e de fronteira de app/auth/routes.py
# ---------------------------------------------------------------------------


def _criar_user(app, username="auth_user", password="ceu_estrelado"):
    from app import db
    from app.models import User

    with app.app_context():
        u = User(username=username, email=f"{username}@example.com")
        u.set_password(password)
        db.session.add(u)
        db.session.commit()


def test_is_safe_url_valida_esquemas_e_dominio(app):
    """is_safe_url exige http/https, netloc presente e o mesmo domínio."""
    from app.auth.routes import is_safe_url

    with app.test_request_context("/"):
        # Mesmo domínio (host_url é http://localhost/).
        assert is_safe_url("http://localhost/next") is True
        assert is_safe_url("https://localhost/next") is True
        # Esquemas não permitidos.
        assert is_safe_url("javascript:alert(1)") is False
        assert is_safe_url("file:///etc/passwd") is False
        # Sem netloc (caminho relativo ou esquema sem anfitrião).
        assert is_safe_url("/next") is False
        assert is_safe_url("http://") is False
        assert is_safe_url("//evil.com/x") is False
        # Domínio diferente.
        assert is_safe_url("http://evil.com/x") is False


def test_login_ja_autenticado_redireciona_para_dashboard(client, app):
    """Um utilizador autenticado que abre /login é redirecionado para o dashboard."""
    _criar_user(app)
    client.post("/auth/login", data={"username": "auth_user", "password": "ceu_estrelado"})
    resp = client.get("/auth/login", follow_redirects=False)
    assert resp.status_code == 302
    # O dashboard está mapeado na raiz ("/").
    assert resp.headers["Location"] == "/"


def test_register_ja_autenticado_redireciona_para_dashboard(client, app):
    """Um utilizador autenticado que abre /register é redirecionado para o dashboard."""
    _criar_user(app)
    client.post("/auth/login", data={"username": "auth_user", "password": "ceu_estrelado"})
    resp = client.get("/auth/register", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/"


def test_login_limite_por_ip_devolve_429(client, app):
    """O limite global por IP bloqueia com 429 e cabeçalho Retry-After."""
    app.config["AUTH_RATE_LIMIT_LOGIN"] = 1  # limite IP = 1 * 3 = 3 tentativas
    # Cada pedido usa um username diferente para o limite por-utilizador não
    # interferir; o limite IP conta todos os pedidos da mesma origem.
    for i in range(3):
        client.post("/auth/login", data={"username": f"user_ip_{i}", "password": "errada"})
    resp = client.post("/auth/login", data={"username": "user_ip_3", "password": "errada"})
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    assert (
        "Demasiadas tentativas" in resp.data.decode("utf-8", errors="replace")
        or b"Demasiadas" in resp.data
    )


def test_login_next_inseguro_redireciona_para_dashboard(client, app):
    """Um ``next`` de outro domínio é ignorado após login bem-sucedido."""
    _criar_user(app)
    resp = client.post(
        "/auth/login?next=http://evil.com/phish",
        data={"username": "auth_user", "password": "ceu_estrelado"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert "evil.com" not in resp.headers["Location"]


def test_login_next_seguro_e_respeitado(client, app):
    """Um ``next`` absoluto do mesmo domínio é usado após login bem-sucedido."""
    _criar_user(app)
    resp = client.post(
        "/auth/login?next=http://localhost/observations",
        data={"username": "auth_user", "password": "ceu_estrelado"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/observations")


def test_register_limite_devolve_429(client, app):
    """O limite de registos por IP bloqueia com 429 e Retry-After."""
    app.config["AUTH_RATE_LIMIT_REGISTER"] = 1
    dados = {
        "username": "reg_limite",
        "email": "reg_limite@example.com",
        "password": "AstroSegura123",
    }
    client.post("/auth/register", data=dados)
    resp = client.post("/auth/register", data=dados)
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    assert b"Demasiadas" in resp.data


def test_register_username_invalido_formato(client, app):
    """Username demasiado curto ou com caracteres inválidos é rejeitado."""
    resp = client.post(
        "/auth/register",
        data={"username": "ab", "email": "curto@example.com", "password": "AstroSegura123"},
        follow_redirects=True,
    )
    assert b"Nome de utilizador inv\xc3\xa1lido" in resp.data or b"inv\xc3\xa1lido" in resp.data

    resp = client.post(
        "/auth/register",
        data={
            "username": "user name!",
            "email": "espacos@example.com",
            "password": "AstroSegura123",
        },
        follow_redirects=True,
    )
    assert b"Nome de utilizador inv\xc3\xa1lido" in resp.data or b"inv\xc3\xa1lido" in resp.data


def test_login_limite_por_utilizador_devolve_429(client, app):
    """O limite por (IP, utilizador) bloqueia repetições com o mesmo username."""
    app.config["AUTH_RATE_LIMIT_LOGIN"] = 1  # por-utilizador = 1; por-IP = 3
    client.post("/auth/login", data={"username": "rep_user", "password": "errada"})
    resp = client.post("/auth/login", data={"username": "rep_user", "password": "errada"})
    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    assert b"Demasiadas" in resp.data


def test_register_palavra_passe_fraca_devolve_erros(client, app):
    """Uma palavra-passe fraca devolve os erros da política sem criar conta."""
    resp = client.post(
        "/auth/register",
        data={"username": "valido_user", "email": "valido@example.com", "password": "12345"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"palavra-passe" in resp.data
    from app.models import User

    with app.app_context():
        assert User.query.filter_by(username="valido_user").first() is None
