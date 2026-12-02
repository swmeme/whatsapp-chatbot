# Recepcionista virtual de WhatsApp

MVP de recepcionista virtual para barbearias, salões e manicures. O projeto está sendo
implementado por etapas; esta é a base inicial.

> **Antes de mudar arquitetura, escopo ou regra de negócio, leia
> [`docs/AXIOMAS.md`](docs/AXIOMAS.md).** Ele registra as decisões e os limites do projeto.
> O plano de evolução para SaaS, modo dono e multiempresa está em
> [`docs/PLANO_SAAS.md`](docs/PLANO_SAAS.md). O passo a passo visual de teste está em
> [`docs/manual/index.html`](docs/manual/index.html).

## Requisitos

- Python 3.12
- Docker e Docker Compose (para deploy)
- Linux na VPS

## Rodar localmente

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

Em outro terminal, suba o worker que envia as mensagens da fila:

```bash
python -m app.worker
```

Verificação:

```bash
curl http://127.0.0.1:8000/health
pytest
ruff check .
ruff format --check .
mypy app
```

## Cadastro do negócio

Cada negócio é descrito em um arquivo YAML validado antes de ser instalado. O modelo
completo está em [`examples/barbearia.yaml`](examples/barbearia.yaml).

```bash
# Só valida, sem gravar
python -m app.cli business validate examples/barbearia.yaml

# Valida e instala em BUSINESS_CONFIG_DIR
python -m app.cli business import examples/barbearia.yaml

# Atualiza um negócio já instalado
python -m app.cli business import examples/barbearia.yaml --replace

# Lista os negócios instalados
python -m app.cli business list

# Cria um YAML inicial para um novo negócio
python -m app.cli business init

# Verifica credenciais, tokens e riscos antes do teste
python -m app.cli business doctor
```

## Teste prático sem WhatsApp

O simulador chama o agente direto e imprime a resposta, sem enviar pela Meta:

```bash
python -m app.cli business simulate \
  --business barbearia-do-joao \
  --wa-id 5511888888888 \
  --message "Oi, quais serviços vocês têm?"
```

Para simular o dono:

```bash
python -m app.cli business simulate \
  --business barbearia-do-joao \
  --wa-id 5511999999999 \
  --as owner \
  --message "Qual a agenda de hoje?"
```

O teste real pelo WhatsApp exige túnel HTTPS, webhook configurado na Meta e o worker
rodando. O manual visual em [`docs/manual/index.html`](docs/manual/index.html) tem o
passo a passo completo.

Os arquivos instalados ficam em `BUSINESS_CONFIG_DIR` (padrão `./config/businesses`) e
não são versionados, porque contêm identificadores do negócio. O YAML define:

- identidade: `slug`, `display_name`, fuso, moeda e endereço;
- WhatsApp: `phone_number_id` e `owner_wa_id`;
- Google Agenda: `google_calendar_id` (opcional em desenvolvimento);
- textos: nome da assistente, boas-vindas, transferência e template de alerta ao dono;
- horários do negócio e de cada profissional, com intervalos sem sobreposição;
- serviços com duração, preço em centavos e profissionais habilitados;
- regras de agenda: intervalo de slots, buffer, antecedência mínima e janela máxima.

A validação rejeita slugs inválidos, fusos desconhecidos, horários sobrepostos,
profissionais ou serviços duplicados, referências a profissionais inexistentes e
`phone_number_id`/agenda repetidos entre negócios.

### Agenda por profissional

O MVP usa **uma Google Agenda por negócio**. Cada evento carrega o `professional_id` e o
`appointment_id`. O conflito é calculado por profissional, então dois clientes podem
ocupar o mesmo horário desde que sejam atendidos por profissionais diferentes. Eventos
criados fora do bot, sem essas marcações, bloqueiam o horário para todos. Se o negócio
crescer, a separação em uma agenda por profissional não muda o domínio da aplicação.

## Google Calendar

Configuração:

1. Crie um projeto no Google Cloud e ative a **Google Calendar API**.
2. Crie uma **service account** e baixe o JSON da chave.
3. Compartilhe a agenda do negócio com o e-mail da service account, com permissão para
   **alterar eventos**.
4. No `.env`, defina `GOOGLE_SERVICE_ACCOUNT_FILE` com o caminho do JSON, ou
   `GOOGLE_SERVICE_ACCOUNT_JSON` com o conteúdo bruto ou em base64.
5. No YAML do negócio, informe `google_calendar_id`.

