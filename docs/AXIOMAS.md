# Axiomas do projeto

> **Recepcionista virtual de WhatsApp para negócios de beleza**
> Documento vivo. Última atualização: **01/12/2026**.
>
> Plano de evolução para SaaS, modo dono e multiempresa: [`PLANO_SAAS.md`](PLANO_SAAS.md).
>
> Este arquivo é a constituição do projeto. Se uma decisão futura contrariar um axioma,
> a discussão vem antes da mudança — e o documento é atualizado junto.
>
> Ordem de precedência: **lei/LGPD > axiomas > escopo da fase > preferência técnica**.

---

## 1. Propósito

Construir um MVP de recepcionista virtual de WhatsApp para pequenos negócios de beleza,
começando por **barbearias, cabeleireiros e manicures**.

O problema: o dono atende enquanto corta cabelo, faz unha ou pinta, demora a responder e
perde cliente. O produto responde na hora, informa serviços e preços, agenda, remarca,
cancela e transfere para um humano quando necessário.

A promessa comercial é objetiva:

> “Recepcionista de WhatsApp que responde na hora, agenda, confirma, lembra o cliente e
> chama de volta quem sumiu.”

### Hipóteses comerciais (validar, não tratar como fato)

- Setup: **R$ 300–500**.
- Mensalidade: **R$ 197–397**.
- Piloto de 30 dias: **R$ 200**, com depoimento e permissão de caso de sucesso.
- Validação: 30 contatos → 8 demos → 2–3 pilotos pagos.
- Se não fechar nenhum piloto após 30 contatos, ajustar a oferta antes de programar mais.

### Ordem dos nichos

1. **Agora:** barbearias, cabeleireiros e manicures.
2. **Depois:** confeitarias e lojas de bolos (encomendas, orçamento, sinal).
3. **Só com casos de sucesso:** padarias, pizzarias e hamburguerias (cardápio, entrega,
   pagamento — muito mais complexo).

Não expandir de nicho antes de a fase 1 estar estável com clientes reais.

---

## 2. Axiomas não negociáveis

### Atendimento e verdade

1. **A assistente é virtual e se identifica como tal.** Nunca finge ser uma pessoa.
2. **Nunca inventar dados.** Preço, serviço, duração, endereço, horário, profissional e
   disponibilidade vêm do YAML, do banco, da agenda ou de ferramentas. Se não souber,
   diz que não sabe e transfere para humano.
3. **Nunca prometer horário sem criar o agendamento.** A confirmação só acontece depois
   que a ferramenta retornar sucesso.
4. **Nunca confirmar remarcação ou cancelamento sem a operação ter sido concluída.**
   Se a agenda falhar, o cliente não recebe “pronto”.
5. **Datas e horários são calculados pelo servidor.** O LLM não faz aritmética de data,
   fuso ou duração. Ele recebe slots prontos.
6. **Handoff humano sempre disponível.** Pedido explícito, reclamação, desconto, dúvida
   de saúde/pele, preço fora da tabela ou assunto fora do roteiro → transferir.
7. **Mensagens curtas, em português do Brasil**, tom simpático e profissional. Regra
   padrão: no máximo 3 frases e 1 emoji por mensagem.
8. **Pedir só o necessário.** Nunca solicitar documentos, senhas, dados bancários ou de
   cartão.
9. **Opt-out é sagrado.** Se o cliente pedir para parar, confirmar e registrar. Nunca
   enviar reativação para quem não deu opt-in.
10. **Não comentar assuntos fora do negócio.** Responder com educação e voltar ao
    atendimento.

### WhatsApp

11. **Somente API oficial da Meta (WhatsApp Cloud API).** Nunca Baileys, automação de
    navegador, WhatsApp Web ou biblioteca não oficial. O risco de banimento não é aceitável.
12. **Webhook idempotente e assinado.** Validar `X-Hub-Signature-256` com App Secret,
    responder rápido e processar fora do request.
13. **Nenhuma mensagem pode ser perdida.** Fila persistente, retry com backoff,
    dead-letter e inspeção humana do que falhou.
14. **Respeitar a janela de 24 horas.** Texto livre só dentro de 24h desde a última
    mensagem do cliente. Fora dela, somente template aprovado pela Meta.
