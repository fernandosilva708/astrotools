# AstroTools 🔭🚀

**AstroTools** é uma plataforma web desenvolvida em Python com o framework Flask, concebida especificamente para astrónomos amadores e astrofotógrafos. O projecto foi arquitetado para desenvolvimento fluido em **WSL 2 com Debian** e execução contínua de alto desempenho num **Raspberry Pi 5** (Raspberry Pi OS Lite / Debian ARM64 sem ambiente gráfico).

---

## 🌟 Funcionalidades Principais

- **Dashboard Astronómico:** Resumo consolidado do estado do sistema, imagens recentes capturadas, últimas entradas do diário de observações, previsão meteorológica e objectos celestes visíveis em tempo real.
- **Galeria de Astrofotografia:** Gestão e visualização de capturas com extração automática de metadados técnicos de ficheiros FITS (tempo de exposição, ganho, alvo) e suporte de importação em lote do telescópio inteligente Seestar S50.
- **Diário de Observações:** Registo detalhado de sessões de observação astronómica, com ligação directa às astrofotografias arquivadas na galeria.
- **Planeador de Sessão com Gráficos Dinâmicos:** Cálculo de altitude dinâmica e visibilidade de objectos celestes (Catálogo Messier, estrelas de referência e planetas) através de gráficos interactivos gerados com Chart.js.
- **Resolução Astrométrica (Plate Solving):** Identificação e calibração de coordenadas celestes (Ascensão Reta e Declinação) através de uma arquitetura *Offline-First* com o **ASTAP local prioritário** e *fallback* inteligente para a API do **Astrometry.net** sob conectividade. Inclui auditoria completa de tentativas e histórico. Consulte a documentação:
  - [Documento Técnico de Plate Solving](docs/plate_solving.md)
  - [Guia de Instalação do ASTAP](docs/astap_guide.md)
  - [Guia de Configuração do Astrometry.net](docs/astrometry_guide.md)
  - [Guia de Utilização do Plate Solving](docs/user_guide_plate_solving.md)
- **Efemérides Astronómicas:** Cálculos de mecânica celeste de alta precisão baseados na biblioteca `skyfield` e kernels JPL (`de440.bsp`), incluindo acompanhamento em tempo real da Estação Espacial Internacional (ISS).
- **Controlo Remoto Seestar S50:** Comunicação bidirecional e controlo de telescópio inteligente através do protocolo ASCOM/Alpaca REST (verificação de ligação, estado, rotação para coordenadas celestes, disparo de exposições, aborto e estacionamento).
- **Meteorologia para Astronomia:** Previsões horárias de nebulosidade, estabilidade atmosférica (*seeing*) e transparência através da API Open-Meteo.
- **Cópias de Segurança (Backup):** Sincronização automatizada para armazenamento na cloud através do utilitário `rclone`, bem como importação direta de unidades USB do Seestar.
- **Internacionalização (i18n):** Interface localizada para **Português Europeu (PT-PT)** e **Inglês (EN)**, com suporte preparatório para Francês, Italiano e Alemão.
- **Interface Moderna e Acessível:** Layout responsivo mobile-first baseado no framework semântico leve **Pico.css**, com menu móvel colapsável e respeito pelas preferências de acessibilidade e redução de movimento (`prefers-reduced-motion`).

---

## 🛠️ Stack Tecnológica e Arquitectura

- **Linguagem e Framework:** Python 3.11+ / Flask (Padrão Application Factory modularizado em 11 Blueprints).
- **Servidor WSGI:** Gunicorn com parametrização dinâmica de núcleos para ARM64.
- **Base de Dados:** SQLite com Flask-SQLAlchemy e Flask-Migrate (Alembic), com integridade referencial ativa (`PRAGMA foreign_keys = ON`).
- **Cálculos e Astrometria:** Skyfield, Astropy, ASTAP CLI e Astrometry.net API.
- **Front-end:** Jinja2, HTML5 semântico, CSS3 (Pico.css v2 com tokens customizados) e JavaScript vanilla.
- **Qualidade de Código e Testes:** Ruff (linter e formatador), Pyrefly (verificação estática de tipos) e Pytest.

---

## 💻 Instalação em WSL 2 (Debian / PC de Desenvolvimento)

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

# Instalação das dependências
pip install --upgrade pip
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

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
```

### 4. Inicializar a Base de Dados SQLite
Execute o script seguro de inicialização com carregamento opcional de dados iniciais:
```bash
python scripts/init-db.py --seed
```

### 5. Executar em Modo de Desenvolvimento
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
> Em modo de produção (`APP_ENV=production`), a aplicação recusa arrancar se a `SECRET_KEY` for a chave predefinida de exemplo, protegendo a segurança das sessões dos utilizadores.

### 5. Acesso na Rede Local
Para aceder ao AstroTools a partir do seu telemóvel, tablet ou computador na mesma rede doméstica Wi-Fi:
```
http://<IP_DA_RASPBERRY_PI>:5000
```
*(Exemplo: `http://192.168.1.150:5000`)*

---

## ⚙️ Execução com Gunicorn e Serviço Systemd

Para garantir que a aplicação arranca automaticamente quando a Raspberry Pi liga e recupera em caso de reinício, configure o serviço **systemd**:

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

# 4. Execução da suite completa de testes unitários e de integração
pytest -q
```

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
- Os backups são sincronizados diretamente para o armazenamento remoto configurado (Google Drive, S3, Nextcloud, etc.).

### 2. Restaurar Base de Dados a partir de um Backup
```bash
# 1. Parar o serviço para evitar escritas concorrentes
sudo systemctl stop astrotools.service

# 2. Substituir o ficheiro da base de dados pelo backup pretendido
cp instance/astrotools_backup_YYYYMMDD_HHMMSS.db instance/astrotools.db

# 3. Reiniciar o serviço
sudo systemctl start astrotools.service
```

---

## ❓ Resolução de Problemas Comuns

- **Erro `Port 5000 already in use`:**
  Outro processo ou instância do Gunicorn está a utilizar a porta 5000. Identifique e encerre o processo com:
  `sudo ss -tulpn | grep 5000` ou altere a porta no `.env` para `PORT=5001`.

- **Aviso `FOREIGN KEY constraint failed` em operações DDL:**
  A aplicação ativa nativamente `PRAGMA foreign_keys = ON`. Caso realize alterações manuais ao esquema via SQLite CLI, garanta a ordem correta de eliminação das tabelas ou utilize migrações do Alembic (`flask db migrate`).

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