Regras implementadas:

- uma agenda por negócio;
- cada evento leva `appointment_id`, `professional_id` e `business_slug` nas propriedades
  privadas;
- conflito é calculado por profissional; evento externo sem marcação bloqueia todos;
- trava por profissional, índice único para início exato e rechecagem no momento da
  criação/remarcação;
- falha do Google cancela a reserva local e retorna erro — nunca confirma um horário que
  não existe na agenda;
- cancelar remove o evento; remarcar atualiza o evento;
- horários ficam em UTC no banco e são exibidos no fuso do negócio.

O serviço de agenda está em `app/services/appointments.py` e o cliente Google em
`app/services/google_calendar.py`. A simulação e os testes usam um calendário fake, sem
credenciais reais.

## Webhook do WhatsApp

Endpoints:

- `GET /webhooks/whatsapp`: responde ao desafio de verificação da Meta usando
  `WHATSAPP_VERIFY_TOKEN`.
- `POST /webhooks/whatsapp`: valida `X-Hub-Signature-256` com `WHATSAPP_APP_SECRET` e
  grava mensagens e status recebidos.

Garantias implementadas:

- assinatura HMAC-SHA256 obrigatória; sem segredo configurado o endpoint falha fechado
  com `503`;
- limite de tamanho do corpo (`MAX_WEBHOOK_BODY_BYTES`, padrão 1 MB);
- idempotência por identificador da Meta: reentregas não duplicam eventos nem jobs;
- mensagens de números desconhecidos são registradas como `unrouted` e não entram na fila;
- status de entrega/leitura são registrados, mas não geram job;
- a resposta é rápida; o processamento acontece em um worker separado pela fila
  persistente na tabela `jobs`.

Migrações:

```bash
alembic upgrade head   # aplica o schema
alembic current        # mostra a revisão ativa
```

O container da API executa `alembic upgrade head` antes de subir o servidor.

## Worker e envio de mensagens

O worker é um processo separado que consome a tabela `jobs` e chama a Cloud API:

```bash
python -m app.worker
```

Regras implementadas:

- **Janela de 24 horas**: resposta em texto livre só é enfileirada se o cliente enviou
  mensagem nas últimas 24 horas. Fora da janela, é obrigatório usar um template aprovado.
  A janela é rechecada no momento do envio, porque o job pode esperar na fila.
- **Retry com backoff exponencial**: erros de rede, `429` e `5xx` voltam para a fila com
  atraso crescente, até `WORKER_MAX_ATTEMPTS`.
- **Dead-letter**: ao esgotar as tentativas ou em erro permanente (`400`, payload inválido,
  janela fechada, token ausente), o job fica com status `failed` e `last_error` para
  inspeção. Nada é descartado silenciosamente.
- **Idempotência**: cada envio usa uma `dedupe_key`; repetir a mesma resposta não cria dois
  jobs.
- **Sem PII nos logs**: o worker registra `business_slug`, `job_id` e o id da mensagem do
  provedor, nunca o telefone ou o texto do cliente.

O token é resolvido por negócio pelo campo `whatsapp_token_env` do YAML. O padrão é
`WHATSAPP_ACCESS_TOKEN`; para várias empresas, defina variáveis como
`WHATSAPP_TOKEN_EMPRESA_A` e `WHATSAPP_TOKEN_EMPRESA_B` no ambiente e aponte cada YAML para
a variável certa. O App Secret continua sendo de um único app Meta (modelo Tech Provider).
A evolução é guardar o token cifrado no banco, com rotação.

## Agente e ferramentas

O worker também processa as mensagens recebidas. O agente usa tool calling e só responde
com dados reais do YAML, do banco e da agenda.

Configuração do LLM:

```env
LLM_API_KEY=...
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4.1-mini
LLM_MAX_TOKENS=600
LLM_MAX_TOOL_ROUNDS=4
LLM_HISTORY_MESSAGES=20
```

O cliente é compatível com a API da OpenAI; para DeepInfra ou outro provedor compatível,
basta trocar `LLM_BASE_URL`, `LLM_MODEL` e a chave. Sem chave configurada, jobs de entrada
falham com `llm_not_configured` — o worker continua enviando o que já está na fila.

Ferramentas disponíveis:

- `list_services`;
- `list_availability`;
- `list_my_appointments`;
- `book_appointment`;
- `reschedule_appointment`;
- `cancel_appointment`;
- `confirm_appointment`;
- `notify_late`;
- `transfer_to_human`.

