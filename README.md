# Layon Work — versão com checkout Mercado Pago

> **Esta é a cópia com cobrança** (checkout integrado do Mercado Pago).
> O projeto principal segue sem cobrança; esta versão adiciona a fatura
> semanal da empresa com Pix dentro do sistema. Para ativar: colar
> **somente** `MERCADO_PAGO_ACCESS_TOKEN` no Render e ligar a cobrança
> em `/admin/cobranca` (nasce desligada, sem retroativo).

Plataforma de diárias: a empresa publica a diária, libera primeiro só para
os freelancers **prioritários** dela e depois abre as vagas restantes para
todos, automaticamente no horário definido. O freelancer clica **EU VOU**
(interesse, não confirmação) e a empresa confirma quem trabalha.

Especificação e plano: [ANALISE-E-PLANO.md](ANALISE-E-PLANO.md).
Referências visuais 21st.dev: [21st/COMPONENTES-ESCOLHIDOS.md](21st/COMPONENTES-ESCOLHIDOS.md)
(padrões reescritos em código próprio).

## Arquitetura

Python 3.12, **zero dependências** (só biblioteca padrão), pronto para o
Render free com SQLite no Turso:

```
app/
  app.py                  ponto de entrada (PORT do ambiente)
  requirements.txt        vazio de propósito — sem dependências
  layonwork/
    db.py                 Turso (libSQL via API HTTP) ou SQLite local
    domain.py             regras de negócio (fases, EU VOU, confirmação…)
    cobranca.py           fatura semanal + Pix Mercado Pago (só access token)
    portaria.py           página da portaria por link + e-mail Resend
    web.py                rotas HTTP, sessão, CSRF, proteção por perfil
    templates.py          HTML da interface base (fácil de substituir)
    static/style.css      identidade índigo + âmbar, mobile-first
    static/app.js         bottom nav, KPI, PWA (instalar/sino/push), imagem
    push.py               Web Push VAPID ES256 em Python puro (sem payload)
    pwa.py                manifest, ícones desenhados por código, service worker
tests/
  test_rules.py           regras críticas (fases, lotação, isolamento…)
  test_http_e2e.py        fluxo completo via HTTP real
  test_db_seguranca.py    config do Turso nunca vaza segredo em erro/log
  test_midia.py           logo da empresa e foto do freelancer
  test_evolucao.py        performance, PWA, avaliações, push e sino
  test_vapid_auto.py      VAPID gerado/persistido sozinho, sem configurar
  test_admin_dashboard.py dashboard do admin: KPIs, presença, funil, série
  test_presenca_intro.py  intro cinematográfica, presença, pagamento, faltas
  test_intro_logo.py      intro de marca com a logo, hero intacto, leve
  test_prazo_pagamento.py prazo obrigatório, card/filtro, contagem, avisos
  test_historico.py       histórico por dia, completo, isolamento, admin
  test_quem_vai.py        quem vai: confirmados x pedidos, hoje/amanhã
  test_cobranca_checkout.py fatura semanal, Pix/webhook mockados, pausa
  test_chave_pix.py       chave Pix do freelancer: cadastro, trava, cópia
  test_portaria.py        portaria: link, isolamento, e-mail mockado
tools/
  gerar_vapid.py          opcional: gera par VAPID próprio p/ variáveis
render.yaml               serviço web no Render + variáveis de ambiente
```

Decisões que importam:

- **Liberação sem cron**: a fase da diária (oculta → só prioritários →
  geral → lotada) é calculada no backend a cada requisição, no fuso
  America/Sao_Paulo. O Render free pode hibernar que nenhuma abertura atrasa,
  e mudar o relógio do celular ou acessar a URL direta não fura a regra.
- **EU VOU ≠ confirmação**: interessados podem passar do número de vagas;
  a diária fecha quando os confirmados lotam. Confirmação e EU VOU usam
  comandos SQL condicionais atômicos — corrida pela última vaga nunca
  confirma acima do limite nem duplica interesse.
- **Prioritário por telefone**: se a pessoa ainda não tem conta, fica
  pendente e vincula automaticamente quando se cadastra com aquele telefone.
