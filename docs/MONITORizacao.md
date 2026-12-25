# Monitorização mínima do AstroTools (R3-3)

Procedimento operacional para detetar falhas do serviço em menos de 5 minutos
na Raspberry Pi. A aplicação já tem um cartão de saúde em `/` (dashboard, via
`app/health/service.py`); este documento cobre a deteção automática de falhas.

## Mecanismo escolhido: timer systemd + healthcheck (nativo na RPi)

- **Script:** `scripts/healthcheck.py` — verifica o estado systemd do serviço
  (`systemctl is-active astrotools.service`) e a resposta HTTP de
  `/auth/login` (200 esperado).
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

- **UptimeRobot** (gratuito, externo): monitorizar `http://<ip-rpi>:5000/auth/login`
  com intervalo de 5 minutos; alerta por email/app. Só é útil se a RPi estiver
  acessível externamente (ou via túnel); caso contrário, manter apenas o
  mecanismo nativo acima.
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

- `systemctl status astrotools.service` — estado e últimas linhas de log.
- `journalctl -u astrotools.service --since "1 hour ago"` — erros recentes.
- Cartão de saúde no dashboard (`/`): disco, kernel, TLE, tarefas em curso e
  último backup.

## Histórico de decisões

- 23/12/2026 (R3-3): escolhido o mecanismo nativo (timer + healthcheck) por não
  exigir serviços externos e cumprir o critério <5 min; `OnFailure=` e uptime
  externo documentados como complementos opcionais.