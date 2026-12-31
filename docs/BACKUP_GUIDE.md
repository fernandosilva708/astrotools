# Guia de Configuração de Backups Multi-Nuvem (rclone)

Para garantir a redundância dos seus dados, o AstroTools suporta múltiplos serviços de nuvem através do `rclone`.

## 1. Instalação
Certifique-se de que o `rclone` está instalado:
```bash
sudo apt install rclone
```

## 2. Configuração (destinos usados em produção: Proton Drive e partilha CIFS)

Em produção o AstroTools usa dois destinos verificados: **Proton Drive**
(remoto `proton:AstroTools/gallery`) e uma partilha CIFS/SMB local montada
(ex.: `//192.168.88.1/disco` em `/mnt/disco`, usada como caminho local).
Qualquer backend do `rclone` funciona, mas os exemplos abaixo cobrem os
destinos suportados.

1. Execute o assistente de configuração (alternativa à configuração em linha de comandos abaixo):
   ```bash
   rclone config
   ```
2. Escolha `n` (New remote).
3. Dê um nome (ex: `proton`).
4. Selecione o serviço (ex: `protondrive`; para um SMB local use um caminho
   montado em vez de um remoto).
5. Siga as instruções para autenticar.

### Proton Drive (sem browser)

O backend `protondrive` exige `rclone` ≥ 1.64 (instale via `curl https://rclone.org/install.sh | sudo bash`
se o gestor de pacotes da distro for antigo). A conta precisa já das chaves de
encriptação geradas num login normal pelo browser; a configuração faz-se em
linha de comandos, obscurecendo a password:

```bash
rclone config create proton protondrive \
  username "a@proton.me" \
  password "$(rclone obscure 'A-PASSWORD')"
rclone lsd proton:   # verificação
```

Notas: o backend é Tier 4 (beta) e não suporta atualização de modification
times; a quota mínima recomendada é a de um plano pago (a galeria cresceu para
~10 GB). Alternativa local sem quota: montar um partilha CIFS/SMB (`/mnt/disco`)
e usar o caminho montado como `RCLONE_REMOTE` — o rclone trata caminhos locais
e remotes de forma transparente.

### Drafts órfãos no Proton Drive (erro 422 / Code=2500)

