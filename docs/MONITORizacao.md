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

## Verificação periódica do serviço (humano)

- `systemctl status astrotools.service` — estado e últimas linhas de log.
- `journalctl -u astrotools.service --since "1 hour ago"` — erros recentes.
- Cartão de saúde no dashboard (`/`): disco, kernel, TLE, tarefas em curso e
  último backup.

## Histórico de decisões

- 23/12/2026 (R3-3): escolhido o mecanismo nativo (timer + healthcheck) por não
  exigir serviços externos e cumprir o critério <5 min; `OnFailure=` e uptime
  externo documentados como complementos opcionais.