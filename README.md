# AstroTools 🔭🚀

**AstroTools** é uma plataforma web desenvolvida em Python com o framework Flask, concebida especificamente para astrónomos amadores e astrofotógrafos. O projecto foi arquitetado para desenvolvimento fluido em **WSL 2 com Debian** e execução contínua de alto desempenho num **Raspberry Pi 5** (Raspberry Pi OS Lite / Debian ARM64 sem ambiente gráfico).

---

## 🌟 Funcionalidades Principais

- **Dashboard Astronómico:** Resumo consolidado do estado do sistema, imagens recentes capturadas, últimas entradas do diário de observações, previsão meteorológica e objectos celestes visíveis em tempo real. O painel **"Esta Noite"** inclui a **janela escura astronómica**, condições da Lua e um **calendário lunar** com as próximas fases principais (lua nova, quarto crescente, lua cheia e quarto minguante) com data e hora locais; a lista de alvos observáveis (planetas + 110 Messier, com mini gráficos de altitude) é calculada em lote vectorizado (pilha de `Star` e vector de instantes por planeta — `app/ephemeris/catalog_plan.py`), ~10× mais rápida do que a avaliação escalar alvo a alvo.
- **Galeria de Astrofotografia:** Gestão e visualização de capturas com extração automática de metadados técnicos de ficheiros FITS (tempo de exposição, ganho, alvo), importação em lote por USB e **importação WiFi direta do Seestar S50** (protocolo JSON-RPC com handshake RSA e sessão AES-128-GCM, pré-filtro por nome antes do download, staging atómico e dedupe por SHA-256, plate solving automático pós-importação). Ficheiros FITS/TIFF — que os browsers não renderizam — são mostrados através de miniaturas JPEG geradas a pedido (stretch percentil, cache em `thumbs/`), com download do original disponível na página de detalhes, que também mostra a **fase da Lua no instante da captura** (nome, iluminação, idade, posição — altitude/azimute com estado visível/abaixo do horizonte — e nascer/pôr nas 24 h seguintes, a partir do metadado DATE-OBS do FITS) e as **condições meteorológicas históricas** nesse mesmo instante (Open-Meteo Archive, com cache persistente), bem como a **altitude do alvo e a masa de aire no instante da captura** (a partir das coordenadas RA/Dec guardadas após o plate solving, avaliadas como estrela fixa na direcção do alvo; omitidas graciosamente sem kernel DE440 ou sem coordenadas). Inclui **página de estatísticas** (`/gallery/stats`) com totais (imagens, resolvidas por plate solving, com backup, tempo de exposição total) e gráficos Chart.js — capturas por mês (últimos 12 meses, no fuso local do utilizador, com recurso à data de importação) e alvos mais capturados. Inclui **exportação CSV** (`/gallery/export.csv`) que respeita os filtros activos do índice (pesquisa, alvo, astrometria, cópia de segurança e ordenação), com data no fuso local do utilizador e a observação associada.
- **Diário de Observações:** Registo detalhado de sessões de observação astronómica, com ligação directa às astrofotografias arquivadas na galeria, **sugestões de alvo** com os objectos já observados (datalist nativo nos formulários de registo e edição, sem JavaScript), exportação CSV, **fase da Lua no instante da observação** (nome, iluminação, idade, posição — altitude/azimute com estado visível/abaixo do horizonte — e nascer/pôr nas 24 h seguintes, a partir do ciclo lunar partilhado com o painel "Esta Noite"), **condições meteorológicas históricas no momento da observação** (temperatura, nuvens, vento e humidade via Open-Meteo Archive, com cache persistente de 30 dias e degradação graciosa), a **altitude do alvo e a masa de aire no instante da observação** (coordenadas RA/Dec guardadas após o plate solving, avaliadas como estrela fixa na direcção do alvo; omitidas graciosamente sem kernel DE440 ou sem coordenadas) e **página de estatísticas** (`/observations/stats`) com totais (observações, imagens, tempo de exposição total, alvos distintos) e gráficos Chart.js — observações por mês (últimos 12 meses, no fuso local do utilizador) e alvos mais observados.
- **Planeador de Sessão com Gráficos Dinâmicos:** Cálculo de altitude dinâmica e visibilidade de objectos celestes (Catálogo Messier, estrelas de referência e planetas) através de gráficos interactivos gerados com Chart.js, incluindo **culminação (melhor instante nas 24 h seguintes) por objeto visível** (amostragem grosseira 30/5 min para caber no orçamento do Raspberry Pi; omitida em falha de cálculo), **masa de aire como segunda série no gráfico de visibilidade** (eixo à direita, qualidade óptica ao longo da noite; null abaixo do horizonte), um cartão de **condições da Lua** no instante pesquisado (fase, iluminação, altitude/azimute, nascer/pôr e estado visível), um **calendário lunar** com as próximas fases principais (não depende do kernel de efemérides), **altitude da Lua como segunda série no gráfico de visibilidade** (para avaliar contaminação céu durante a janela do alvo), a **janela escura astronómica** (Sol < −18°) com o intervalo e a duração disponível para observação e a **melhor janela sem Lua** — a intersecção de todos os intervalos escuros do período com os instantes em que a Lua está abaixo do horizonte, mostrando o trecho contínuo mais longo (cobre a noite seguinte quando se planeia de madrugada; omitido em falha de cálculo) e a **melhor janela por objeto** — para cada objeto visível, o trecho contínuo mais longo das 24 h seguintes em que está acima de 30°, o céu está escuro e a Lua está abaixo do horizonte (intersecção tripla calculada com os intervalos escuros e sem Lua partilhados pela página; omitida em falha de cálculo). O catálogo estático cobre os **110 objetos Messier + Polaris** e os **7 planetas do sistema solar** (Mercúrio, Vénus, Marte, Júpiter, Saturno, Úrano e Neptuno, com cartões próprios no mesmo listado, culminação e janela tripla; `app/ephemeris/planet_plan.py`, avaliação vectorizada por vector de instantes), e o cálculo é **vectorizado em lote** (estrelas empilhadas num único `Star`, uma avaliação por instante para todo o catálogo — `app/ephemeris/catalog_plan.py`), mantendo a página rápida mesmo no Raspberry Pi.
- **Resolução Astrométrica (Plate Solving):** Identificação e calibração de coordenadas celestes (Ascensão Reta e Declinação) através de uma arquitetura *Offline-First* com o **ASTAP local prioritário** e *fallback* inteligente para a API do **Astrometry.net** sob conectividade. Inclui auditoria completa de tentativas e histórico com **estados traduzíveis** (12 estados semânticos com chaves i18n nos 5 idiomas, no índice e nos detalhes da galeria), e **resolução em lote das pendências** (`POST /astrometry/resolve-pending`, espelho na UI da CLI `scripts/auto-solve-pending.py`, com pool de concorrência limitada e lock atómico). Consulte a documentação:
  - [Documento Técnico de Plate Solving](docs/plate_solving.md)
  - [Guia de Instalação do ASTAP](docs/astap_guide.md)
  - [Guia de Configuração do Astrometry.net](docs/astrometry_guide.md)
  - [Guia de Utilização do Plate Solving](docs/user_guide_plate_solving.md)
