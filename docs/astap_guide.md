# Guia de Instalação e Configuração do ASTAP

O **ASTAP** (*Astrometric STAck Program*) é o solucionador astrométrico local predefinido no AstroTools. Funciona de forma totalmente autónoma, sem necessidade de ligação à Internet.

---

## 1. Pré-requisitos
- Sistema Operativo: Linux (Raspberry Pi OS 64-bit / Debian / Ubuntu).
- Memória RAM recomendada: 1 GB ou superior.
- Espaço em disco: ~150 MB a 500 MB (dependendo da base de dados de estrelas selecionada).

---

## 2. Instalação no Raspberry Pi (ARM64 / aarch64)

### Passo 2.1: Descarregar e instalar o binário ASTAP
No terminal do Raspberry Pi, execute:
```bash
# Criar directório temporário de instalação
mkdir -p /tmp/astap_install && cd /tmp/astap_install

# Descarregar o pacote Debian para ARM64
wget https://www.hnsky.org/astap_arm64.deb

# Instalar o pacote
sudo dpkg -i astap_arm64.deb
sudo apt-get install -f -y
```

### Passo 2.2: Descarregar e instalar a base de dados de estrelas (Catálogo D80 ou D50)
O ASTAP necessita de uma base de dados de estrelas para identificar o campo. Para a maioria dos telescópios amadores e inteligentes (como o Seestar S50), a base de dados **D80** (ou **D50**) é a mais recomendada.

```bash
# Descarregar o catálogo D80 (aprox. 180 MB)
wget https://www.hnsky.org/d80_star_database.deb

# Instalar o catálogo em /opt/astap
sudo dpkg -i d80_star_database.deb
```

---

## 3. Configuração no AstroTools

No ficheiro `.env` na raiz da aplicação AstroTools, confirme ou configure os seguintes caminhos:

```env
# Caminho para o executável ASTAP
ASTAP_CLI_PATH=/usr/bin/astap

# Caminho para a pasta onde os ficheiros .290 ou .1476 do catálogo se encontram
ASTAP_CATALOG_PATH=/opt/astap/d80
```

---

## 4. Validação da Instalação
Para confirmar que o ASTAP e o catálogo estão operacionais:

1. Execute um comando de teste no terminal:
   ```bash
   astap -f /caminho/para/imagem.jpg -d /opt/astap/d80 -z 2
   ```
2. Verifique se é gerado um ficheiro com a extensão `.wcs` no mesmo directório da imagem.
3. Se o ficheiro `.wcs` for criado com sucesso, a instalação está pronta e o AstroTools utilizará o ASTAP para resolver imagens em fração de segundos.