- **Isolamento multiempresa**: toda operação de empresa filtra pelo dono;
  telefone do freelancer só aparece para a empresa dona da diária, depois
  do EU VOU. Ações importantes vão para a tabela de auditoria.
- **Senhas** com PBKDF2-HMAC-SHA256 (200 mil iterações, sal aleatório);
  sessão por cookie HttpOnly de 30 dias; CSRF em todo POST autenticado.
- **CPF obrigatório no cadastro** (freelancer e responsável da empresa,
  decisão de João em 2026-12-21): máscara de digitação, normalização no
  servidor, validação matemática dos dois dígitos verificadores e um CPF
  por conta (índice único; duplicado recebe "Este CPF já está cadastrado",
  sem revelar de quem é). Guardado só com dígitos; exibido sempre
  mascarado (`123.***.***-45`, só no perfil do próprio usuário e no admin),
  nunca completo para terceiros, logs ou auditoria. Finalidade declarada
  no consentimento: identificação e prevenção de contas duplicadas/fraude.
  A validação prova que o número é bem formado — **não** prova que o CPF
  existe na Receita nem que pertence a quem cadastrou; essa conferência
  oficial é paga (Serpro, exige e-CNPJ) e ficou fora do escopo gratuito,
  para virar selo "CPF verificado" quando a plataforma faturar. Banco
  antigo sem a coluna ganha `cpf` por migração idempotente na subida;
  contas anteriores sem CPF seguem logando.

- **Logo da empresa e foto do freelancer** (pedido de João em 2026-12-21):
  enviar/trocar/remover em `/empresa/configuracoes` e `/perfil`, com opção
  já no cadastro (opcional — nunca trava). A logo aparece nos cards de
  diária, no painel e no cabeçalho; a foto aparece no perfil, no cabeçalho
  e para a empresa na lista de interessados/confirmados da diária dela
  (só de quem clicou EU VOU — mesma regra de privacidade do telefone).
  Sem imagem, avatar com as iniciais nas cores da identidade. Como o disco
  do Render free é efêmero, a imagem mora **no banco** (tabela
  `imagens_perfil`, BLOB + MIME, migração idempotente) e é servida por
  `/midia/logo/<id>` (pública, cache) e `/midia/foto/<id>` (privada: dono,
  admin ou empresa da diária em que ele demonstrou interesse; quem não pode
  ver recebe 404). Segurança: só JPEG/PNG/WebP validados pela **assinatura
  do arquivo** (magic bytes, não extensão nem Content-Type), SVG rejeitado,
  limite de 512 KB no servidor com erro claro, e o navegador recorta
  quadrado e reduz para ~512 px via canvas antes de enviar — **o arquivo
  original do celular (vários MB, incl. HEIC convertido pelo navegador)
  não vai junto no envio**; mandar os dois estourava o limite de corpo e
  derrubava o upload (bug corrigido com teste de regressão de foto de
  4–8 MB). Erro de upload sempre aparece em português na tela. Só o dono troca
  a própria imagem (rota usa o id da sessão + CSRF); auditoria registra só
  o evento, nunca a imagem.

- **Avaliações dos dois lados, salvas no banco** (pedido de João em
  2026-12-21): depois do **término** da diária (antes vira retaliação), a
  empresa avalia cada freelancer confirmado e o freelancer avalia a
  empresa — 1 a 5 estrelas + comentário opcional, uma por diária por lado,
  editável por quem avaliou (criação/edição registradas), ninguém apaga a
  do outro. Média e quantidade aparecem para a empresa na lista de
  interessados (ela vê a reputação antes de confirmar), nos cards de
  diária para o freelancer e nos perfis, com comentários recentes.
  Moderação mínima: o admin oculta avaliação abusiva no painel — some das
  médias e listagens, mas fica registrada no banco. Só quem foi confirmado
  avalia; auditoria registra o evento sem o comentário.
- **Instalar no telefone (PWA)**: manifest completo, ícones 192/512 +
  maskable desenhados por código (nenhum binário no repo), botão
  "Instalar app" (`beforeinstallprompt`) e instrução para iPhone
  (Compartilhar → Adicionar à Tela de Início), meta tags Apple. Service
  worker cacheia só o shell público e estáticos versionados; página
  logada/dado pessoal **nunca** entra em cache (navegação é network-first
  e offline mostra tela amigável) — um usuário não vê dado de outro no
  mesmo aparelho.
