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
- [ ] Cadastro de negócio e CLI
- [ ] Persistência, fila e webhook do WhatsApp
- [ ] Google Calendar e agendamentos
- [ ] Agente e ferramentas
- [ ] Memória, transferência humana e envio
- [ ] Limites de custo, antispam e LGPD
- [ ] Simulador, deploy e documentação final
