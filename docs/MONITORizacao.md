# Monitorização mínima do AstroTools (R3-3)

Procedimento operacional para detetar falhas do serviço em menos de 5 minutos
na Raspberry Pi. A aplicação já tem um cartão de saúde em `/` (dashboard, via
`app/health/service.py`); este documento cobre a deteção automática de falhas.

## Mecanismo escolhido: timer systemd + healthcheck (nativo na RPi)

- **Script:** `scripts/healthcheck.py` — verifica o estado systemd do serviço
  (`systemctl is-active astrotools.service`) e a resposta HTTP de
  `/healthz` (200 esperado; endpoint público e leve, sem acesso à BD). O
  caminho pode ser alterado com `HEALTHCHECK_HTTP_PATH` (ex.: `/readyz` para
  incluir a verificação da base de dados).
- **Timer:** `systemd/astrotools-healthcheck.timer` — corre de 2 em 2 minutos
  (`OnCalendar=*:0/2`), pelo que uma falha é detetada em <5 minutos.
- **Notificação (opcional):** reutiliza os canais do alerta de céu limpo (R1-7):
  - `NTFY_TOPIC` (+ `NTFY_BASE_URL` opcional, predefinição `https://ntfy.sh`);
  - ou email via `ALERT_EMAIL_TO`/`ALERT_EMAIL_FROM`/`SMTP_HOST`/...;
  - sem canal configurado, a falha fica apenas no journal (`journalctl -u astrotools-healthcheck.service`).
- **Anti-spam:** a notificação de falha é deduplicada durante 1 hora; a
  recuperação é notificada uma única vez (estado persistido via
  `ExternalCacheService`, tabela `background_jobs`).

### Instalação (na RPi)

```bash
cd /home/fsilva/astrotools
sudo cp systemd/astrotools-healthcheck.service systemd/astrotools-healthcheck.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now astrotools-healthcheck.timer
# Teste manual:
sudo systemctl start astrotools-healthcheck.service
journalctl -u astrotools-healthcheck.service -n 20
systemctl list-timers astrotools-healthcheck.timer
```

O script termina com código 1 em caso de falha, visível em
`systemctl status astrotools-healthcheck.service` e no journal.

## Complemento opcional: hook imediato `OnFailure=`

O timer cobre o cenário geral (incluindo processos "pendurados" que o systemd
ainda considera ativos). Para deteção instantânea de falhas, adiciona-se um
hook no serviço principal:

```bash
sudo systemctl edit astrotools.service
```

```ini
[Service]
OnFailure=astrotools-healthcheck.service
```

```bash
sudo systemctl daemon-reload
```

Nota: o `OnFailure` executa o healthcheck imediatamente após a falha; como o
healthcheck também notifica (com dedup), não há spam mesmo com ambos ativos.

## Complemento opcional: monitorização externa (uptime)

Para detetar também falhas de rede/elétrica da própria RPi:

- **UptimeRobot** (gratuito, externo): monitorizar `http://<ip-rpi>:5000/healthz`
  com intervalo de 5 minutos; alerta por email/app. Só é útil se a RPi estiver
  acessível externamente (ou via túnel); caso contrário, manter apenas o
  mecanismo nativo acima.

## Endpoints HTTP de saúde (`/healthz` e `/readyz`)

A aplicação expõe dois endpoints JSON **públicos** (sem sessão nem CSRF),
pensados para sondas leves, balanceadores e monitorização externa:

- `GET /healthz` — *liveness*: devolve `200 {"status": "ok"}` sem tocar na
  base de dados nem em serviços externos. Responde enquanto o processo web
  estiver vivo, mesmo que a BD esteja temporariamente bloqueada. É o alvo do
  `scripts/healthcheck.py` e do timer de 2 em 2 minutos.
- `GET /readyz` — *readiness*: executa `SELECT 1` na base de dados. Devolve
  `200 {"status": "ready", "checks": {"database": "ok"}}` ou
  `503 {"status": "not_ready", ...}` se a BD não responder (faz rollback
  seguro). Útil para um proxy/balanceador ou para o healthcheck externo que
  queira detetar também indisponibilidade da BD.

Ambos passam pelos headers de segurança globais (CSP, `X-Content-Type-Options`,
etc.). O cartão de saúde do dashboard (`/`, via `app/health/service.py`)
continua a ser o resumo detalhado e autenticado (disco, kernel, TLE, jobs).

## Manutenção periódica da base de dados (housekeeping)

Tabelas de suporte cresciam sem purga (`external_cache`,
`rate_limit_events`, `backup_sessions`, `background_jobs` por imagem). O
módulo `app/maintenance.py` e o CLI `scripts/maintenance.py` consolidam a
limpeza, em lotes curtos com commit por lote (seguro com a app em execução):