- **Notificação de novo freelancer**: aviso interno imediato a cada EU VOU
  (já existia) + sino 🔔 com contador de não lidas atualizado por polling
  leve de 30s sem recarregar a página. **Web Push** no telefone: assinatura
  salva no banco por usuário/dispositivo (`push_assinaturas`), envio sem
  payload (o service worker busca o aviso na API autenticada — nenhum dado
  pessoal trafega pelo push service), VAPID ES256 implementado em Python
  puro para manter **zero dependências**. As chaves VAPID são geradas
  pelo próprio sistema e persistidas no banco (nada para o admin
  configurar; variáveis de ambiente são opcionais e têm prioridade).
  Dispara em novo interesse
  (empresa), confirmação/não confirmação e avaliação recebida. Botão de
  ativar com estados (ativado/negado/não suportado; iPhone exige o app
  instalado). Endpoint/chaves nunca vão para log ou auditoria; assinatura
  morta (404/410) é apagada do banco.
- **Dashboard do admin geral** (`/admin/login` com
  `ADMIN_USUARIO`/`ADMIN_SENHA` do ambiente → `/admin`): painel dinâmico
  mobile-first nos padrões 21st.dev (Admin Dashboard Cards #45805, Stats
  cards #51328, Advanced Stats #19070, Active Users Area Chart #29218 —
  referência visual, código próprio, gráfico SVG sem biblioteca). KPI
  cards com count-up e números **reais do banco**: empresas, freelancers,
  **online agora** (sessão válida com atividade nos últimos 15 min —
  critério exibido na tela; atividade carimbada no máximo 1x/min por
  sessão e nunca em HEAD), diárias publicadas/abertas/hoje, vagas
  ofertadas, EU VOU, aguardando, **mão de obra conseguida** (confirmados),
  diárias concluídas, taxa de preenchimento/confirmação, valor das
  confirmadas/concluídas (diária × confirmados, informativo) e avaliação
  média. Seletor 14/30 dias com variação vs. período anterior (sem base,
  mostra "novo" — nunca percentual inventado), gráfico de área por dia
  (cadastros/diárias/EU VOU/confirmações), funil publicadas → com
  interessados → preenchidas → concluídas, recortes por categoria/cidade,
  rankings de empresas/freelancers, linha do tempo das últimas
  atividades e saúde do sistema (banco, configurado, uptime do processo,
  registros, notificações, assinaturas push, auditoria). Atualização
  automática por polling leve de 30s em `/admin/api/dashboard` (JSON só
  para admin logado; sem login, 401), sem recarregar a página. A
  agregação inteira roda em **5 consultas** ao banco (KPIs/funil/saúde,
  série, recortes, rankings, timeline). Gestão antiga preservada em abas
  abaixo da dashboard: bloquear/desbloquear usuários (telefone e CPF
  sempre mascarados), diárias recentes, moderação de avaliações e
  categorias. Coluna `sessoes.ultima_atividade_em` entra por migração
  idempotente.
- **Intro com a logo + hero cinematográfico** (pedidos de João em
  2026-12-21; referências 21st.dev: Bracket Lock Logo Preloader #48312,
  Vertical Cut Reveal #18595 e Text Reveal #23571 para a abertura;
  Cinematic Landing Hero #11494 + Shape Landing Hero #524 para o hero —
  implementação própria, zero biblioteca). Ao abrir deslogado (e na
  abertura do app instalado), uma abertura de marca em tela cheia
  índigo: brackets âmbar travando ao redor da logo, anel traçado, "L"
  desenhado por stroke, brilho, nome "Layon Work" letra a letra,
  tagline e barra de progresso — ~2s, botão **Pular**, toque/clique
  pula, só na primeira visita da sessão (`sessionStorage`) e nunca
  para usuário logado nem com `prefers-reduced-motion`; sem JS a
  cortina se dissolve sozinha e há timeout de segurança. A logo é a
  mesma marca dos ícones do PWA, recriada em SVG inline (também no
  cabeçalho e no hero). Por baixo, o hero de sempre já pronto, só
  polido: formas/gradientes animados, estágios marca → promessa
  "diária publicada, prioritários primeiro" → CTA → selos de confiança,
  parallax leve e reveal dos 3 passos no scroll. Landing medida
  local: 7.945 B (2.542 B com gzip).