- **Efemérides Astronómicas:** Cálculos de mecânica celeste de alta precisão baseados na biblioteca `skyfield` e kernels JPL (`de440.bsp`), incluindo acompanhamento em tempo real da Estação Espacial Internacional (ISS) — a página da ISS inclui também o cartão "Próximas Passagens" (as mesmas previsões vectorizadas da página de satélites, com a ISS por omissão) —, **cometas e asteroides a partir de elementos orbitais MPC** (parser nativo de `CometEls.txt` e `MPCORB.DAT.gz`, sem dependências pesadas), **satélites artificiais** (grupos Celestrak, incluindo estações) com **previsão de passagens** — cartão "Próximas Passagens" na página de satélites: trechos em que o satélite fica acima de um limiar de altitude (predefinição 10°) nas próximas 24 h (até 48 h), com início/pico/fim no fuso local, duração, altitude máxima e direcção cardeal do azimute do pico; a varredura da altitude é vectorizada (uma única avaliação do Skyfield para toda a janela, ~80 ms para 24 h a 1 minuto, barato no Raspberry Pi) com refinação dos cruzamentos por busca binária ao minuto — **posição da Lua no resultado do cálculo de um alvo** (altitude e azimute no mesmo instantâneo, e o nascer/pôr da Lua nas 24 h seguintes, para avaliar a contaminação do céu; omitidos graciosamente quando não há kernel DE440) — e quando o alvo é a própria Lua, em vez da posição redundante mostra-se a **fase lunar** (traduzível, com fallback PT), a iluminação percentual e a idade em dias, por cálculo puro do ciclo sinódico (não depende do kernel DE440), **culminação (transito) do alvo** — o instantâneo de altitude máxima nas 24 h seguintes e quão alto —, **nascer/pôr do alvo** na mesma janela (pesquisa por amostragem de 10 min com refinação de 1 min, hora no fuso local do utilizador; omitidos para satélites ou em falha de cálculo, e cada extremidade de nascer/pôr pode faltar para corpos circumpolares) e **masa de aire** (fórmula de Kasten & Young, 1989) no instante calculado e na culminação — a espessura óptica da atmosfera ao longo da linha de visão, 1,00 na vertical e ~38 no horizonte; omitida abaixo do horizonte — **estado do céu no instante calculado**: altitude do Sol e banda de escuridão (Dia, Crepúsculo Civil, Náutico, Astronómico ou Noite Astronómica, com os limiares standard de alfândega e navegação), respondendo à pergunta "é dia?" antes de se planear a sessão; traduzível no cliente com fallback PT, omitido para satélites (sem observador topocêntrico) ou em falha de cálculo — **catálogo Messier completo no resolver e nas sugestões** — os 110 objetos Messier (galáxias, nebulosas e cúmulos) resolvem por nome ("M13", "M 31", "messier 42", mesmo com texto adicional) a partir do catálogo partilhado `app/catalog.py`, sem escorregar para o download de ~91 MB do catálogo MPC, e o `<datalist>` sugere os 110 além dos corpos do kernel; **sugestões de alvo no campo de pesquisa**: `<datalist>` nativo do browser (sem JavaScript) com os corpos suportados, o catálogo Messier e os alvos já observados no diário, e o resolver aceita a grafia em português ("Marte", "Mercúrio", "Vénus", "Úrano", "Lua") para além dos nomes ingleses do kernel DE440; o alvo nos detalhes do diário e da galeria está ligado às efemérides do objecto (como no índice do diário); **campo de hora opcional no formulário** — predefinido com a hora local actual, combinado com a data no fuso do browser e convertido para UTC ISO antes de enviar (sem hora o servidor assume 00:00 UTC, comportamento anterior), permitindo calcular a posição "agora" em vez de à meia-noite.
- **Controlo Remoto Seestar S50:** Comunicação bidirecional e controlo de telescópio inteligente através do protocolo ASCOM/Alpaca REST (verificação de ligação, estado com rastreamento e coordenadas atuais, rotação para coordenadas celestes, disparo de exposições, aborto e estacionamento), com cartão de controlo na página `/backup` (acesso restrito a administradores).
- **Meteorologia para Astronomia:** Previsões horárias de nebulosidade, estabilidade atmosférica (*seeing*) e transparência através da API Open-Meteo.
- **Cópias de Segurança (Backup):** Pipeline de cópia em duas fases com verificação — importação USB do Seestar com integridade SHA-256 (Fase A) e sincronização para a cloud através do utilitário `rclone` com verificação remota `lsjson` (Fase B) e retenção local segura (Fase C), acionadas manualmente por botões na página `/backup`. Inclui **cópia da base de dados**: snapshot coerente da SQLite (diário, utilizadores, configurações) enviado para a pasta `backups` do destino remoto, verificado no remoto e sujeito a política de retenção configurável (mantém apenas os N snapshots mais recentes).
- **Internacionalização (i18n):** Interface totalmente localizada em **5 idiomas** — Português (PT-PT), Inglês (EN), Francês (FR), Italiano (IT) e Alemão (DE) — com seletor de idioma, tradução de títulos de página, mensagens flash, erros JSON e rótulos acessíveis; chaves verificadas por testes de consistência nos 5 locales.
- **Interface Moderna e Acessível:** Layout responsivo mobile-first baseado no framework semântico leve **Pico.css**, com menu móvel colapsável, **modo escuro** (escolha manual persistida em `localStorage` com precedência sobre `prefers-color-scheme`, aplicação antes da primeira pintura sem flash), respeito pelas preferências de acessibilidade e redução de movimento (`prefers-reduced-motion`), e guards de acessibilidade verificados por testes (alt, nomes acessíveis, `scope` em tabelas, autocomplete em credenciais).

