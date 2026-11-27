# Recepcionista virtual de WhatsApp

MVP de recepcionista virtual para barbearias, salões e manicures. O projeto está sendo
implementado por etapas; esta é a base inicial.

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
```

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

## Docker Compose

```bash
cp .env.example .env
docker compose up --build
```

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
- [ ] Worker de processamento e envio de mensagens
- [ ] Google Calendar e agendamentos
- [ ] Agente e ferramentas
- [ ] Memória, transferência humana e envio
- [ ] Limites de custo, antispam e LGPD
- [ ] Simulador, deploy e documentação final