15. **Mensagens iniciadas pela empresa são transacionais (`utility`)** quando ligadas a
    agendamento, confirmação, lembrete ou alerta. Marketing exige opt-in e categoria
    própria.
16. **Antispam e rate limit por número.** Não disparar em massa para desconhecidos.
    Reativação só para quem já conversou com o negócio.
17. **O alerta ao dono também é mensagem da empresa.** Fora da janela de 24h, usar
    template aprovado.
17a. **Alertas ao dono são configuráveis pelo dono.** Ele escolhe quais eventos
   operacionais deseja receber, como atraso, cancelamento, falha de pagamento, novo
   agendamento ou pedido de atendimento humano. Alertas respeitam janela/templates,
   deduplicação e registro de envio; não encaminham ao dono a resposta destinada ao cliente.

### Agenda e concorrência

18. **Uma Google Agenda por negócio**, acessada por service account com a agenda
    compartilhada. Sem OAuth por usuário nesta fase.
19. **Todo evento criado pelo bot carrega `appointment_id`, `professional_id` e
    `business_slug`** nas propriedades privadas.
20. **Paralelismo por profissional é permitido.** Dois clientes podem ocupar o mesmo
    horário se forem atendidos por profissionais diferentes.
21. **Nunca dois agendamentos para o mesmo profissional no mesmo intervalo.**
    Conflito é verificado por profissional, com trava, transação e rechecagem no momento
    da criação/remarcação.
22. **Evento externo sem marcação bloqueia todos.** Se o dono criar um evento manual na
    agenda, o bot não pode vender aquele horário para ninguém.
23. **Evento com marcação de um profissional bloqueia só aquele profissional.**
24. **Cancelar ou remarcar devolve o horário para a disponibilidade.**
25. **Se o Google Calendar falhar, não confirmar o agendamento.** O cliente deve ser
    transferido para humano ou receber uma mensagem de instabilidade; nunca um falso
    “confirmado”.
26. **Horário armazenado em UTC; exibido no fuso do negócio.** O fuso vem do YAML
    (`America/Sao_Paulo` por padrão).
27. **Regras de slot:** interseção entre horário do negócio e do profissional, intervalo
    de slot, buffer, antecedência mínima e janela máxima de antecedência.
28. **No futuro com PostgreSQL, usar exclusion constraint** (`tstzrange` + `btree_gist`)
    para proteger sobreposição no banco, além da checagem na aplicação.

### Dados, privacidade e LGPD

29. **Minimização de dados.** Coletar apenas nome, WhatsApp, serviço, profissional,
    horário e o necessário para o atendimento.
30. **Nenhum dado real de cliente antes do fechamento jurídico da LGPD.** Testes, demos,
    prints e vídeos usam dados fictícios.
31. **Segredos apenas em variáveis de ambiente ou cofre.** Nunca no git, no YAML, no
    chat, em prints ou em logs.
32. **Logs estruturados sem PII.** Nunca logar telefone, nome, texto de conversa ou
    payload completo com dados pessoais.
33. **Exclusão e exportação a pedido.** Comando de exclusão de dados pessoais e
    exportação para o titular, com registro de auditoria.
34. **Retenção definida e aplicada.** Não guardar conversa para sempre por inércia.
35. **LGPD técnica agora; contratos no final.** Aviso de privacidade, contrato
    controlador/operador, DPA, lista de subprocessadores, transferência internacional e
    resposta a incidentes ficam para o fechamento, com revisão jurídica.
36. **Subprocessadores conhecidos:** Meta, Google, provedor da VPS, provedor do LLM e
    serviços de e-mail/alerta que vierem a ser usados.
37. **Isolamento por negócio.** Toda consulta e todo job carregam `business_slug`; um
    negócio nunca lê ou altera dados de outro.

### Custo, LLM e segurança

38. **LLM é abstração, não dependência espalhada.** Um provedor configurável por ambiente,
    usando tool calling; trocar de provedor não deve reescrever o domínio.
39. **Tetos de tokens e custo por conversa, por dia e por negócio.** Alertas em
    **25%, 50%, 80% e 100%**; ao atingir 100%, parar de gerar e transferir para humano.