---

## 🛠️ Stack Tecnológica e Arquitectura

- **Linguagem e Framework:** Python 3.11+ / Flask (Padrão Application Factory modularizado em 11 Blueprints).
- **Servidor WSGI:** Gunicorn com estado e locks de tarefas em segundo plano persistidos na tabela `background_jobs` (SQLite), com recuperação automática de *stale locks* e suporte a `WORKERS>=1`.
- **Base de Dados:** SQLite com Flask-SQLAlchemy e Flask-Migrate (Alembic), com integridade referencial ativa (`PRAGMA foreign_keys = ON`) e histórico de migrações com um único head.
- **Cálculos e Astrometria:** Skyfield, Astropy, ASTAP CLI e Astrometry.net API (HTTPS por defeito, com `ASTROMETRY_URL` configurável).
- **Front-end:** Jinja2, HTML5 semântico, CSS3 (Pico.css v2 com tokens customizados) e JavaScript vanilla.
- **Qualidade de Código e Testes:** Ruff (linter e formatador), Pyrefly (verificação estática de tipos) e Pytest.

---

## 💻 Instalação em WSL 2 (Debian / PC de Desenvolvimento)

### ⚡ Instalação Rápida (recomendada)

O script `setup.sh` automatiza todo o processo (dependências APT, ASTAP, venv,
lockfiles, migrações, catálogo base e kernel de efemérides DE440):