Uploads interrompidas (timeout, queda de rede, abortos) deixam *drafts* no
Proton Drive que fazem o servidor responder **422 (Code=2500, "A file or folder
with that name already exists")** mesmo quando o ficheiro não aparece no
listing do rclone — o `rclone copy` fica então preso em reintentos até falhar
(ver [rclone/rclone#9132](https://github.com/rclone/rclone/issues/9132)).

O AstroTools resolve isto automaticamente: quando `RCLONE_REMOTE` começa por
`proton`, a Fase B acrescenta `--protondrive-replace-existing-draft=true` ao
comando `rclone copy`, o que substitui o draft órfão antes do upload. O flag é
específico do backend `protondrive` e **não** é adicionado para outros remotes
(o rclone rejeita flags desconhecidos noutros backends, por exemplo CIFS).

Se ainda assim aparecer o erro 422 num ficheiro concreto, pode forçar a
substituição manualmente:

```bash
rclone copy /caminho/para/galeria proton:AstroTools/gallery \
  --protondrive-replace-existing-draft=true
```

## 3. Integração com AstroTools
No seu ficheiro `.env` na raiz do projeto, adicione:
```env
RCLONE_REMOTE=astro_backup:astro_data
RCLONE_PATH=/mnt/c/Work/git/astrotools/uploads/gallery
```
A partir de agora, o botão "Executar Backup" em `/backup` utiliza estas definições para copiar os dados para a nuvem.

As definições `RCLONE_REMOTE` e `RCLONE_PATH` também podem ser configuradas na página **Configurações** por um utilizador com papel de administrador (`is_admin`), sendo lidas dinamicamente da base de dados em todos os workers.

> [!IMPORTANT]
> O AstroTools executa `rclone copy` (e não `sync`): os ficheiros são copiados para o destino sem apagar remotamente ficheiros que já lá existam. Cada execução tem um limite de 3600 segundos no processo local e um `--timeout 10m` por transferência do rclone. Após uma cópia bem-sucedida **e verificação remota** (`rclone lsjson`: nome e tamanho), as imagens concerned são marcadas com `backup_status=True` e `upload_status='uploaded'`. O estado da tarefa é persistido na tabela `background_jobs`, pelo que os botões da UI e o CLI manual partilham o mesmo lock atómico e nunca correm em simultâneo. Na importação USB do Seestar, as imagens são copiadas para a pasta da galeria e os originais só são removidos depois de confirmados na base de dados; a sincronização e a desmontagem (`sync` + `umount`) são executadas num bloco de limpeza garantido, mesmo que o `sync` exceda o tempo limite.

## 4. Pipeline de cópia em duas fases (Seestar → Raspberry Pi → Cloud)

O pipeline completo tem três fases:

1. **Fase A — Importação (USB)**: ao importar do Seestar, cada ficheiro é copiado com escrita em `.part` + `fsync` + renomeamento atómico + verificação do hash SHA-256. Ficheiros `.part` nunca entram no índice de uploads. A importação aborta se o espaço livre em disco ficar abaixo de `BACKUP_MIN_FREE_GB` (predefinição: 5 GB).
2. **Fase B — Sincronização (rclone)**: `scripts/backup-sync.py sync` corre `rclone copy` (nunca `sync`, nunca `--fast-list`, com `--exclude *.part`) e marca como enviadas apenas as imagens cujo nome e tamanho são confirmados no remoto via `rclone lsjson`. Cada execução cria um registo em `backup_sessions` com resultado e contagens.
3. **Fase C — Retenção local**: `scripts/backup-sync.py purge` elimina localmente apenas ficheiros com `upload_status='uploaded'` (já verificados no remoto). Nunca toca em pendentes nem em originais por confirmar. Na galeria, as imagens purgadas mantêm a pré-visualização (miniatura em cache em `thumbs/`) e exibem o selo "Original no backup"; o ficheiro completo fica apenas no remoto.

### Acionamento manual (sem agendador)

Os backups são despachados pelo utilizador através da página `/backup`:

- **"Transferir do Seestar"** (Fase A): deteta o telescópio USB, transfere as fotos para o Raspberry Pi com verificação SHA-256 e desmonta o dispositivo.
- **"Backup para a Cloud"** (Fase B): copia com `rclone copy` verificado via `lsjson` e marca as imagens como enviadas.
- **"Copiar Base de Dados"**: cria um snapshot coerente da base de dados (diário de observações, utilizadores, configurações, histórico de plate solving) com a API `backup` do `sqlite3` — seguro com a aplicação em execução — e envia-o para a pasta `backups` do destino remoto (irmã do remoto da galeria: `proton:AstroTools/gallery` → `proton:AstroTools/backups`). O snapshot é confirmado no remoto via `lsjson` (nome e tamanho) antes de a execução ser dada como concluída e o ficheiro local é removido após a verificação. Corre sob lock próprio (`backup_database`), em paralelo com a cópia da galeria, e cada execução fica registada no histórico de sessões. Após a cópia verificada é aplicada a **política de retenção**: os snapshots antigos são podados, mantendo apenas os mais recentes (`DB_BACKUP_KEEP` em **Configurações**, predefinição 30; `0` desliga a poda). Só ficheiros com o padrão de nome `astrotools-AAAAMMDD-HHMMSS.db` são removidos — qualquer outro ficheiro da pasta é intocado.
- **"Ver Snapshots Remotos"** (só administradores): lista, sem efeitos secundários, os snapshots existentes na pasta remota `backups` via `rclone lsjson` — cada linha mostra o nome, o tamanho e a data de modificação — e resume o estado da retenção (quantos snapshots são mantidos ou que a poda está desligada). É a forma mais rápida de confirmar o que ficou no remoto antes de restaurar (o procedimento de restauro está no README, secção "Restaurar Base de Dados a partir de um Backup") ou de auditar a política de retenção.
- A **Fase C** (retenção local) só elimina ficheiros já verificados no remoto; é acionada pelo CLI manual abaixo.

Diagnóstico e recuperação por CLI (partilham o mesmo lock atómico da UI):

```bash
.venv/bin/python scripts/backup-sync.py status       # estado do pipeline
.venv/bin/python scripts/backup-sync.py sync        # força a Fase B
.venv/bin/python scripts/backup-sync.py retry-failed # nova Fase B para falhas
.venv/bin/python scripts/backup-sync.py purge        # Fase C (retenção local)
.venv/bin/python scripts/backup-sync.py database    # cópia da base de dados
.venv/bin/python scripts/backup-sync.py prune       # poda manual dos snapshots antigos
.venv/bin/python scripts/backup-sync.py restore-db --yes  # restaura o snapshot mais recente (verifica tamanho e integridade SQLite)
```

O estado em tempo real (incluindo o número de imagens pendentes, enviadas e a última sessão) está disponível em `/backup/status.json` para utilizadores administradores, e no cartão **Pipeline de cópia** da página `/backup`.

A mesma página inclui o cartão **Histórico de Sessões**: todas as execuções registadas em `backup_sessions` (UI, CLI e timers partilham a mesma tabela), paginadas por 10 e com filtro por estado (em curso, concluída, parcial, falhou, timeout). Cada linha mostra a data/hora no fuso do utilizador, a origem (interface, CLI ou timer) e as contagens de ficheiros copiados, verificados e totais — útil para auditar execuções passadas sem consultar a base de dados diretamente.

## 5. Montagem USB do Seestar sem `sudo` (`udisks2` + `udev`)
A importação USB tenta primeiro montar e desmontar através de `udisksctl` (`udisks2`), dispensando permissões `sudo`. Na Raspberry Pi, instale os ficheiros fornecidos em `systemd/`:
```bash
sudo cp systemd/99-seestar-udisks2.rules /etc/udev/rules.d/
sudo cp systemd/50-astrotools-udisks2.rules /etc/polkit-1/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```