- **Lista de presença, contabilidade e bloqueio por faltas** (regras de
  João em 2026-12-21, tudo no banco — tabelas `listas_presenca`,
  `presencas` e `bloqueios_falta`, migrações idempotentes): a partir do
  início da diária, a empresa abre a lista em
  `/empresa/diarias/<id>/presenca` e marca cada confirmado como
  **presente** ou **ausente** (pode corrigir antes de fechar). **A lista
  não fecha se faltar alguém sem marcação** — o erro diz quantos faltam
  e quem são; todos precisam estar pontuados. Fechar gera a
  **contabilidade do pagamento**: presente = valor da diária a pagar,
  ausente = R$ 0, com total da diária, financeiro da empresa
  (`/empresa/financeiro`: a pagar/pago/por diária) e do freelancer
  (a receber/recebido em Minhas diárias e perfil). A empresa marca
  **pago** (registro informativo, sem processar pagamento) e o
  freelancer **confirma o recebimento**. Depois de fechada, só o admin
  corrige marcação (recalcula a conta, com auditoria). **Bloqueio por
  faltas**: 3 ausências em listas fechadas bloqueiam o freelancer em
  **todas as empresas** — 1º ciclo 7 dias, reincidência 14, 30, 60 e
  90 dias (progressivo, documentado na interface); durante o bloqueio
  não clica EU VOU nem é confirmado, com banner claro do motivo e do
  prazo e selo para a empresa. Falta que já gerou bloqueio fica ligada
  a ele e não gera outro sozinha; a contagem recomeça após cumprir o
  bloqueio, com o histórico total visível (presenças, faltas,
  comparecimento). Desistência avisada antes do início **não** é falta.
  Admin vê bloqueios e presenças na dashboard (presenças, ausências,
  comparecimento, bloqueados agora, a pagar/pago, listas pendentes),
  desbloqueia manualmente e corrige presença, tudo com auditoria.
  Notificações internas + push: ausência registrada, bloqueio (com
  prazo), presença confirmada, pagamento marcado, recebimento
  confirmado e lembrete de lista pendente para a empresa (uma vez por
  dia/diária, sem cron).
- **Prazo de pagamento** (pedido de João em 2026-12-21): ao publicar, a
  empresa **especifica em quanto tempo o pagamento é efetuado** — campo
  obrigatório com opções prontas (no mesmo dia, 1, 3, 7, 15 ou 30 dias)
  ou dias personalizados (0–90), contados da data da diária
  (`diarias.prazo_pagamento_dias`; diária antiga migra para mesmo dia,
  idempotente). Com confirmados, o prazo **não pode aumentar** na edição
  (diminuir pode, com auditoria e aviso a interessados/confirmados). O
  freelancer vê **"💸 Pagamento: no mesmo dia / em até X dias"** no card
  de Encontrar diárias e pode filtrar por prazo máximo. Em Minhas
  diárias, cada confirmada mostra o **status do tempo até receber**:
  aguardando a diária → aguardando lista de presença → **a receber em X
  dias (data)** → **vence hoje** → **atrasado há X dias** (destaque) →
  pago pela empresa (data) → recebido confirmado, com resumo no topo
  (a receber, vencendo hoje, atrasado, recebido). A empresa enxerga
  vencendo/atrasados no painel e no financeiro (pendentes por
  freelancer, ordenados por vencimento) e é lembrada ao abrir o painel;
  freelancer e empresa recebem aviso interno + push quando vence/atrasa
  (sem cron: avaliado ao abrir o painel, 1 aviso por dia/estado, HEAD
  sem efeito). Dashboard do admin: pagamentos atrasados (qtd/valor),
  vencendo hoje e prazo médio praticado, nas mesmas consultas agregadas.