```bash
git clone https://github.com/fernandosilva708/astrotools.git
cd astrotools
chmod +x setup.sh
./setup.sh
```

Após o setup, configure o `.env` criado (credenciais de admin e `SECRET_KEY`):

```bash
# Gerar uma SECRET_KEY forte
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Edite o `.env` e defina as variáveis do administrador (o `init-db.py` só cria o
admin quando estas variáveis estão definidas):

```env
ADMIN_USERNAME=admin
ADMIN_PASSWORD=A_sua_palavra_passe_forte
ADMIN_EMAIL=admin@example.com
```

Crie o administrador e aplique o catálogo base:

```bash
source venv/bin/activate
python scripts/init-db.py --seed
```

Arrancar e aceder no browser:

```bash
python run.py
```

Abra **http://localhost:5000** — o WSL 2 encaminha `localhost` automaticamente
e o predefinição `HOST=127.0.0.1` é suficiente para uso local.

> **Nota — Catálogo D80:** o repositório inclui a pasta `D80` (catálogo estelar,
> ~1,3 GB). O `setup.sh` copia-a automaticamente para `/opt/astap/d80` se existir.
> Se o clone for demasiado lento, pode clonar sem ela e copiar a pasta depois.
>
> **Nota — Versão do ASTAP:** o setup instala `astap-cli` via APT. Se precisar de
> uma versão mais recente, instale o binário manual (CLI-2026.x) em
> `/usr/local/bin/astap_cli` — a aplicação procura candidatos nesse caminho.

Os passos manuais detalhados seguem abaixo, caso prefira controlar um a um.

### 1. Pré-requisitos no WSL Debian
```bash
sudo apt update
sudo apt install -y python3-venv python3-dev python3-pip build-essential libffi-dev libssl-dev rclone rsync
```

### 2. Clonar o Repositório e Criar o Ambiente Virtual
```bash
git clone https://github.com/fernandosilva708/astrotools.git
cd astrotools

