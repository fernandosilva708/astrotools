# Guia de Configuração de Backups Multi-Nuvem (rclone)

Para garantir a redundância dos seus dados, o AstroTools suporta múltiplos serviços de nuvem através do `rclone`.

## 1. Instalação
Certifique-se de que o `rclone` está instalado:
```bash
sudo apt install rclone
```

## 2. Configuração (Exemplo: Proton Drive / GDrive / OneDrive)
1. Execute o assistente de configuração:
   ```bash
   rclone config
   ```
2. Escolha `n` (New remote).
3. Dê um nome (ex: `astro_backup`).
4. Selecione o serviço (ex: `drive` para Google Drive, `onedrive`, etc.).
5. Siga as instruções no navegador para autenticar.

## 3. Integração com AstroTools
No seu ficheiro `.env` na raiz do projeto, adicione:
```env
RCLONE_REMOTE=astro_backup:astro_data
RCLONE_PATH=/mnt/c/Work/git/astrotools/uploads/gallery
```
A partir de agora, o botão "Executar Backup" em `/backup` utiliza estas definições para copiar os dados para a nuvem.

As definições `RCLONE_REMOTE` e `RCLONE_PATH` também podem ser configuradas na página **Configurações** por um utilizador com papel de administrador (`is_admin`), sendo lidas dinamicamente da base de dados em todos os workers.

> [!IMPORTANT]
> O AstroTools executa `rclone copy` (e não `sync`): os ficheiros são copiados para o destino sem apagar remotamente ficheiros que já lá existam. Cada execução tem um limite de 3600 segundos no processo local e um `--timeout 10m` por transferência do rclone. Após uma cópia bem-sucedida **e verificação remota** (`rclone lsjson`: nome e tamanho), as imagens concerned são marcadas com `backup_status=True` e `upload_status='uploaded'`. O estado da tarefa é persistido na tabela `background_jobs`, pelo que o botão da UI e o agendador systemd partilham o mesmo lock atómico e nunca correm em simultâneo. Na importação USB do Seestar, as imagens são copiadas para a pasta da galeria e os originais só são removidos depois de confirmados na base de dados; a sincronização e a desmontagem (`sync` + `umount`) são executadas num bloco de limpeza garantido, mesmo que o `sync` exceda o tempo limite.

## 5. Pipeline de cópia em duas fases (Seestar → Raspberry Pi → OneDrive)

O pipeline completo tem três fases:

1. **Fase A — Importação (USB)**: ao importar do Seestar, cada ficheiro é copiado com escrita em `.part` + `fsync` + renomeamento atómico + verificação do hash SHA-256. Ficheiros `.part` nunca entram no índice de uploads. A importação aborta se o espaço livre em disco ficar abaixo de `BACKUP_MIN_FREE_GB` (predefinição: 5 GB).
2. **Fase B — Sincronização (rclone)**: `scripts/backup-sync.py sync` corre `rclone copy` (nunca `sync`, nunca `--fast-list`, com `--exclude *.part`) e marca como enviadas apenas as imagens cujo nome e tamanho são confirmados no remoto via `rclone lsjson`. Cada execução cria um registo em `backup_sessions` com resultado e contagens.
3. **Fase C — Retenção local**: `scripts/backup-sync.py purge` elimina localmente apenas ficheiros com `upload_status='uploaded'` (já verificados no remoto). Nunca toca em pendentes nem em originais por confirmar.

### Agendamento na Raspberry Pi

```bash
sudo cp systemd/astrotools-backup-sync.* systemd/astrotools-retention.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now astrotools-backup-sync.timer astrotools-retention.timer
```

- `astrotools-backup-sync.timer`: Fase B diária às 03:00 (recupera execuções perdidas com `Persistent=true`, atraso aleatório de até 10 minutos).
- `astrotools-retention.timer`: Fase C diária às 04:30 (só elimina ficheiros já verificados).

Correções manuais e diagnóstico:

```bash
sudo systemctl start astrotools-backup-sync.service   # força a Fase B
.venv/bin/python scripts/backup-sync.py status       # estado do pipeline
.venv/bin/python scripts/backup-sync.py retry-failed # nova Fase B para falhas
```

O estado em tempo real (incluindo o número de imagens pendentes, enviadas e a última sessão) está disponível em `/backup/status.json` para utilizadores administradores, e no cartão **Pipeline de cópia** da página `/backup`.

## 4. Montagem USB do Seestar sem `sudo` (`udisks2` + `udev`)
A importação USB tenta primeiro montar e desmontar através de `udisksctl` (`udisks2`), dispensando permissões `sudo`. Na Raspberry Pi, instale os ficheiros fornecidos em `systemd/`:
```bash
sudo cp systemd/99-seestar-udisks2.rules /etc/udev/rules.d/
sudo cp systemd/50-astrotools-udisks2.rules /etc/polkit-1/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```
