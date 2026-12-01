# Plano do produto SaaS

> Documento de direção. Complementa [`AXIOMAS.md`](AXIOMAS.md). Nenhuma fase abaixo
> autoriza atalhos de segurança, LGPD ou verdade do atendimento.

## 1. Visão

Um backend multiempresa, operado por uma única instância, que atende vários negócios de
beleza. Cada negócio tem:

- seu próprio número de WhatsApp (chip/contato oficial do negócio);
- sua própria agenda Google;
- seu próprio `owner_wa_id` (o dono, usando o WhatsApp pessoal);
- seus próprios serviços, profissionais e horários.

O mesmo número do negócio atende **clientes** e **dono**. O roteamento é feito pelo
remetente:

- `wa_id == owner_wa_id` → assistente do dono;
- qualquer outro `wa_id` → bot de atendimento ao cliente;
- futuramente, números de funcionários → permissões específicas.

O LLM é **global, do operador**. Cada negócio não precisa de assinatura própria; o custo é
medido e limitado por `business_slug`. O que cada negócio precisa é de WhatsApp e agenda.

Referência de produto: Prit (agenda, lembretes, cobrança, app). Não copiar código; usar
como benchmark de experiência e operação.

## 2. Arquitetura alvo

```text
WhatsApp Cloud API
        │ webhook assinado
        ▼
FastAPI ──► banco/fila ──► worker
                              │
                              ├── Router de papel (dono/cliente)
                              ├── Agente do cliente
                              ├── Agente do dono
                              ├── Agente de agendamento (ferramentas)
                              ├── Agente de recaptação (jobs)
                              └── Google Calendar / Meta / LLM
```

### Componentes

- **API:** webhook, health, futura API do painel.
- **Worker:** fila, agentes, ferramentas, envio, retenção, limpeza.
- **Banco:** SQLite no piloto; PostgreSQL quando houver múltiplos workers ou volume.
- **Fila:** tabela `jobs`; futuramente `FOR UPDATE SKIP LOCKED` no Postgres.
- **Configuração:** YAML + CLI no piloto; banco + painel no SaaS.
- **Credenciais:** variável de ambiente por negócio agora; cofre cifrado depois.

## 3. Agentes e responsabilidades

Não é necessário um LLM separado para cada função. O importante é separar
**responsabilidades, prompts, ferramentas e permissões**.

| Agente | Função | Acesso |
|---|---|---|
| Router/orquestrador | decide dono x cliente x funcionário | nenhum dado além do necessário |
| Atendimento ao cliente | conversa, serviços, agenda, handoff | ferramentas do próprio cliente |
| Assistente do dono | agenda do dia, remarcar, bloquear, resumo, consumo | ferramentas do negócio |
| Agendamento | executa disponibilidade, criação, remarcação, cancelamento | domínio de agenda |
| Recaptação | identifica inativos e envia template com opt-in | somente leitura + envio aprovado |
| Handoff | transfere para humano e alerta o dono | estado da conversa |

### Ferramentas do dono (fase 1 do modo dono)

- `list_today_appointments`
- `list_appointments` por período
- `find_customer_appointments` por nome/telefone
- `reschedule_appointment` em nome de um cliente
- `cancel_appointment` em nome de um cliente
- `block_time` na agenda
- `pause_bot` / `resume_bot`
- `get_usage` (tokens/custo do dia)
- `get_daily_summary`

Regras:

- ferramentas do dono só existem para `owner_wa_id`;
- ferramentas do cliente nunca aceitam agendamento de outro cliente;
- toda ação do dono é auditável;
- o dono não recebe resposta de “cliente”; ele recebe resposta operacional.

## 4. Credenciais e onboarding

### Hoje (piloto)

- Um app Meta; um token global ou por empresa via `whatsapp_token_env`.
- Service account Google global, com a agenda de cada negócio compartilhada.
- Uma chave LLM global.
- Configuração por YAML/CLI feita pelo operador.

### Próxima fase (multiempresa assistido)

- Token da Meta por negócio, resolvido por variável de ambiente dedicada
  (`WHATSAPP_TOKEN_EMPRESA`) ou cofre cifrado.
- Um app Meta/Tech Provider para todos os clientes, evitando um app secreto por cliente.
- Onboarding assistido: Embedded Signup da Meta + OAuth do Google + formulário interno.
- Validação de que o número pertence ao negócio e de que a agenda foi compartilhada.

### SaaS self-service

- Login do dono, múltiplos usuários, planos e cobrança.
- Onboarding guiado no navegador/celular.
- Painel para assumir conversas, editar serviços, horários e profissionais.
- Isolamento por tenant com RLS no PostgreSQL e testes de vazamento entre negócios.