# Criação do venv
python3 -m venv venv
source venv/bin/activate

# Instalação das dependências fixas (lockfiles com versões e hashes)
pip install --upgrade pip
# Runtime/produção (fixa também as dependências transitivas)
pip install -r requirements.lock
# Desenvolvimento e testes (inclui runtime + ferramentas de desenvolvimento)
pip install -r requirements-dev.lock
```
> Os ficheiros `requirements.lock` e `requirements-dev.lock` fixam versões e hashes SHA-256 das dependências (diretas e transitivas). O `requirements-dev.lock` inclui as dependências de runtime; `requirements.txt`/`requirements-dev.txt` mantêm as dependências diretas fixadas. A compatibilidade com ARM64 deve ser validada no Raspberry Pi de destino após alterações aos lockfiles.

### 3. Configurar as Variáveis de Ambiente
Copie o modelo de configuração:
```bash
cp .env.example .env
```
Edite o ficheiro `.env` conforme as suas necessidades de desenvolvimento:
```env
APP_ENV=development
SECRET_KEY=chave-de-teste-local-dev
DATABASE_PATH=instance/astrotools.db
HOST=127.0.0.1
PORT=5000
LOG_LEVEL=INFO
ASTROMETRY_URL=https://nova.astrometry.net/api/
MAX_CONTENT_LENGTH=33554432
```

> O ficheiro `.env` é carregado antes da avaliação da configuração. Em produção, a validação usa a `SECRET_KEY` efetivamente aplicada à aplicação (não apenas a variável de ambiente).
>
> O `.env` guarda configuração estática e segredos. As definições de runtime são geridas na aplicação sem reinício: a página **/config** (tabela `system_settings`) gere os caminhos globais (importação Seestar, endereço e chave PEM do telescópio, diretório de uploads da galeria, remote e path do rclone), enquanto a localização de observação e a chave pessoal do Astrometry.net são por utilizador.

### 4. Inicializar a Base de Dados SQLite
Aplique primeiro as migrações Alembic e carregue depois o catálogo base:
```bash
flask db upgrade
python scripts/init-db.py --seed
```

Para criar o administrador inicial, forneça as credenciais explicitamente (não existem utilizadores nem palavras-passe predefinidos). Pode exportar as variáveis ou defini-las no `.env`:
```bash
ADMIN_USERNAME=admin \
ADMIN_PASSWORD='uma-palavra-passe-forte-com-8-ou-mais-caracteres' \
ADMIN_EMAIL=admin@example.com \
python scripts/init-db.py --create-admin --seed
```
> Defina `ADMIN_PASSWORD` com pelo menos 8 caracteres e remova as variáveis `ADMIN_*` do `.env` depois de criar o administrador. Se já existir um utilizador com o mesmo username, o script recusa alterá-lo por defeito; para atualizar explicitamente esse administrador, acrescente `--update-admin` e confirme que é a conta pretendida.

### 5. Pré-descarregar o Kernel de Efemérides
O kernel `de440.bsp` é carregado apenas quando necessário e nunca é descarregado durante a importação dos módulos. Os scripts `setup.sh` e `setup-cachyos.sh` pré-descarregam-no automaticamente; para o preparar manualmente (ou recuperá-lo se o download falhou por falta de rede):
```bash
python scripts/download_ephemeris.py
```
O ficheiro é validado e guardado em `instance/ephem_data/de440.bsp`. Se o kernel estiver ausente, as rotas de efemérides devolvem um erro controlado (`HTTP 503`) sem efectuar downloads implícitos.

### 6. Executar em Modo de Desenvolvimento
```bash
python run.py
```
Aceda no browser em `http://127.0.0.1:5000`.

---

## 🍓 Instalação no Raspberry Pi 5 (Raspberry Pi OS Lite ARM64)

O Raspberry Pi 5 oferece 4 núcleos ARM Cortex-A76 e 4GB/8GB de memória RAM, sendo o ambiente ideal para correr o AstroTools em modo autónomo (*headless*).