Garantias:

- o `wa_id` do cliente vem do contexto, nunca do LLM;
- remarcar/cancelar só funciona para agendamento do próprio cliente;
- confirmação só depois do retorno de sucesso da ferramenta;
- data e hora calculadas pelo servidor;
- máximo de 3 opções de horário por resposta;
- memória limitada às últimas `LLM_HISTORY_MESSAGES` mensagens; quando a conversa passa
  de `SUMMARY_MIN_MESSAGES`, o worker gera um resumo com o LLM e o inclui no prompt;
- texto do cliente é tratado como dado, não como instrução (defesa contra prompt
  injection).

### Handoff e alerta ao dono

Quando o agente chama `transfer_to_human`:

1. a conversa passa para o estado `human` e o bot para de responder;
2. o cliente recebe `handoff_message`;
3. o dono recebe um alerta.

Se `owner_alert_template` estiver configurado, o alerta usa esse template com **quatro
parâmetros de corpo**, nesta ordem: nome do negócio, nome do cliente, motivo e WhatsApp do
cliente. O template precisa estar aprovado na Meta. Sem template, o worker tenta enviar
texto livre ao dono, o que só funciona se a janela de 24h do dono estiver aberta.

## Lembretes, atrasos e alertas

**Lembretes automáticos**

- ao meio-dia do dia anterior, para agendamentos do dia seguinte;
- 30 minutos antes do horário.

O worker verifica a agenda periodicamente (`REMINDER_POLL_INTERVAL_SECONDS`, padrão 60s).
Cada lembrete é enfileirado uma única vez por agendamento.

Se `reminder_day_before_template` ou `reminder_30m_template` estiverem configurados, o
envio usa template aprovado com **três parâmetros de corpo**:

1. nome do cliente;
2. nome do serviço;
3. data/hora amigável.

Sem template, o worker tenta texto livre. Fora da janela de 24h, o texto não é permitido;
o lembrete fica registrado como `window_closed`. Para produção, configure os templates.

**Respostas do cliente**

O prompt orienta o cliente a responder `CONFIRMO` ou avisar atraso. O agente então usa:

- `confirm_appointment`: registra a confirmação de presença;
- `notify_late`: registra minutos de atraso e alerta o dono.

O atraso não cancela o horário automaticamente; o dono decide o manejo.

**Alertas ao dono**

Os eventos padrão são:

| Evento | Padrão |
|---|---|
| novo agendamento | ligado |
| remarcação | ligado |
| cancelamento | ligado |
| atraso | ligado |
| pedido de humano | ligado |
| pagamento confirmado | desligado |
| falha de pagamento | desligado (só na automação) |

As preferências ficam em `owner_alert_preferences` e cada envio é registrado em
`owner_alert_logs`, com deduplicação. Alertas fora da janela de 24h exigem template
aprovado; sem template, ficam com status `window_closed`.

**Pagamentos**

O YAML aceita:

```yaml
payment_mode: none        # none | optional | required
pay_now_discount_percent: 10
pix_key: "chave-pix-do-negocio"
payment_link: ""
```

- `none`: agendamento sem pagamento antecipado;
- `optional`: o cliente escolhe pagar agora com desconto ou no local;
- `required`: o cliente precisa escolher uma das opções.

No agendamento, o agente pergunta a escolha e envia `payment_choice` (`now` ou `local`).
Com `now`, o valor recebe o desconto configurado e o agente devolve Pix ou link. O dono
confirma o recebimento com a ferramenta `confirm_payment`. Nenhum cartão, CVV ou senha
passa pelo bot.

O exemplo `examples/barbearia.yaml` vem com `payment_mode: none`; ative quando o negócio
tiver Pix/link definido.

## Modo dono

O mesmo número do bot atende clientes e dono. A diferença é o remetente:

- `owner_wa_id` → assistente operacional do dono;
- qualquer outro número → atendimento ao cliente.

O dono conversa com o chip do negócio usando o **WhatsApp pessoal dele**. Ferramentas do
dono:

- `list_today_appointments`
- `list_appointments`
- `get_daily_summary`
- `confirm_payment`
- `set_alert_preference`
- `list_alert_preferences`
- `get_usage`
- `cancel_appointment` / `reschedule_appointment` (qualquer agendamento do negócio)

Ferramentas de dono são bloqueadas para clientes. O dono não recebe resposta destinada ao
cliente; recebe resposta operacional.

## Limites, antispam e LGPD

**Orçamento de LLM**