```bash
# Ver o que seria removido, sem escrever:
python scripts/maintenance.py prune --dry-run

# Purga completa (cache expirada, rate limits >7 dias,
# sessões de backup >180 dias, jobs terminados >90 dias) + checkpoint WAL:
python scripts/maintenance.py prune --all

# Apenas algumas categorias / retenções personalizadas:
python scripts/maintenance.py prune --cache --rate-limits
python scripts/maintenance.py prune --session-days 365 --job-days 180

# Operações avulsas:
python scripts/maintenance.py checkpoint   # PRAGMA wal_checkpoint(TRUNCATE)
python scripts/maintenance.py vacuum       # VACUUM (reclama espaço; mais pesado)
```

Os singletons de estado dos jobs (`rclone_backup`, `backup_database`,
`gallery_ingest`, `seestar_usb`, `seestar_wifi`) e qualquer job em execução
são sempre preservados; só os jobs por recurso (`plate_solve:<id>`)
terminados e antigos são removidos. As sessões de backup no estado
`running` nunca são tocadas.

O timer systemd semanal corre a purga automaticamente (segundas-feiras às
03:17, com atraso aleatório até 30 min e `Persistent=true` para recuperar
execuções perdidas com a RPi desligada):

```bash
sudo cp systemd/astrotools-maintenance.service systemd/astrotools-maintenance.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now astrotools-maintenance.timer
# Teste manual:
sudo systemctl start astrotools-maintenance.service
journalctl -u astrotools-maintenance.service -n 30
```

## Rotação e limite de logs (journald)

Os logs da aplicação vão para o journald (o handler da app escreve em
`stderr`/consola; o Gunicorn encaminha para o journal). Em instalações com
muito uso, convém limitar o espaço do journal no cartão SD. Criar
`/etc/systemd/journald.conf.d/astrotools.conf`:

```ini
[Journal]
# Limite total em disco (ajustar ao cartão; 200 M é conservador).
SystemMaxUse=200M
# Não reter para sempre: apagar entradas com mais de 30 dias.
MaxRetentionSec=30day
# Comprimir logs antigos.
Compress=yes
```

Depois:

```bash
sudo systemctl restart systemd-journald
journalctl --disk-usage
```

O log próprio do pipeline de backup (`instance/logs/backup_sync.log`) já tem
rotação interna (`RotatingFileHandler`, 5 MB × 3 ficheiros). Para seguir a
app em tempo real:

```bash
journalctl -u astrotools.service -f
journalctl -u astrotools-maintenance.service --since "1 week ago"
```
- **Uptime Kuma** (auto-hospedado): possível instalar noutra máquina da rede
  local; mesma limitação de acessibilidade.

## Monitorização do pipeline de backup (`/backup/status.json`)

O endpoint `GET /backup/status.json` (exige autenticação e perfil de
administração) devolve um resumo JSON do pipeline de cópia em duas fases,
útil para monitorização externa (Uptime Kuma, scripts de vigilância na rede
local):

```json
{
  "running": false,
  "last_result": "Sucesso: 12 imagens verificadas no remoto.",
  "last_run": "25/12/2026 22:10:00",
  "counts": {"pending": 3, "uploaded": 40, "purged": 37},
  "rclone_installed": true,
  "disk_free_gb": 21.4,
  "last_session": {
    "id": 7,
    "status": "completed",
    "triggered_by": "ui",
    "started_at": "25/12/2026 22:05:00",
    "finished_at": "25/12/2026 22:10:00",
    "verified_files": 12,
    "copied_files": 12,
    "total_files": 12
  }
}
```

Campos: `running` (há tarefa de cópia em curso), `last_result`/`last_run`
(da última execução da Fase B), `counts` (imagens por enviar/já no remoto/
já purgadas localmente), `rclone_installed` (binário disponível na RPi),
`disk_free_gb` (espaço livre no disco da aplicação) e `last_session`
(resumo da última sessão de backup: ficheiros copiados/verificados e
janela temporal; `null` se ainda não houve sessões). Como o endpoint exige
sessão de admin, a monitorização externa precisa de credenciais próprias ou
de usar o cartão de saúde do dashboard (`/`) como alternativa.

## Verificação periódica do serviço (humano)

- `curl -s http://127.0.0.1:5000/healthz` — resposta imediata `{"status":"ok"}`.
- `curl -s http://127.0.0.1:5000/readyz` — inclui o estado da base de dados.
- `systemctl status astrotools.service` — estado e últimas linhas de log.
- `journalctl -u astrotools.service --since "1 hour ago"` — erros recentes.
- Cartão de saúde no dashboard (`/`): disco, kernel, TLE, tarefas em curso e
  último backup.

## Histórico de decisões

- 31/12/2026: adicionados os endpoints públicos `/healthz` (liveness sem BD) e
  `/readyz` (readiness com `SELECT 1`); o `scripts/healthcheck.py` passou a
  usar `/healthz` em vez de `/auth/login`; introduzida a housekeeping
  automática da BD (`scripts/maintenance.py` + timer semanal
  `astrotools-maintenance.timer`) e documentada a rotação do journald.
- 23/12/2026 (R3-3): escolhido o mecanismo nativo (timer + healthcheck) por não
  exigir serviços externos e cumprir o critério <5 min; `OnFailure=` e uptime
  externo documentados como complementos opcionais.