### 1. Dependências do Sistema no Raspberry Pi
```bash
sudo apt update
sudo apt install -y python3-venv python3-dev python3-pip build-essential libffi-dev libssl-dev rclone rsync astap-cli
```

### 2. Configurar ASTAP e Catálogo D80 (Opcional para Plate Solving Local)
Caso pretenda utilizar a resolução astrométrica local no Raspberry Pi:
```bash
sudo mkdir -p /opt/astap/d80
# Se tiver o catálogo D80 descarregado:
# sudo cp D80/* /opt/astap/d80/
```

### 3. Instalação Automatizada via Setup
Pode utilizar o script automatizado e não-destrutivo:
```bash
chmod +x setup.sh
./setup.sh
```

### 4. Configurar `.env` para Produção
Edite o ficheiro `.env` na Raspberry Pi:
```env
APP_ENV=production
SECRET_KEY=defina-aqui-uma-chave-verdadeiramente-longa-e-secreta-em-producao
DATABASE_PATH=instance/astrotools.db
HOST=0.0.0.0
PORT=5000
LOG_LEVEL=INFO
```

> [!IMPORTANT]
> Em modo de produção (`APP_ENV=production`), a aplicação recusa arrancar se a `SECRET_KEY` efetiva for a chave predefinida de exemplo, protegendo a segurança das sessões dos utilizadores. O `setup.sh` aplica `flask db upgrade` sem fallback para `create_all` e não cria nenhum administrador `xx2` predefinido; o administrador só é criado quando `ADMIN_USERNAME` e `ADMIN_PASSWORD` são fornecidos explicitamente.

### 5. Acesso na Rede Local
Para aceder ao AstroTools a partir do seu telemóvel, tablet ou computador na mesma rede doméstica Wi-Fi:
```
http://<IP_DA_RASPBERRY_PI>:5000
```
*(Exemplo: `http://192.168.1.150:5000`)*

---

## ⚙️ Execução com Gunicorn e Serviço Systemd

Para garantir que a aplicação arranca automaticamente quando a Raspberry Pi liga e recupera em caso de reinício, configure o serviço **systemd**:

> [!NOTE]
> O serviço `systemd/astrotools.service` utiliza `Type=notify` com `NotifyAccess=main` (validado com `gunicorn.systemd.sd_notify`). O estado de backups, ingestão, Seestar USB e *plate solving* é partilhado em `background_jobs` na base de dados, permitindo escalar `WORKERS` com segurança.

### 1. Instalar a Unidade de Serviço
```bash
sudo cp systemd/astrotools.service /etc/systemd/system/astrotools.service
sudo systemctl daemon-reload
sudo systemctl enable astrotools.service
sudo systemctl start astrotools.service
```

### 2. Gestão do Serviço e Consulta de Registos
```bash
# Verificar estado do serviço
sudo systemctl status astrotools.service

# Reiniciar o serviço
sudo systemctl restart astrotools.service

# Acompanhar registos em tempo real (logging formatado para journalctl)
journalctl -u astrotools.service -f -n 50
```

---

## 🧪 Validação de Qualidade e Testes de Regressão

Antes de submeter código ou efetuar novas implantações, execute o ciclo de validação obrigatório:

```bash
# 1. Verificação de estilo e conformidade de código
ruff check .

# 2. Verificação de formatação
ruff format --check .

# 3. Verificação estática de tipos
pyrefly check

# 4. Execução da suite completa de testes unitários e de integração (com meta de cobertura de 70%)
pytest -q --cov=app --cov-report=term-missing --cov-fail-under=70
```

> A meta de cobertura e o histórico por módulo estão documentados em [`docs/COBERTURA.md`](docs/COBERTURA.md).

---

## 🚀 Implantação Contínua para a Raspberry Pi (`deploy-rpi.sh`)

Foi disponibilizado um script de deploy que executa automaticamente todos os linters e testes no seu PC antes de sincronizar o código para a Raspberry Pi:

```bash
chmod +x scripts/deploy-rpi.sh

# Valida e sincroniza via rsync seguro (sem copiar .env, venv, base de dados ou ficheiros sensíveis)
./scripts/deploy-rpi.sh pi@192.168.1.150 /home/pi/astrotools
```

---

## 💾 Cópia de Segurança (Backup) e Restauro da Base SQLite

A base de dados SQLite está isolada em `instance/astrotools.db`.

### 1. Efectuar Cópia de Segurança (Backup)
Com a aplicação em funcionamento, pode criar uma cópia consistente utilizando o comando de backup online do SQLite:
```bash
# Criar cópia de segurança datada
sqlite3 instance/astrotools.db ".backup 'instance/astrotools_backup_$(date +%Y%m%d_%H%M%S).db'"
```

Em alternativa, através do utilitário `rclone` (configurado na interface web em `/backup`):
- Os backups são copiados para o armazenamento remoto configurado (Proton Drive, S3, Nextcloud, uma partilha CIFS/SMB local, etc.) com `rclone copy`, sem apagar ficheiros existentes no destino.
- Pipeline completo em duas fases (Seestar → Raspberry Pi → Cloud): a Fase A importa do Seestar com escrita atómica e verificação SHA-256; a Fase B copia com `rclone copy` e só marca como enviadas as imagens confirmadas no remoto via `rclone lsjson`; a Fase C elimina localmente apenas ficheiros já verificados.
- Acionamento exclusivamente manual: cada fase tem o seu botão na página `/backup` ("Transferir do Seestar" para a Fase A e "Backup para a Cloud" para a Fase B/C), partilhando o mesmo lock atómico.
- **Cópia da Base de Dados:** o cartão homónimo em `/backup` cria um snapshot coerente da base (API `backup` do `sqlite3`, seguro com a aplicação em execução), envia-o para a pasta `backups` do destino remoto (irmã do remoto da galeria: `proton:AstroTools/gallery` → `proton:AstroTools/backups`) e confirma no remoto via `lsjson` antes de o dar como concluído; o snapshot local é removido após a verificação. Corre sob lock próprio, em paralelo com a cópia da galeria, e também fica registado no histórico de sessões. Após a cópia verificada aplica-se a **política de retenção** (`DB_BACKUP_KEEP` em `/config`, predefinição 30; `0` desliga a poda): os snapshots antigos são removidos mantendo apenas os mais recentes, e só os ficheiros com o padrão `astrotools-AAAAMMDD-HHMMSS.db`. O botão **"Ver Snapshots Remotos"** (só para administradores) lista os snapshots existentes no remoto com tamanho e data de modificação, mais o resumo da retenção activa. CLI: `scripts/backup-sync.py database` e `scripts/backup-sync.py prune`.
- A página `/backup` inclui o **histórico de sessões** paginado com filtro por estado (em curso, concluída, parcial, falhou, timeout): cada linha regista data/hora local, origem (interface, CLI ou timer), ficheiros copiados, verificados e o total da execução. Guia completo em [`docs/BACKUP_GUIDE.md`](docs/BACKUP_GUIDE.md).

### 2. Registar Ficheiros Já Presentes na Pasta da Galeria

Se copiar fotografias manualmente para a pasta de uploads da galeria
(`GALLERY_UPLOAD_FOLDER`) — migração de um disco externo, outra instalação ou
recuperação de backup — os ficheiros existem no disco mas não estão indexados
na base de dados (não aparecem na galeria nem entram no pipeline de backup).
O CLI `scripts/register-gallery.py` percorre a pasta e cria um registo por
ficheiro novo, com deduplicação por conteúdo (sha256) e extração de
metadados FITS/EXIF:

```bash
# Simular sem escrever na base de dados
venv/bin/python scripts/register-gallery.py --dry-run

# Registar e enfileirar plate solving automático
venv/bin/python scripts/register-gallery.py --solve
```

A subpasta `thumbs/` (miniaturas derivadas) e os ficheiros auxiliares
(`.ini`, `.wcs`, `*.part`) são ignorados automaticamente.