- **Histórico para todos** (pedido de João em 2026-12-21): a **empresa**
  tem `/empresa/historico` agrupado **por dia** — quem trabalhou
  (presentes na lista fechada) e quem faltou, com foto, função, valor,
  prazo/status do pagamento e avaliação dada/recebida — mais diárias
  publicadas, totais (diárias, mão de obra, presenças, faltas, pago, a
  pagar) e filtro por período/busca por nome. Clicar num freelancer abre
  a ficha dele **só no contexto das diárias daquela empresa**
  (`/empresa/historico/freelancer/<id>`: diárias, presenças, faltas,
  total pago/a pagar, avaliações) — nada do histórico dele em outras
  empresas. O **freelancer** tem `/historico` completo: interesses e
  confirmações passadas, empresa com logo, data, função, valor,
  presença/falta, pagamento e prazo, avaliações, faltas e bloqueios,
  totais (diárias feitas, recebido, a receber, comparecimento) e filtro
  por período/busca por empresa. O **admin** consulta o histórico de
  qualquer usuário em `/admin/usuarios/<id>/historico` (link na lista de
  usuários da dashboard). Consultas agregadas com limite de 200 itens,
  privacidade por dono/contexto, HEAD sem efeito.
- **Quem vai** (pedido de João em 2026-12-21): no detalhe da diária, a
  seção **👥 Quem vai** separa **✅ Confirmados — vão trabalhar** (foto,
  nome, avaliação, presenças/faltas, telefone + link de WhatsApp, EU VOU
  e horário da confirmação) de **🙋 Pediram pra ir — aguardando você
  confirmar** (quando clicou EU VOU, bloqueio por faltas se houver,
  botões Confirmar/Recusar) e de desistências/recusados, com contadores
  no topo (vagas · confirmados · pedidos · vagas faltando). Card da
  diária tem badge de pedidos aguardando e botão **👥 Quem vai (Y/Z)**;
  o painel tem atalho e a tela `/empresa/quem-vai` junta as diárias de
  **hoje e amanhã** (1 consulta). Telefone/foto só para a empresa dona
  após o EU VOU. Não confundir: "quem vai" é antes; a **lista de
  presença (fechamento — foi/não foi)** é depois do início.