40. **Nenhum tier gratuito como única dependência de produção.** Free tier pode ser
    fallback, nunca a garantia.
41. **Provedor ainda em aberto.** Recomendação atual: OpenAI econômico em produção, ou
    DeepSeek via DeepInfra. Evitar a API oficial da DeepSeek com dados reais de clientes.
42. **OpenCode Go é ferramenta de desenvolvimento, não backend do bot.** A chave exposta
    foi revogada e nunca deve ser usada no produto.
43. **Texto do cliente é entrada não confiável.** Defesa contra prompt injection:
    ferramentas com allowlist, argumentos validados no servidor, nenhum segredo no
    prompt e nenhuma instrução do cliente acima das regras do sistema.
44. **Memória com janela + resumo.** Não enviar histórico infinito ao LLM.
45. **Nunca expor dados de outro cliente ou de outro negócio**, nem por resposta, nem por
    ferramenta, nem por log.

### Engenharia e operação

46. **Stack:** Python 3.12, FastAPI, Pydantic, SQLAlchemy async, Alembic, SQLite com WAL
    nesta fase, com caminho preparado para PostgreSQL.
47. **Deploy barato:** VPS pequena, Docker Compose, Caddy com HTTPS automático, volume
    `/data`. Sem Kubernetes, sem serviços desnecessários.
48. **API e worker separados.** A API responde rápido; o worker processa LLM, agenda e
    envio.
49. **Fila persistente no banco nesta fase.** Redis só entra se houver necessidade
    comprovada.
50. **Método de trabalho:** etapas pequenas, teste antes de concluir, commit por etapa,
    README atualizado. Nada é “pronto” sem `pytest`, `ruff` e `mypy`.
51. **Fakes para serviços externos nos testes.** Nunca usar credenciais reais em teste.
52. **Não copiar código de repositório sem licença.** MIT exige atribuição; “Other” ou
    sem licença não pode ser reaproveitado.
53. **Mudança de stack, exclusão de dados ou ação externa destrutiva exigem consulta
    prévia ao dono do projeto.**
54. **Repositório privado por enquanto.** Nada de dados, `.env`, configuração de cliente
    ou plano de negócio versionado.

---

## 3. Escopo da fase 1

### Dentro

- informar serviços, preços, duração, endereço e horário;
- consultar disponibilidade real;
- agendar, remarcar e cancelar;
- pagamento integral do serviço pelo cliente; no piloto, cobrança e confirmação podem ser
  manuais/simplificadas;
- assinatura paga do negócio; no piloto, cobrança pode ser manual/simplificada;
- alertas operacionais selecionados pelo dono, incluindo aviso de atraso;
- confirmar com resumo do agendamento;
- transferir para humano e alertar o dono;
- memória com janela e resumo;
- webhook idempotente, fila, worker e envio pela Cloud API;
- limites de custo, antispam e exclusão LGPD;
- logs estruturados sem PII;
- `/health`;
- simulador local e README para VPS Linux.

### Fora da fase 1

- automação de checkout, recorrência SaaS, liquidação e conciliação; validar manualmente no
  piloto antes de automatizar;
- áudio/voz (Whisper/ElevenLabs);
- lembretes automáticos e reativação;
- relatório semanal ao dono;
- dashboard web;
- SaaS self-service com login e cobrança;
- RAG com pgvector;
- Stripe;
- agenda por profissional separada;
- aplicativo nativo Android/iOS.

Esses itens são direção futura, não compromisso da fase atual.

---

## 4. Arquitetura

```text
Cliente WhatsApp
      │
      ▼
Meta Cloud API ──webhook assinado──▶ FastAPI
                                      │
                                      ├── valida HMAC
                                      ├── grava evento idempotente
                                      └── enfileira job
                                             │
                                             ▼
                                      SQLite (WAL)
                                             │
                                             ▼
                                          Worker
                                      ├── LLM + ferramentas
                                      ├── Google Calendar
                                      └── envio pela Meta
```