Pela interface web (administrador), a página **Consistência da Galeria**
(`/gallery/consistency`, ligada a partir da Galeria) faz a mesma verificação
em tempo de execução: lista os ficheiros no disco sem registo na base de
dados — com botão para os registar — e os registos cujo ficheiro já não
existe no disco (apenas relatório, por segurança: uma montagem remota
desmontada podia fazê-los parecer em falta).

### 3. Restaurar Base de Dados a partir de um Backup
```bash
# 1. Parar o serviço para evitar escritas concorrentes
sudo systemctl stop astrotools.service

# 2. Substituir o ficheiro da base de dados pelo backup pretendido
cp instance/astrotools_backup_YYYYMMDD_HHMMSS.db instance/astrotools.db

# 3. Reiniciar o serviço
sudo systemctl start astrotools.service
```

Os snapshots criados pelo cartão "Cópia da Base de Dados" ficam no remoto
(`rclone lsf <remoto-da-galeria-pai>/backups`, um ficheiro `astrotools-AAAAMMDD-HHMMSS.db`
por execução); os administradores podem consultá-los na interface, no botão
**"Ver Snapshots Remotos"** do cartão em `/backup` (nome, tamanho e data de
modificação de cada snapshot, com o resumo da retenção activa). Para restaurar
a partir deles:

```bash
# Transferir o snapshot pretendido do remoto para uma pasta local
rclone copy proton:AstroTools/backups ./restauracao --include "astrotools-*.db"

# Substituir a base de dados (com o serviço parado) e reiniciar
sudo systemctl stop astrotools.service
cp ./restauracao/astrotools-AAAAMMDD-HHMMSS.db instance/astrotools.db
sudo systemctl start astrotools.service
```

**Forma recomendada (automatizada):** o CLI restaura o snapshot mais recente
(ou um nome concreto com `--snapshot`), verifica o tamanho contra `rclone lsjson`
e a integridade SQLite antes de substituir a base, cria uma cópia
`astrotools.db.pre-restore-*` e gere a paragem/reinício do serviço:

```bash
.venv/bin/python scripts/backup-sync.py restore-db --yes
.venv/bin/python scripts/backup-sync.py restore-db --snapshot astrotools-20261226-120000.db --yes
```

---

## ❓ Resolução de Problemas Comuns

- **Erro `Port 5000 already in use`:**
  Outro processo ou instância do Gunicorn está a utilizar a porta 5000. Identifique e encerre o processo com:
  `sudo ss -tulpn | grep 5000` ou altere a porta no `.env` para `PORT=5001`.

- **Aviso `FOREIGN KEY constraint failed` em operações DDL:**
  A aplicação ativa nativamente `PRAGMA foreign_keys = ON`. Caso realize alterações manuais ao esquema via SQLite CLI, garanta a ordem correta de eliminação das tabelas ou utilize migrações do Alembic (`flask db migrate`).

- **Histórico de migrações dividido em dois heads:**
  Execute `flask db heads`; deve existir apenas uma revisão (após a migração de convergência `9f4b2c7d1e0a`). Se surgirem novos heads, crie uma migração de merge antes de aplicar `flask db upgrade`.

- **Upload rejeitado com HTTP 413:**
  O tamanho máximo de pedido é controlado por `MAX_CONTENT_LENGTH` (predefinição: 32 MiB). Ajuste o valor no `.env` se necessitar de ficheiros maiores.

- **Deteção de unidade USB do Seestar:**
  No Linux/Raspberry Pi, assegure-se de que o utilizador do sistema tem permissões no grupo `plugdev` e `dialout`:
  `sudo usermod -aG plugdev,dialout pi`

- **Erros de Plate Solving com ASTAP:**
  Verifique se o binário `astap_cli` está instalado no caminho configurado no `.env` (`ASTAP_CLI_PATH=/usr/bin/astap_cli`) e se os ficheiros de índice do catálogo D80 existem no directório `/opt/astap/d80`.

---

## 📄 Licença e Créditos

Desenvolvido com dedicação para a comunidade de astronomia amadora.
Distribuído sob a licença **GPL-2.0-only**.
Trabalho de equipa. 🚀