- `LLM_DAILY_TOKEN_LIMIT` limita os tokens por negócio por dia.
- `LLM_DAILY_COST_LIMIT_USD` é opcional; o custo é estimado com
  `LLM_INPUT_COST_PER_1M_USD` e `LLM_OUTPUT_COST_PER_1M_USD`.
- Alertas em **25%, 50%, 80% e 100%**, enviados uma vez por dia e por faixa.
  Se `BUDGET_ALERT_TEMPLATE` estiver configurado, o alerta usa um template aprovado com
  quatro parâmetros de corpo: negócio, percentual, tokens usados e limite. Sem template,
  tenta texto livre (só funciona com a janela do dono aberta) e registra o alerta.
- Ao chegar a 100%, novas chamadas ao LLM são bloqueadas e a conversa vai para humano.

**Antispam**

- `ANTISPAM_MAX_MESSAGES_PER_MINUTE` limita mensagens de um mesmo cliente na janela
  configurada.
- A mensagem excedente é registrada com `outcome=rate_limited`, mas **não** entra na fila
  do agente, evitando custo e loop.

**LGPD por comando**

Comandos reconhecidos no WhatsApp:

- `apagar meus dados` / `excluir meus dados` / `/lgpd excluir`;
- `exportar meus dados` / `/lgpd exportar`;
- `parar mensagens` / `sair da lista` / `/opt-out`;
- `quero receber` / `/opt-in`.

A exclusão remove mensagens, conversa, agendamentos, eventos de webhook e jobs daquele
cliente. Agendamentos futuros são cancelados na agenda; se o Google falhar, um job de
`calendar_cleanup` é criado para tentar remover o evento depois. A exportação devolve um
JSON com conversa, mensagens e agendamentos; se ficar grande demais para uma mensagem, é
truncada. Para a versão completa:

```bash
python -m app.cli maintenance export --business barbearia-do-joao --wa-id 5511999999999
```

O opt-out é de **marketing/reativação**. O cliente ainda pode iniciar uma conversa
transacional; o pedido fica registrado em `marketing_opt_out_at`.

**Retenção**

O worker executa a retenção automaticamente a cada `RETENTION_INTERVAL_HOURS` (padrão 24h).
Também é possível rodar manualmente:

```bash
python -m app.cli maintenance purge --days 365
```

Remove mensagens, eventos de webhook e conversas antigas conforme
`DATA_RETENTION_DAYS`. Agendamentos são preservados como registro do negócio; a exclusão
individual remove os dados do cliente.

**Backup**

```bash
python -m app.cli maintenance backup
```

Gera um arquivo consistente em `backups/`. O diretório é ignorado pelo Git. Teste a
restauração periodicamente e mantenha uma cópia fora da VPS.

## Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

O Compose sobe três serviços: `api`, `worker` e `caddy`. A API aplica as migrações; o
worker espera a API ficar saudável e então começa a consumir a fila.

Para produção, configure `DOMAIN` com um domínio público apontando para a VPS. O Caddy
emite e renova o certificado HTTPS automaticamente. Em `localhost`, o Caddy usa sua
autoridade local e o navegador pode exibir aviso de certificado.

## Segurança

- `.env` não é versionado; use `.env.example` como referência.
- Segredos e credenciais ficam fora do repositório.
- O health check não expõe dados de clientes.
- A documentação `/docs` é desativada quando `APP_ENV=production`.

## Situação

- [x] Estrutura inicial, configuração, logs e `/health`
- [x] Cadastro de negócio em YAML e CLI
- [x] Persistência, fila e webhook idempotente do WhatsApp
- [x] Worker de envio, janela de 24h, retry/backoff e dead-letter
- [x] Google Calendar e agendamentos
- [x] Agente, ferramentas e processamento de mensagens recebidas
- [x] Memória por janela, transferência humana e alerta ao dono
- [x] Resumo de conversa, limites de custo, antispam e LGPD
- [x] Hardening: opt-out, retenção automática, backup, exportação completa e limpeza Google
- [x] Lembretes de 24h/30min, confirmação de presença, atraso e alertas ao dono
- [x] Modo dono no mesmo número e ferramentas operacionais
- [x] Pagamento configurável e confirmação pelo dono
- [x] Simulador local, `business init` e `business doctor`
- [ ] Credenciais e onboarding multiempresa
- [ ] Simulador, deploy e documentação final
- [ ] Dashboard web responsivo para o dono
- [ ] SaaS self-service com login e cobrança