- **API:** recebe webhook, valida, persiste e responde rápido.
- **Banco:** configuração operacional, eventos, fila, conversas, agendamentos.
- **Worker:** processa jobs, chama LLM, agenda e envia mensagens.
- **Configuração do negócio:** YAML validado e instalado por CLI.
- **Google Agenda:** uma por negócio, via service account.
- **Sem n8n:** o plano original sugeria n8n; a decisão é código Python pela testabilidade,
  versionamento, controle de custo e ausência de lock-in de low-code.

### Números e papéis

- Cada negócio tem **seu próprio número** de bot (chip/contato oficial).
- O dono conversa com esse número usando o **WhatsApp pessoal dele**, que é outro número.
- O mesmo número do negócio atende clientes e dono; o papel é decidido por `wa_id`:
  `owner_wa_id` é dono, os demais são clientes.
- O bot nunca compartilha o número pessoal do dono e nunca deixa o dono usar o mesmo
  número no app e na Cloud API ao mesmo tempo.
- Para várias empresas, cada uma tem seu número, seu `phone_number_id`, seu
  `owner_wa_id` e seu token; o backend é um só, com `business_slug` separando os dados.

### Tabelas atuais ou planejadas

| Tabela | Papel |
|---|---|
| `webhook_events` | idempotência de mensagens e status recebidos |
| `jobs` | fila persistente com retry/backoff/dead-letter |
| `conversations` | estado, último inbound e janela de 24h |
| `appointments` | agendamentos locais, status e vínculo com o evento Google |
| `messages` | histórico para memória e dashboard (fase seguinte) |

---

## 5. Agenda: regras exatas

1. O negócio tem horários por dia da semana.
2. Cada profissional pode ter horário próprio; se não tiver, herda o do negócio.
3. O slot só existe na interseção dos dois horários.
4. O serviço precisa estar habilitado para o profissional.
5. O candidato começa no intervalo de slot configurado.
6. O candidato precisa caber com duração + buffer antes do fechamento.
7. Antecedência mínima e janela máxima são aplicadas.
8. Conflito com agendamento local do mesmo profissional bloqueia.
9. Evento Google com `professional_id` bloqueia só aquele profissional.
10. Evento Google sem `appointment_id` bloqueia todos.
11. O mesmo horário pode aparecer para profissionais diferentes.
12. A criação/remarcação adquire trava por profissional, recheca e só então grava.
13. O índice único parcial impede duplicidade exata de início confirmado.
14. Falha do Google desfaz a confirmação local e transfere para humano.

---

## 6. WhatsApp: janela e templates

- **Dentro de 24h:** resposta em texto livre.
- **Fora de 24h:** somente template aprovado.
- **Template `utility`:** confirmação, lembrete, remarcação, cancelamento e alerta ao dono.
- **Template `marketing`:** reativação e promoções, com opt-in.
- **Template `authentication`:** não é o foco deste produto.
- **App Secret:** valida assinatura do webhook.
- **Verify Token:** string escolhida por nós, usada só na configuração do webhook.
- **Access Token:** autoriza o envio; em produção, usuário de sistema com token permanente.
- **Phone Number ID:** identifica o número no envio.
- **WABA ID:** identifica a conta WhatsApp Business.
- **Domínio público + HTTPS:** obrigatório para a Meta entregar o webhook.

---

## 7. LLM, memória e conversa

- Provedor configurável por ambiente; tool calling obrigatório.
- O modelo não decide preço, horário ou disponibilidade: ele chama ferramentas.
- Ferramentas previstas: listar serviços/preços, consultar disponibilidade, agendar,
  remarcar, cancelar, transferir para humano.
- Máximo de 3 opções de horário por vez.
- Confirmar somente após retorno de sucesso da ferramenta.
- Resumo após agendar: serviço, profissional, dia, hora e endereço.
- Memória: últimas mensagens + resumo do que importa; nunca histórico infinito.
- Casos de handoff: reclamação, desconto, saúde/pele, preço fora da tabela, pedido
  explícito, assunto fora do escopo, falha de ferramenta.
- Reativação futura: intervalos por serviço (ex.: ~30 dias corte/barba, ~45 cabelo
  feminino, ~20 unha), somente com opt-in.

---

## 8. Segurança