## 5. Segurança e LGPD

- Segredos nunca no Git; `.env` local e cofre no deploy.
- Tokens por negócio cifrados em repouso na fase SaaS.
- Logs sem telefone, nome ou conteúdo.
- Exclusão/exportação por comando e por CLI.
- Opt-out de marketing persistido e respeitado.
- Retenção automática no worker.
- Backup diário com teste de restauração.
- Subprocessadores documentados: Meta, Google, VPS, LLM.
- DPA, aviso de privacidade e contratos antes de dados reais de clientes.

## 6. Custos e modelo comercial

- LLM global do operador; orçamento diário por negócio.
- Alertas em 25/50/80/100%.
- Meta cobra por conversa/mensagem/template conforme a tabela vigente.
- Google Calendar dentro da cota gratuita na maioria dos casos.
- VPS pequena no piloto.
- Métrica central: **custo de IA por agendamento** e **custo por negócio ativo**.
- Preço precisa cobrir LLM + Meta + hospedagem + suporte + margem.

## 7. Fases

### Fase 0 — Hardening (concluída neste ciclo)

- token de WhatsApp por empresa via `whatsapp_token_env`;
- opt-out/opt-in de marketing;
- retenção automática no worker;
- backup SQLite por CLI;
- exportação completa por CLI;
- limpeza de evento Google quando o cancelamento falha na exclusão.

**Critério de aceite:** testes verdes, migração aplicada, documentação atualizada.

### Fase 1 — Modo dono no mesmo número

- rotear por `owner_wa_id`;
- prompt e ferramentas do dono;
- agenda do dia, remarcar/cancelar em nome do cliente, bloquear horário, resumo e consumo;
- testes de permissão: cliente não acessa ferramenta de dono; dono não vaza outro negócio.

**Critério de aceite:** dono conversa com o chip do negócio e executa as operações sem
usar YAML/banco.

### Fase 2 — Credenciais e onboarding multiempresa

- token real por negócio;
- app Meta/Tech Provider ou fluxo manual documentado;
- CLI/planilha de onboarding;
- validação de número, agenda e dono;
- criptografia de credenciais.

**Critério de aceite:** segundo negócio configurado sem alterar código e sem misturar
dados.

### Fase 3 — Piloto assistido

- 1 a 3 negócios reais;
- dados autorizados e contratos mínimos;
- medir respostas, agendamentos, handoffs, falhas e custo;
- ajustar prompt, horários e políticas.

**Critério de aceite:** pelo menos um negócio usando por 30 dias com métricas claras.

### Fase 4 — Controle para o dono

- painel/inbox responsivo (PWA) ou app;
- assumir conversa, pausar bot, editar serviços/horários;
- agenda, falhas e consumo;
- onboarding mais simples.

**Critério de aceite:** dono resolve o dia a dia sem pedir suporte para tarefas comuns.

### Fase 5 — Crescimento

- lembretes 24h/algumas horas antes;
- reativação com opt-in e intervalos por serviço;
- templates aprovados;
- relatório semanal;
- cobrança/sinal.

**Critério de aceite:** lembretes e reativação reduzem faltas sem aumentar reclamações ou
bloqueios.

### Fase 6 — SaaS

- autenticação, planos, cobrança, trial;
- self-service;
- PostgreSQL, RLS, múltiplos workers;
- observabilidade, suporte e status.

**Critério de aceite:** cliente entra, configura e paga sem intervenção manual.

### Fase 7 — Escala

- exclusão de intervalo no PostgreSQL (`tstzrange` + `btree_gist`);
- locks de banco;
- fila com `SKIP LOCKED`;
- cache, rate limits e métricas;
- revisão de custo e margem.

## 8. Métricas

- mensagens recebidas/enviadas;
- taxa de conversão em agendamento;
- faltas e cancelamentos;
- tempo de resposta;
- taxa de handoff;
- custo de LLM por conversa e por agendamento;
- custo Meta por negócio;
- opt-out e reclamações;
- uptime, fila parada, falhas de agenda.

## 9. Riscos e decisões abertas

- Meta: verificação, templates, limites e política de mensagens.
- Número do dono x número do bot: o dono precisa de outro número para conversar com o chip.
- Um app Meta para todos ou um app por cliente; Tech Provider resolve melhor.
- Modelo de preço e margem.
- Quando migrar para PostgreSQL.
- Quando o dashboard entra.
- Quem faz o suporte ao dono no piloto.

## 10. Não objetivos agora

- app nativo Android/iOS;
- pagamentos completos;
- RAG;
- voz;
- marketplace;
- cobrança automática;
- painel sofisticado antes do piloto.