- **Chave Pix do freelancer** (pedido de João em 2026-12-21): o
  freelancer cadastra a chave Pix dele já no cadastro (**obrigatória**
  para conta nova) e edita em `/perfil` — é nela que a empresa deposita
  a diária. A **conta que recebe tem que ser do mesmo CPF do cadastro**:
  declaração obrigatória ao salvar ("A conta da chave Pix está no meu
  CPF") e, se a chave for do tipo CPF, ela precisa ser exatamente o CPF
  cadastrado (divergente é recusada). Tipos aceitos com validação de
  formato: CPF, e-mail, telefone (guardado como `+55DDDnumero`) e
  aleatória (UUID); o tipo é escolhido no formulário porque CPF e
  telefone têm 11 dígitos. Conta antiga sem chave segue logando e vê
  aviso forte no painel pedindo o cadastro. A empresa vê a chave com
  **botão Copiar chave** onde paga: Quem vai (só confirmados), lista de
  presença/fechamento, financeiro (pendentes), histórico da empresa e
  ficha do freelancer — **só a empresa dona da diária e só depois de
  confirmar** (quem só pediu pra ir não libera a chave; outra empresa e
  outros freelancers nunca veem). Admin vê no histórico do usuário.
  Sem chave cadastrada, a tela da empresa avisa em vez de esconder.
  Auditoria registra só o tipo, nunca o valor da chave. Colunas novas
  (`chave_pix`, `chave_pix_tipo`, `chave_pix_declaracao_em`) por
  migração idempotente, sem tocar dados existentes.
- **Carregamento rápido**: estáticos minificados e pré-comprimidos em
  memória na subida, URL versionada por hash com cache imutável de 1 ano +
  ETag/304, gzip de HTML/CSS/JS/JSON, keep-alive, preload do CSS, JS com
  `defer`, listagens em **1 consulta** (antes: 31 consultas para 10 diárias
  disponíveis; painel da empresa 11 → 1; sessão 2 → 1), índices novos e
  cache de categorias. Medido local: landing 1.182 B com gzip, CSS
  8.806 → 2.582 B, JS 9.620 → 3.177 B no fio (e depois da primeira visita,
  CSS/JS nem são baixados de novo).

## Rodar local

```bash
cd app && python3 app.py        # http://localhost:8000 (SQLite local)
```

Sem variáveis de ambiente o sistema roda com SQLite local e o
`/api/health` reporta `{"banco": "sqlite3-local", "configurado": false}`.
Admin local opcional: `ADMIN_USUARIO=... ADMIN_SENHA=... python3 app.py`
e acesse `/admin/login`.

## Testes

```bash
python3 -m unittest discover -s tests -v
```

## Deploy (Render + Turso)

1. Criar o banco no Turso (ex.: `layon-work`, região São Paulo) e gerar o token.
2. Publicar este diretório num repositório GitHub.
3. No Render: **New → Blueprint** apontando para o repo (usa o `render.yaml`)
   ou Web Service Python manual com start `python3 app/app.py`.
4. Em **Environment**, o admin geral cola as 4 variáveis (valores só lá,
   nunca no código, repo ou chat):
   - `ADMIN_USUARIO` e `ADMIN_SENHA` — login do painel `/admin/login`
   - `TURSO_URL` — **endereço** do banco, começa com `libsql://`
     (ex.: `libsql://layon-work-....turso.io`)
   - `TURSO_TOKEN` — **token** do banco (texto longo gerado no Turso)
   - ⚠️ Não trocar os dois: URL é o endereço `libsql://...`, token é o
     texto longo. Se trocar ou preencher só um, o sistema não sobe e o log
     mostra erro genérico de configuração (sem imprimir nenhum valor).
5. **Save, rebuild, and deploy** e conferir
   `https://<servico>.onrender.com/api/health` →
   `{"ok": true, "banco": "turso", "configurado": true}`.
   O schema e as categorias iniciais são criados sozinhos na primeira subida.
6. **Web Push (automático, nada a configurar)**: o sistema gera o par de
   chaves VAPID sozinho na primeira necessidade e guarda no banco
   (`configuracao_sistema`), reutilizando o mesmo par para sempre — o
   admin não gera nem cola chave nenhuma. Cada usuário só ativa em
   Perfil/Empresa → "Notificações no telefone". As variáveis
   `VAPID_PUBLIC_KEY`/`VAPID_PRIVATE_KEY`/`VAPID_SUBJECT` viraram
   **opcionais**: só para quem quiser usar chave própria (ambiente tem
   prioridade sobre o banco; `tools/gerar_vapid.py` gera um par). A
   chave privada nunca aparece em log, health ou página.
7. **Checkout Mercado Pago (esta versão)**: em **Environment**, colar
   **somente** `MERCADO_PAGO_ACCESS_TOKEN` (access token da conta
   Mercado Pago; nunca no código, repo ou chat). Depois entrar em
   `/admin/cobranca` e **ligar a cobrança** (nasce desligada): **10
   confirmações gratuitas de teste por empresa** e, da 11ª em diante,
   preço padrão R$ 10 por confirmação trabalhada, carência de 3 dias
   após o
   fechamento da semana. Sem o token, o sistema funciona normal e a
   página da fatura avisa "cobrança ainda não ativada". A integração
   usa a **API de Orders** (Checkout Transparente; aplicação criada
   como Checkout Transparente + API de Orders — a API de Payments
   será descontinuada). O webhook é `/webhooks/mercado-pago`: como a
   API de Orders não aceita `notification_url` na criação, é preciso
   configurar **uma vez** no painel da aplicação (Suas integrações →
   aplicação → Configuração de webhooks → ambiente Produção): URL
   `https://<servico>.onrender.com/webhooks/mercado-pago` e evento
   **Order (Mercado Pago)**. O sistema sempre confere a order na API
   antes de baixar a fatura, e o botão "já paguei / verificar" é a
   reserva. A conta precisa ter chave Pix cadastrada no Mercado
   Pago para o Pix ser oferecido.
8. Monitoramento (UptimeRobot): monitor HTTP(s) em
   `https://<servico>.onrender.com/api/health`. O servidor responde
   `HEAD` como o `GET` correspondente (mesmo status e cabeçalhos, sem
   corpo e sem efeito colateral), então a checagem do monitor não marca
   Down com 501 — e o ping periódico também mantém o Render free acordado.

## Escopo

Etapa 1 + evoluções de 2026-12-21: **intro com a logo** e hero
cinematográfico na landing,
cadastro (telefone + CPF obrigatório validado, logo/foto opcionais) e
login por telefone, publicação de diária, prioritários, liberação em
duas fases, EU VOU, confirmação manual, desistência, **lista de
presença com contabilidade do pagamento e bloqueio progressivo por
faltas**, **prazo de pagamento definido pela empresa com contagem até
receber e alerta de atraso**, **histórico para todos** (empresa por dia,
freelancer completo, admin por usuário), notificações internas com sino,
**avaliações dos dois lados**,
**PWA instalável**, **Web Push**, carregamento otimizado e **dashboard
dinâmica do admin geral** (KPIs reais, online agora, funil, gráfico,
presenças/ausências/comparecimento/bloqueados/a pagar/pago, rankings,
saúde do sistema + bloqueio, categorias e moderação).

**Cobrança da plataforma (só nesta cópia)**: **limite gratuito de
teste — as primeiras 10 confirmações trabalhadas de cada empresa são
grátis** (cota configurável pelo admin, extrato mostra "teste:
usadas/10" e cada item gratuito como R$ 0); **a partir da 11ª
confirmação, R$ 10 por pessoa confirmada que realmente trabalhou**
(presença em lista fechada; falta não cobra, freelancer nunca paga).
Semana só com itens gratuitos gera fatura R$ 0, sem Pix. A cota é
consumida na ordem de registro das presenças após a ativação; item já
lançado nunca é reprecificado — mudar a cota ou corrigir uma presença
não transforma item cobrado em gratuito nem o contrário (a vaga
liberada por correção vale para a próxima confirmação nova), sem
cobrança retroativa. Fatura semanal seg–dom por empresa
com extrato detalhado em `/empresa/faturas`, Pix do Mercado Pago (API de Orders)
gerado dentro do sistema no valor exato do saldo (QR + copia e cola,
descrição personalizada), webhook com conferência na API + botão
"já paguei / verificar", vencimento 3 dias após o fechamento e pausa
de publicação com fatura vencida além da carência (admin libera ou
baixa manual). Correção de presença ajusta fatura aberta e gera
crédito registrado em fatura paga. Admin em `/admin/cobranca`:
liga/desliga, preço, cota gratuita, carência, teste usado por empresa,
faturas por empresa/semana e receita
(faturado/recebido/em aberto/atrasado, também na dashboard).
**Isenção por empresa** (só admin geral, em `/admin/cobranca`): empresa
isenta não gera cobrança — confirmação trabalhada entra no extrato a
R$ 0 como "isento", sem consumir a cota de teste, fatura R$ 0 sem Pix
e sem pausa por fatura vencida enquanto isenta; retirar vale só para
itens novos, sem retroativo. A empresa vê a isenção no próprio
extrato; nada disso aparece em página pública/de vendas.

Fora por enquanto (etapas 2–3 do plano): confirmação automática,
recorrências, agenda, lista de espera, presença por QR Code,
pagamento da diária ao freelancer processado (a contabilidade dele
segue informativa), WhatsApp, planos.
Recuperação de senha no MVP é manual pelo admin (sem SMS pago).


## Portaria (liberar entrada)

A empresa cadastra a portaria em **Minha empresa → Portaria** (nome do
local/portão + e-mail opcional) e o sistema gera um **link exclusivo**
`/portaria/<token>`: quem tem o link vê, sem login, só os freelancers
**confirmados** daquela empresa de hoje e das próximas horas (foto,
nome, função, horário), atualizando sozinho — sem CPF, telefone ou
chave Pix. O link é revogável/regenerável pela empresa; token inválido
ou revogado responde 404.

E-mail automático (opcional, gratuito): criar conta no
[Resend](https://resend.com) e colar **somente** `RESEND_API_KEY` no
Render (Environment). Ao confirmar, cancelar uma confirmação, o
freelancer desistir confirmado ou a diária ser cancelada, a portaria
recebe e-mail com nome/função/horário + link da lista. Sem a chave, o
sistema funciona igual e a tela avisa que o e-mail não foi ativado;
falha de e-mail nunca quebra a confirmação. `EMAIL_REMETENTE` é
opcional (sem ele, usa o remetente de teste do Resend, que só entrega
para o e-mail dono da conta até verificar um domínio).