- Segredos só em `.env`/cofre; `.env` nunca versionado.
- Service account do Google com acesso apenas à agenda compartilhada.
- Token da Meta com menor privilégio possível.
- HMAC em tempo constante para webhook; comparação de tokens em tempo constante.
- Limite de tamanho do corpo do webhook.
- Rate limit e antispam por número.
- Nenhum dado pessoal em log, print, issue ou mensagem de erro.
- Backup do SQLite/volume com proteção e teste de restauração.
- Rotação de credenciais após qualquer exposição.

---

## 9. LGPD e contratos

A parte técnica entra agora; a parte contratual fecha no final, com revisão jurídica.

Checklist mínimo:

- aviso de privacidade;
- contrato controlador/operador;
- DPA com subprocessadores;
- lista de subprocessadores: Meta, Google, VPS, LLM;
- base legal e finalidade;
- transferência internacional de dados;
- retenção e exclusão;
- exportação do titular;
- resposta a incidentes;
- opt-in de reativação e opt-out fácil;
- dados fictícios em demonstrações.

Nada disso substitui advogado. O documento serve para o projeto chegar pronto à revisão.

---

## 10. Custo e limites

- Alertas em 25%, 50%, 80% e 100% do orçamento.
- Teto por conversa, por dia e por negócio.
- Ao estourar 100%: parar geração automática e transferir para humano.
- Monitorar tokens de entrada/saída, chamadas de ferramenta e mensagens enviadas.
- Custo de template da Meta é repassado ao cliente no modelo comercial.
- Nenhuma otimização de custo pode violar a verdade do atendimento.

---

## 11. Operação

- VPS Linux pequena.
- Docker Compose com `api`, `worker` e `caddy`.
- Volume `/data` para SQLite, configurações e backups.
- Caddy emite HTTPS automaticamente para o domínio.
- API aplica `alembic upgrade head` antes de subir.
- Worker espera a API ficar saudável.
- `/health` sem dados de clientes.
- Logs JSON em produção, console em desenvolvimento.
- `docker compose config` sempre validado; build Docker precisa ser testado quando o
  daemon estiver disponível.

---

## 12. Método de trabalho

1. Uma etapa pequena por vez.
2. Teste antes de considerar concluído.
3. `pytest`, `ruff check`, `ruff format --check` e `mypy app` verdes.
4. Migração Alembic quando o schema mudar.
5. README atualizado com o que mudou.
6. Commit descritivo por etapa.
7. Push para o repositório privado só depois dos testes.
8. Nunca commitar `.env`, dados, configuração real de cliente ou plano de negócio.
9. Antes de mudar stack, arquitetura ou apagar algo: consultar.
10. Documentar decisões e axiomas neste arquivo.

### Definition of Done de uma etapa

- [ ] comportamento implementado;
- [ ] testes automatizados cobrindo o caminho feliz e os erros;
- [ ] `pytest` verde;
- [ ] `ruff` e `mypy` verdes;
- [ ] migração aplicável e reversível;
- [ ] README atualizado;
- [ ] sem PII ou segredo em log/teste;
- [ ] commit feito.

---

## 13. Decisões rejeitadas (e por quê)

| Decisão | Motivo |
|---|---|
| Baileys/WhatsApp Web | risco de banimento, viola a API oficial |
| n8n como orquestrador | menos testável, versionamento pior, lock-in de low-code |
| Next.js + Supabase agora | o gargalo atual não é frontend nem Postgres; adicionaria custo, mais um runtime, mais subprocessadores e reescrita |
| PostgreSQL agora | SQLite WAL é suficiente para um worker e volume inicial; migração está preparada |
| Redis agora | a fila no SQLite já resolve; Redis só com necessidade comprovada |
| LangChain/LangGraph por padrão | tool calling direto é suficiente e mais controlável neste escopo |
| Voz, pagamentos parciais, RAG na fase 1 | aumentam escopo e custo sem validar o núcleo |
| DeepSeek oficial com dados reais | risco de tratamento de dados; preferir DeepInfra ou OpenAI |
| OpenCode Go como backend | é ferramenta de código, não API de produção |
| Repositório público agora | propriedade intelectual e LGPD; manter privado até a fase 1 fechar |

### Gatilhos para revisitar a stack

Reavaliar Next.js/Supabase somente se pelo menos um for verdadeiro:

1. dashboard para o dono virar prioridade da fase 1;
2. SaaS self-service com login e cobrança;
3. mais de um worker escrevendo ao mesmo tempo;
4. banco em GB ou volume que o SQLite não acompanhe;
5. RLS/auditoria por tenant virar exigência comercial.

Mesmo nesse cenário, o caminho preferido é: **PostgreSQL primeiro**, dashboard Next.js
depois, Supabase se auth/storage/RLS realmente compensarem. O backend/worker pode
continuar em FastAPI.

---

## 14. Estado em 01/12/2026

### Concluído

- Etapa 0: bootstrap FastAPI, settings, logs, `/health`, Docker/Caddy.
- Etapa 1: YAML do negócio, validação e CLI (`validate`, `import`, `list`).
- Etapa 2: SQLite WAL, Alembic, eventos idempotentes, fila e webhook assinado.
- Etapa 3: worker de envio, janela de 24h, retry/backoff e dead-letter.
- Etapa 4: Google Calendar, disponibilidade, booking, remarcação e cancelamento.
- Etapa 5: agente com tool calling, memória por janela, handoff e alerta ao dono.
- Etapa 6: resumo de conversa, orçamento de LLM com alertas, antispam e LGPD.
- Etapa 7 (hardening): token de WhatsApp por empresa via `whatsapp_token_env`, opt-out,
  retenção automática, backup, exportação completa e limpeza de evento Google.
- Etapa 8: lembretes de 24h/30min, confirmação de presença, aviso de atraso e alertas ao
  dono com preferências e log de envio.
- Etapa 9: modo dono no mesmo número, ferramentas operacionais, pagamento configurável
  (Pix/link ou no local) e confirmação pelo dono.
- Etapa 10: simulador local (`business simulate`), criação de negócio (`business init`),
  diagnóstico (`business doctor`) e manual animado em HTML/CSS.
- **127 testes**, `ruff` e `mypy` verdes.
- Migrações `0001` a `0007` aplicadas.
- Repositório privado `swmeme/whatsapp-chatbot`, branch `main`.

### Em andamento

- Nenhuma etapa em andamento. A próxima é **credenciais e onboarding multiempresa**,
  seguida do piloto assistido.

### Pendências externas

- app Meta com produto WhatsApp e credenciais;
- service account do Google e agenda compartilhada;
- provedor/modelo de LLM definitivo;
- domínio e VPS;
- build Docker validado (daemon local instável);
- GitHub Actions de CI.

### Próximas etapas

1. credenciais e onboarding multiempresa;
2. piloto assistido com um negócio;
3. dashboard/inbox do dono;
4. contratos, aviso de privacidade e DPA;
5. automação de pagamentos (links/API/conciliação);
6. SaaS self-service quando validado comercialmente.

---

## 15. Perguntas abertas

- Qual provedor/modelo de LLM será usado em produção?
- Quando o dashboard entra: fase 2 ou só depois de validação comercial?
- O SaaS self-service será multi-tenant de verdade ou uma instância por cliente?
- Qual VPS/domínio serão usados?
- Qual o limite de custo mensal aceitável por negócio?
- Qual a política de retenção inicial (conversas, agendamentos, logs)?
- Quem responde o handoff fora do horário comercial?

---

## 16. Glossário

- **WABA:** WhatsApp Business Account.
- **Phone Number ID:** ID do número usado no envio pela Cloud API.
- **Template `utility`:** modelo transacional aprovado pela Meta.
- **Janela de 24h:** período após a última mensagem do cliente em que a empresa pode
  responder com texto livre.
- **Handoff:** transferência da conversa para um humano.
- **Slot:** horário candidato a agendamento.
- **Buffer:** intervalo de folga após um atendimento.
- **Dead-letter:** job que esgotou tentativas e ficou marcado como falho para inspeção.
- **Opt-in:** consentimento para receber mensagens de reativação/marketing.
- **Prompt injection:** tentativa de o cliente fazer o modelo ignorar as regras do sistema.

---

> **Regra final:** na dúvida entre “entregar mais rápido” e “não inventar, não perder
> mensagem, não vazar dado e não confirmar o que não aconteceu”, a segunda opção vence.
