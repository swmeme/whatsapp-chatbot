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

O LLM é **global, do operador**. Cada negócio tem uma assinatura paga com o operador,
com plano e limites que cubram IA, WhatsApp, hospedagem, suporte e margem. O uso e os
custos são medidos por `business_slug`. O pagamento do plano pelo negócio é separado do
pagamento integral do serviço pelo cliente final.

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
- **Pagamentos:** no piloto econômico, cobrança manual/simplificada da assinatura e do
  serviço, com registro do estado de pagamento. Depois de validar a operação, integrar
  provedores separados para assinatura do negócio e checkout do cliente. Os valores de
  serviços pertencem ao negócio; a assinatura SaaS pertence ao operador. Não guardar
  dados de cartão.
- **Identidade do tenant:** `business_slug` é a chave interna estável do negócio, presente
  em dados e jobs para manter isolamento e calcular uso/custos.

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
- alertas operacionais configuráveis pelo dono (por exemplo: cliente vai atrasar,
  cancelamento, novo agendamento ou pedido de atendimento humano; falha de pagamento só
  entra quando a automação de pagamentos existir).

Regras:

- ferramentas do dono só existem para `owner_wa_id`;
- ferramentas do cliente nunca aceitam agendamento de outro cliente;
- toda ação do dono é auditável;
- o dono não recebe resposta de atendimento destinada ao cliente;
- o dono define quais eventos geram alertas, canal e preferências disponíveis;
- alertas seguem janela de 24h ou template aprovado, têm deduplicação e registro de envio;
- alertas não fazem o bot enviar ao dono a resposta de atendimento destinada ao cliente.

## 4. Credenciais e onboarding

### Hoje (piloto)

- Um app Meta; um token global ou por empresa via `whatsapp_token_env`.
- Service account Google global, com a agenda de cada negócio compartilhada.
- Uma chave LLM global.
- Configuração por YAML/CLI feita pelo operador.
- Cobrança da assinatura do negócio pode ser manual no piloto; o cliente paga o valor
  integral do serviço, com confirmação/registro manual ou fluxo simplificado.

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
- A assinatura do negócio financia o SaaS; no piloto, pode ser cobrada manualmente. O
  pagamento integral do cliente é destinado ao negócio; a liquidação automatizada e as
  taxas do provedor serão definidas na etapa de escala.

## 7. Fases

### Fase 0 — Hardening (concluída neste ciclo)

- token de WhatsApp por empresa via `whatsapp_token_env`;
- opt-out/opt-in de marketing;
- retenção automática no worker;
- backup SQLite por CLI;
- exportação completa por CLI;
- limpeza de evento Google quando o cancelamento falha na exclusão.

**Critério de aceite:** testes verdes, migração aplicada, documentação atualizada.

### Fase 1 — Modo dono, alertas e pagamento manual

- rotear por `owner_wa_id`;
- prompt e ferramentas do dono;
- agenda do dia, remarcar/cancelar em nome do cliente, bloquear horário, resumo e consumo;
- deixar o dono definir quais alertas operacionais quer receber, começando por avisos de
  atraso, cancelamentos e pedidos de atendimento humano;
- pagamento configurável (`none`, `optional`, `required`), com Pix/link ou no local e
  confirmação manual pelo dono;
- testes de permissão: cliente não acessa ferramenta de dono; dono não vaza outro negócio.

**Implementado:** lembretes de 24h/30min, confirmação de presença, aviso de atraso,
preferências/log de alertas, roteamento do dono, ferramentas operacionais e confirmação
manual de pagamento.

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

### Fase 3 — Piloto econômico e validação comercial

- piloto com até 3 negócios, onboarding manual e infraestrutura enxuta;
- cobrar a assinatura do negócio manualmente/simplificadamente;
- cobrar o valor integral do serviço do cliente por um fluxo simples acordado com o
  negócio; registrar pagamento e só confirmar após validação do dono/operador;
- dados autorizados e contratos mínimos;
- medir respostas, agendamentos pagos, handoffs, falhas, custos, margem e disposição a
  pagar;
- ajustar prompt, horários e políticas.

**Critério para avançar:** pelo menos um negócio usando por 30 dias, fluxo confiável,
custos e margem conhecidos e sinais de que negócios pagariam para continuar.

### Fase 4 — Automação de pagamentos para escalar

- integrar cobrança recorrente da assinatura SaaS e checkout integral do cliente;
- definir provedor, liquidação, taxas, reembolsos, expiração de reserva e conciliação;
- confirmar agendamento apenas após confirmação de pagamento;
- webhooks idempotentes e estados pendente, recusado, expirado, estornado e reembolsado;
- alertas de falha de pagamento passam a existir nesta fase.

**Critério de aceite:** pagamentos reconciliados de ponta a ponta sem confirmação duplicada
ou reserva confirmada sem pagamento.

### Fase 5 — Controle para o dono

- painel/inbox responsivo (PWA) ou app;
- assumir conversa, pausar bot, editar serviços/horários;
- agenda, falhas e consumo;
- onboarding mais simples.

**Critério de aceite:** dono resolve o dia a dia sem pedir suporte para tarefas comuns.

### Fase 6 — Crescimento

- lembretes 24h/algumas horas antes;
- reativação com opt-in e intervalos por serviço;
- templates aprovados;
- relatório semanal;
- pagamentos completos adicionais e políticas comerciais, se necessários.

**Critério de aceite:** lembretes e reativação reduzem faltas sem aumentar reclamações ou
bloqueios.

### Fase 7 — SaaS

- autenticação, autosserviço e gestão de planos/cobrança recorrente já validados no piloto;
- self-service;
- PostgreSQL, RLS, múltiplos workers;
- observabilidade, suporte e status.

**Critério de aceite:** cliente entra, configura e paga sem intervenção manual.

### Fase 8 — Escala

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

## 10. Próximos objetivos de estruturação

- Definir planos, limites, preço, eventual período de teste, inadimplência e cancelamento
  da assinatura do negócio.
- No piloto, operacionalizar cobrança manual/simplificada da assinatura e pagamento
  integral do serviço, com registro e confirmação pelo dono/operador.
- Após validar o piloto, escolher e integrar provedores para assinatura SaaS e checkout,
  incluindo estados, expiração, cancelamento, reembolso e conciliação.
- Definir critérios objetivos para escalar: retenção dos negócios, margem, conversão,
  confiabilidade operacional e carga de suporte.
- Implementar alertas configuráveis pelo dono: catálogo de eventos, preferências, canal,
  deduplicação, janela/template e trilha de envio. Incluir aviso de atraso como primeiro
  evento, sem limitar a lista a ele.
- Garantir isolamento de negócio e papéis antes de disponibilizar painel multiempresa.
- Fechar onboarding, credenciais e suporte para o piloto.
- Depois de validar o fluxo principal, priorizar painel/inbox, lembretes, voz, RAG,
  marketplace e aplicativo nativo conforme demanda real.
