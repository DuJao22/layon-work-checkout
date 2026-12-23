"""Templates HTML do Layon Work (interface base).

Organizados em funções pequenas para serem substituídos/refinados
sem tocar nas rotas nem no domínio.
Identidade: índigo profundo + âmbar, fundo claro quente, mobile-first.
"""
from html import escape as esc
from urllib.parse import quote

# Versão dos estáticos (hash do conteúdo): definida pelo web.py na subida.
# URL versionada + cache imutável = navegador nunca baixa CSS/JS de novo
# enquanto não mudar.
ASSET_VERSAO = "1"

FASES = {
    "oculta": ("Ainda não abriu", "neutro"),
    "prioritarios": ("Só prioritários", "destaque"),
    "geral": ("Aberta para todos", "ok"),
    "lotada": ("Vagas confirmadas", "alerta"),
    "pausada": ("Pausada", "neutro"),
    "cancelada": ("Cancelada", "alerta"),
    "encerrada": ("Encerrada", "neutro"),
}
STATUS_INTERESSE = {
    "interessado": "Aguardando confirmação",
    "confirmado": "Confirmado",
    "nao_confirmado": "Não confirmado",
    "desistiu": "Você desistiu",
    "cancelado": "Cancelado",
}


def dinheiro(centavos):
    return f"R$ {centavos / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def data_br(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso and len(iso) >= 10 else iso or ""


def hora(iso):
    return iso[11:16] if iso and len(iso) >= 16 else ""


def dt_br(iso):
    return f"{data_br(iso)} às {hora(iso)}" if iso else "—"


def whatsapp_url(telefone):
    """Link wa.me a partir do telefone cadastrado (com ou sem DDI 55)."""
    digitos = "".join(c for c in (telefone or "") if c.isdigit())
    if len(digitos) in (10, 11):
        digitos = "55" + digitos
    return f"https://wa.me/{digitos}" if len(digitos) >= 12 else ""


def layout(titulo, corpo, usuario=None, papel=None, nao_lidas=0, aviso=None, erro=None):
    nav = ""
    if papel == "empresa":
        nav = _nav([("/empresa", "Início"), ("/empresa/diarias", "Minhas diárias"),
                    ("/empresa/historico", "Histórico"),
                    ("/empresa/faturas", "Faturas"),
                    ("/empresa/configuracoes", "Empresa"),
                    ("/notificacoes", "Avisos")], nao_lidas)
    elif papel == "freelancer":
        nav = _nav([("/freelancer", "Início"), ("/diarias", "Encontrar diárias"),
                    ("/minhas-diarias", "Minhas diárias"),
                    ("/historico", "Histórico"),
                    ("/notificacoes", "Avisos")], nao_lidas)
    elif papel == "admin":
        nav = _nav([("/admin", "Administração"),
                    ("/admin/cobranca", "Cobrança")])
    conta = ""
    if usuario or papel == "admin":
        nome = esc(usuario["nome"]) if usuario else "Admin geral"
        foto = ""
        if usuario:
            tipo_midia = "logo" if usuario["tipo"] == "empresa" else "foto"
            destino = ("/empresa/configuracoes" if usuario["tipo"] == "empresa"
                       else "/perfil")
            foto = (f'<a href="{destino}" aria-label="Meu perfil">'
                    + avatar(usuario["nome"], usuario["id"], tipo_midia,
                             usuario.get("tem_imagem"),
                             usuario.get("imagem_em"),
                             classe="avatar avatar-mini") + "</a>")
        conta = f'{foto}<span class="conta">{nome}</span><a class="sair" href="/sair">Sair</a>'
    else:
        conta = '<a href="/login">Entrar</a><a class="btn btn-mini" href="/cadastro">Criar conta</a>'
    flash = ""
    if aviso:
        flash += f'<div class="flash ok">{esc(aviso)}</div>'
    if erro:
        flash += f'<div class="flash erro">{esc(erro)}</div>'
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(titulo)} · Layon Work</title>
<meta name="description" content="Diárias de trabalho com prioridade: a empresa chama primeiro quem ela confia, depois abre para todos.">
<meta name="theme-color" content="#2b2a6b">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" href="/icones/192.png">
<link rel="apple-touch-icon" href="/icones/192.png">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<meta name="apple-mobile-web-app-title" content="Layon Work">
<link rel="preload" href="/static/style.css?v={ASSET_VERSAO}" as="style">
<link rel="stylesheet" href="/static/style.css?v={ASSET_VERSAO}"></head>
<body>
<header class="topo"><a class="logo" href="/">{logo_svg("logo-svg logo-svg-topo", "topo")}Layon<span>Work</span></a>
<div class="topo-conta">{conta}</div></header>
<main class="pagina">{flash}{corpo}</main>
{nav}
<footer class="rodape">Layon Work — diárias com prioridade para quem a empresa confia.</footer>
<script src="/static/app.js?v={ASSET_VERSAO}" defer></script>
</body></html>"""


def _nav(itens, nao_lidas=0):
    links = ""
    for href, rotulo in itens:
        badge = ""
        if href == "/notificacoes":
            # Sino com contador: o JS atualiza via polling leve, sem
            # recarregar a página.
            badge = (f'<span class="sino" aria-hidden="true">🔔</span>'
                     f'<span class="badge-contador" data-avisos-badge '
                     f'{"hidden" if not nao_lidas else ""}>{nao_lidas}</span>')
        links += f'<a href="{href}">{esc(rotulo)}{badge}</a>'
    return f'<nav class="nav-inferior">{links}</nav>'


def campo(rotulo, nome, valor="", tipo="text", obrigatorio=False, dica="", **attrs):
    extra = " ".join(f'{k}="{esc(str(v))}"' for k, v in attrs.items())
    req = " required" if obrigatorio else ""
    dica_html = f'<small>{esc(dica)}</small>' if dica else ""
    return (f'<label class="campo"><span>{esc(rotulo)}</span>'
            f'<input type="{tipo}" name="{nome}" value="{esc(str(valor))}"{req} {extra}>'
            f'{dica_html}</label>')


def selecao(rotulo, nome, opcoes, selecionado=""):
    opts = "".join(
        f'<option value="{esc(o)}"{" selected" if o == selecionado else ""}>{esc(o)}</option>'
        for o in opcoes)
    return f'<label class="campo"><span>{esc(rotulo)}</span><select name="{nome}">{opts}</select></label>'


def csrf(token):
    return f'<input type="hidden" name="csrf" value="{esc(token)}">'


def iniciais(nome):
    partes = [p for p in (nome or "").split()
              if p.lower() not in ("de", "da", "do", "das", "dos", "e")]
    if not partes:
        return "?"
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][0] + partes[-1][0]).upper()


def avatar(nome, usuario_id, tipo_midia, tem_imagem=False, versao=None,
           classe="avatar"):
    """Foto/logo se houver; senão avatar bonito com as iniciais."""
    if tem_imagem:
        # ".2" quebra o cache de quem guardou uma resposta quebrada da
        # foto (private, 24h) antes da correção da rota /midia.
        v = f"?v={quote(str(versao))}.2" if versao else "?v=2"
        return (f'<img class="{classe}" src="/midia/{tipo_midia}/{usuario_id}{v}" '
                f'alt="{esc(nome)}" data-iniciais="{esc(iniciais(nome))}" '
                f'loading="lazy">')
    return (f'<span class="{classe} avatar-iniciais" '
            f'aria-label="{esc(nome)}">{esc(iniciais(nome))}</span>')


def _seletor_imagem(rotulo, dica):
    """Input de arquivo + pré-visualização; o JS recorta quadrado,
    reduz para ~512px e preenche o campo oculto em base64."""
    return f"""
  <label class="campo"><span>{esc(rotulo)}</span>
    <input type="file" name="imagem"
           accept="image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif"
           data-imagem-input>
    <small>{esc(dica)}</small></label>
  <img class="imagem-preview" data-imagem-preview alt="Pré-visualização" hidden>
  <p class="imagem-erro" data-imagem-erro role="alert" hidden></p>
  <input type="hidden" name="imagem_base64" value="">"""


def form_imagem(acao_salvar, acao_remover, token, rotulo, usuario, tipo_midia):
    tem = bool(usuario.get("tem_imagem"))
    remover = ""
    if tem:
        remover = f"""
    <form method="post" action="{acao_remover}" class="inline"
          onsubmit="return confirm('Remover a imagem atual?')">
      {csrf(token)}<button class="btn btn-claro" type="submit">Remover</button>
    </form>"""
    return f"""
<section class="cartao">
  <h2>{esc(rotulo)}</h2>
  <div class="imagem-atual">
    {avatar(usuario["nome"], usuario["id"], tipo_midia, tem,
            usuario.get("imagem_em"), classe="avatar avatar-grande")}
    <p class="meta">{'Imagem atual — aparece para quem vê seu perfil.'
                      if tem else 'Sem imagem ainda — mostramos suas iniciais.'}</p>
  </div>
  <form method="post" action="{acao_salvar}" enctype="multipart/form-data"
        class="form" data-imagem-form>
    {csrf(token)}
    {_seletor_imagem("Trocar imagem" if tem else "Enviar imagem",
                     "Foto do celular serve: a gente recorta quadrado e reduz "
                     "antes de enviar — é só escolher e salvar.")}
    <div class="acoes-imagem">
      <button class="btn" type="submit">{'Trocar e salvar' if tem else 'Salvar imagem'}</button>
      {remover}
    </div>
  </form>
</section>"""


def logo_svg(classe="logo-svg", sufixo="a", animada=False):
    """Marca do Layon Work em SVG inline vetorial — mesma identidade dos
    ícones do PWA (pwa.py): quadrado índigo em degradê, círculo âmbar e
    "L" branco. Na versão animada (intro), o anel âmbar é traçado e o
    "L" é desenhado por stroke antes de preencher."""
    gid = f"logo-grad-{sufixo}"
    if animada:
        desenho = f"""
    <circle class="abertura-anel" cx="120" cy="120" r="86" fill="none"
      stroke="#f59e0b" stroke-width="5" stroke-linecap="round"/>
    <rect x="62" y="62" width="116" height="116" rx="30"
      fill="url(#{gid})"/>
    <circle class="abertura-disco" cx="120" cy="120" r="42" fill="#f59e0b"/>
    <path class="abertura-l" d="M104 92v48h34" fill="none" stroke="#fff"
      stroke-width="15" stroke-linecap="round" stroke-linejoin="round"/>"""
    else:
        desenho = f"""
    <rect x="8" y="8" width="224" height="224" rx="52" fill="url(#{gid})"/>
    <circle cx="120" cy="120" r="82" fill="#f59e0b"/>
    <path d="M94 66v108h62" fill="none" stroke="#fff" stroke-width="30"
      stroke-linecap="round" stroke-linejoin="round"/>"""
    return f"""<svg class="{classe}" viewBox="0 0 240 240" role="img"
  aria-label="Logo do Layon Work" focusable="false"><defs>
  <linearGradient id="{gid}" x1="0" y1="0" x2="1" y2="1">
  <stop offset="0" stop-color="#2b2a6b"/><stop offset="1" stop-color="#4338ca"/>
  </linearGradient></defs>{desenho}</svg>"""


def abertura():
    """Intro de marca (splash) da landing deslogada e da abertura do app
    instalado. Referências 21st.dev (código próprio, zero biblioteca):
    Bracket Lock Logo Preloader #48312 (moldura de brackets travando na
    marca), Vertical Cut Reveal #18595 (nome letra a letra com wipe
    vertical) e Text Reveal #23571 (tagline surgindo de blur com stagger).

    Não irrita nem prende: só na primeira visita da sessão
    (sessionStorage; cada abertura do PWA é uma sessão nova), ~2s, com
    botão Pular e toque/clique para pular. O script inline logo após a
    cortina a remove antes da pintura se já foi vista ou se o usuário
    prefere movimento reduzido; sem JS, a animação CSS a dissolve
    sozinha; e há timeout de segurança no app.js. O hero já nasce
    pronto por baixo."""
    letras = "".join(
        f'<span style="--i:{i}" aria-hidden="true">{esc(c)}</span>'
        if c != " " else '<span class="abertura-espaco" aria-hidden="true"></span>'
        for i, c in enumerate("Layon Work"))
    return f"""
<div class="abertura" data-abertura role="presentation">
  <button class="abertura-pular" type="button" data-abertura-pular>Pular</button>
  <div class="abertura-palco">
    <div class="abertura-moldura" aria-hidden="true">
      <i class="abertura-canto abertura-canto-tl"></i>
      <i class="abertura-canto abertura-canto-tr"></i>
      <i class="abertura-canto abertura-canto-bl"></i>
      <i class="abertura-canto abertura-canto-br"></i>
      {logo_svg("logo-svg abertura-logo", "abertura", animada=True)}
      <i class="abertura-brilho"></i>
    </div>
    <p class="abertura-nome" aria-label="Layon Work">{letras}</p>
    <p class="abertura-tagline">Diárias com prioridade</p>
    <div class="abertura-progresso" aria-hidden="true"><i></i></div>
  </div>
</div>
<script>(function(){{var a=document.querySelector("[data-abertura]");
try{{if(sessionStorage.getItem("layon-intro")||
matchMedia("(prefers-reduced-motion: reduce)").matches){{a.remove();return;}}
sessionStorage.setItem("layon-intro","1");}}catch(e){{}}
setTimeout(function(){{if(a&&a.parentNode)a.remove();}},3600);}})();</script>"""


def landing():
    """Abertura de marca (splash com a logo, ~2s, só 1x por sessão) e,
    por baixo já pronto, o hero cinematográfico de sempre (referência
    21st.dev: Cinematic Landing Hero #11494 + Shape Landing Hero #524;
    implementação própria, só CSS + JS leve). Sem JS ou com
    prefers-reduced-motion nada fica escondido e o CTA está na primeira
    tela, sem esperar animação nenhuma."""
    return abertura() + """
<section class="intro" data-intro aria-label="Apresentação do Layon Work">
  <div class="intro-formas" aria-hidden="true">
    <i class="intro-blob intro-blob-a" data-parallax="18"></i>
    <i class="intro-blob intro-blob-b" data-parallax="-26"></i>
    <i class="intro-anel" data-parallax="12"></i>
    <i class="intro-grade"></i>
  </div>
  <div class="intro-conteudo">
    <p class="intro-marca intro-estagio" style="--d:.05s">""" + logo_svg(
        "logo-svg logo-svg-hero", "hero") + """Layon<span>Work</span></p>
    <p class="selo intro-estagio" style="--d:.18s">Diárias de trabalho, sem complicação</p>
    <h1 class="intro-estagio" style="--d:.3s">Diária publicada.<br>
    <em>Prioritários primeiro.</em></h1>
    <p class="sub intro-estagio" style="--d:.45s">A empresa chama primeiro quem ela
    já confia. Os freelancers prioritários veem a diária antes de todo mundo e
    clicam <strong>EU VOU</strong>. Sobrou vaga? Abre automaticamente para todos
    no horário definido.</p>
    <div class="acoes intro-estagio" style="--d:.6s">
      <a class="btn btn-grande btn-ambar" href="/cadastro?tipo=empresa">Sou empresa — publicar diária</a>
      <a class="btn btn-grande btn-vidro" href="/cadastro?tipo=freelancer">Sou freelancer — quero diárias</a>
    </div>
    <p class="intro-entrar intro-estagio" style="--d:.72s">Já tem conta?
      <a href="/login">Entrar</a></p>
    <ul class="intro-selos intro-estagio" style="--d:.84s">
      <li>✓ CPF validado no cadastro</li>
      <li>★ Avaliação dos dois lados</li>
      <li>🔔 Notificação no telefone</li>
      <li>📲 Instala no celular, sem loja</li>
    </ul>
    <button class="btn btn-claro intro-instalar" type="button" data-instalar hidden>📲 Instalar o app no telefone</button>
    <p class="meta intro-ios" data-instalar-ios hidden>No iPhone: toque em <strong>Compartilhar</strong> e depois em <strong>Adicionar à Tela de Início</strong>.</p>
    <p class="intro-rolar" aria-hidden="true"><span></span>role para ver como funciona</p>
  </div>
</section>
<section class="passos" aria-label="Como funciona">
  <article data-revelar><strong>1</strong><h3>Empresa publica</h3>
  <p>Função, data, valor, vagas e os horários de liberação. Menos de um minuto.</p></article>
  <article data-revelar><strong>2</strong><h3>Prioritários clicam EU VOU</h3>
  <p>Quem a empresa marcou como prioritário vê e demonstra interesse antes de todo mundo. A empresa confirma quem trabalha.</p></article>
  <article data-revelar><strong>3</strong><h3>Sobrou vaga, abre pra todos</h3>
  <p>No horário geral a diária abre automaticamente. Presença marcada na lista, pagamento contabilizado e avaliação dos dois lados.</p></article>
</section>
<section class="intro-final" data-revelar>
  <h2>Quem aparece, constrói reputação.</h2>
  <p>Presença confirmada vira histórico, avaliação e prioridade nas próximas
  diárias. Falta sem avisar conta: 3 faltas bloqueiam por uma semana, e a
  reincidência aumenta o prazo.</p>
  <div class="acoes">
    <a class="btn btn-grande" href="/cadastro?tipo=empresa">Publicar minha primeira diária</a>
    <a class="btn btn-grande btn-claro" href="/cadastro?tipo=freelancer">Quero trabalhar por diária</a>
  </div>
</section>"""


ROTULOS_CHAVE_PIX = {"cpf": "CPF", "email": "e-mail",
                     "telefone": "telefone", "aleatoria": "aleatória"}


def campos_chave_pix(chave="", tipo="cpf"):
    """Tipo + chave + declaração obrigatória (cadastro e perfil).

    O tipo é escolhido porque CPF e telefone têm 11 dígitos: só quem
    cadastra sabe qual é qual, e a trava "chave CPF = CPF do cadastro"
    depende disso."""
    opcoes = "".join(
        f'<option value="{valor}"{" selected" if valor == tipo else ""}>'
        f"{rotulo}</option>"
        for valor, rotulo in (("cpf", "CPF"), ("email", "E-mail"),
                              ("telefone", "Telefone"),
                              ("aleatoria", "Chave aleatória")))
    return f"""
  <label class="campo"><span>Tipo da chave Pix</span>
    <select name="chave_pix_tipo">{opcoes}</select></label>
  {campo("Sua chave Pix", "chave_pix", chave, obrigatorio=True,
         dica="É nela que a empresa deposita o pagamento da diária. "
              "A conta tem que estar no mesmo CPF do seu cadastro.",
         autocomplete="off")}
  <label class="check"><input type="checkbox" name="declaracao_pix"
  value="1" required>
  <span><strong>A conta da chave Pix está no meu CPF</strong> — o mesmo
  CPF deste cadastro. É nela que vou receber o pagamento das diárias.</span></label>"""


def chave_pix_html(chave, tipo=None):
    """Chave Pix do freelancer confirmado, com botão copiar (empresa).

    Sem chave (conta antiga): aviso claro para a empresa pedir o
    cadastro, em vez de sumir com a informação."""
    if not chave:
        return ('<p class="meta chave-pix-ausente">⚠️ Chave Pix não '
                'cadastrada — peça para ele cadastrar no perfil para '
                'você depositar a diária.</p>')
    rotulo = ROTULOS_CHAVE_PIX.get(tipo or "", "")
    rotulo = f" ({rotulo})" if rotulo else ""
    return f"""<p class="chave-pix">🔑 <span>Chave Pix{rotulo}:
      <code>{esc(chave)}</code></span>
      <button class="btn btn-mini btn-claro" type="button"
        data-copiar-chave="{esc(chave)}">Copiar chave</button></p>"""


def aviso_chave_pix(usuario):
    """Aviso forte no painel do freelancer antigo sem chave Pix."""
    if not usuario or usuario.get("tipo") != "freelancer" \
            or usuario.get("chave_pix"):
        return ""
    return """<div class="flash erro" role="alert">
      🔑 <strong>Cadastre sua chave Pix</strong> — sem ela a empresa não
      tem onde depositar o pagamento da sua diária. A conta precisa
      estar no mesmo CPF do seu cadastro.
      <a href="/perfil#chave-pix"><strong>Cadastrar agora</strong></a></div>"""


def form_cadastro(tipo, valores=None):
    v = valores or {}
    aba_emp = ' class="ativo"' if tipo == "empresa" else ""
    aba_free = ' class="ativo"' if tipo == "freelancer" else ""
    rotulo_nome = "Nome da empresa" if tipo == "empresa" else "Nome completo"
    rotulo_cpf = "CPF do responsável" if tipo == "empresa" else "CPF"
    return f"""
<h1>Criar conta</h1>
<div class="abas">
  <a href="/cadastro?tipo=empresa"{aba_emp}>Empresa</a>
  <a href="/cadastro?tipo=freelancer"{aba_free}>Freelancer</a>
</div>
<form method="post" action="/cadastro" enctype="multipart/form-data" class="cartao form" data-imagem-form>
  <input type="hidden" name="tipo" value="{esc(tipo)}">
  {campo(rotulo_nome, "nome", v.get("nome", ""), obrigatorio=True)}
  {campo("Telefone / WhatsApp", "telefone", v.get("telefone", ""), tipo="tel",
         obrigatorio=True, dica="É o seu login. Use DDD + número.", inputmode="tel")}
  {campo(rotulo_cpf, "cpf", v.get("cpf", ""), obrigatorio=True,
         dica="Usado só para identificação e para evitar contas duplicadas. "
              "Nunca é exibido completo para outras pessoas.",
         inputmode="numeric", placeholder="000.000.000-00", maxlength="14",
         **{"data-mascara": "cpf", "autocomplete": "off"})}
  {campo("Cidade", "cidade", v.get("cidade", ""), obrigatorio=True)}
  {campos_chave_pix(v.get("chave_pix", ""), v.get("chave_pix_tipo", "cpf"))
   if tipo == "freelancer" else ""}
  {_seletor_imagem("Logo da empresa (opcional)" if tipo == "empresa"
                   else "Foto de perfil (opcional)",
                   "Pode deixar para depois — o cadastro não trava sem imagem. "
                   "Foto do celular serve — a gente reduz antes de enviar.")}
  {campo("Senha", "senha", "", tipo="password", obrigatorio=True,
         dica="Pelo menos 6 caracteres.")}
  <label class="check"><input type="checkbox" name="consentimento" value="1" required>
  <span>Autorizo o uso dos meus dados para operar a plataforma, incluindo o CPF
  para identificação e prevenção de contas duplicadas e fraude. Meu telefone só é
  mostrado à empresa quando eu clicar EU VOU numa diária dela, minha chave Pix
  só é mostrada à empresa dona da diária depois que ela me confirmar, e meu CPF
  nunca é exibido completo (LGPD).</span></label>
  <button class="btn btn-grande" type="submit">Criar conta e entrar</button>
  <p class="centro">Já tem conta? <a href="/login">Entrar</a></p>
</form>"""


def form_login():
    return f"""
<h1>Entrar</h1>
<form method="post" action="/login" class="cartao form">
  {campo("Telefone / WhatsApp", "telefone", "", obrigatorio=True, autocomplete="username")}
  {campo("Senha", "senha", "", tipo="password", obrigatorio=True)}
  <button class="btn btn-grande" type="submit">Entrar</button>
  <p class="centro">Ainda não tem conta? <a href="/cadastro">Criar conta</a></p>
</form>"""


PRAZOS_PAGAMENTO = [(0, "No mesmo dia"), (1, "Em até 1 dia"),
                    (3, "Em até 3 dias"), (7, "Em até 7 dias"),
                    (15, "Em até 15 dias"), (30, "Em até 30 dias")]


def rotulo_prazo(dias):
    dias = int(dias or 0)
    if dias == 0:
        return "no mesmo dia"
    if dias == 1:
        return "em até 1 dia"
    return f"em até {dias} dias"


def prazo_pagamento_html(d):
    """Linha visível do prazo — critério de decisão do freelancer."""
    dias = int(d.get("prazo_pagamento_dias") or 0)
    classe = "badge ok" if dias == 0 else "badge destaque"
    return (f'<p class="meta pagamento-prazo">💸 Pagamento: '
            f'<span class="{classe}">{rotulo_prazo(dias)}</span></p>')


def badge_pagamento(pagamento):
    """Selo do status do tempo até receber/pagar, com atraso em destaque."""
    if not pagamento:
        return ""
    classes = {"atrasado": "alerta", "vence_hoje": "destaque",
               "a_receber": "destaque", "pago": "ok", "recebido": "ok",
               "ausente": "alerta"}
    classe = classes.get(pagamento["estado"], "neutro")
    icone = "⚠️ " if pagamento["estado"] == "atrasado" else "💸 "
    return (f'<span class="badge {classe}">{icone}'
            f'{esc(pagamento["texto"])}</span>')


def badge_fase(fase):
    rotulo, classe = FASES.get(fase, (fase, "neutro"))
    return f'<span class="badge {classe}">{esc(rotulo)}</span>'


def card_diaria_empresa(d):
    c = d["contagens"]
    pedidos = ""
    if c["interessados"]:
        pedidos = (f' <span class="badge destaque">🙋 {c["interessados"]} '
                   f'pedido(s) aguardando você</span>')
    return f"""
<article class="cartao diaria">
  <div class="diaria-topo"><h3>{esc(d['funcao'])}</h3>{badge_fase(d['fase'])}</div>
  <p class="meta">{data_br(d['data'])} · {hora(d['inicio'])}–{hora(d['termino'])} ·
  {dinheiro(d['valor_centavos'])} · {esc(d['cidade'])}</p>
  {prazo_pagamento_html(d)}
  <p class="meta">Vagas {c['confirmados']}/{d['vagas']} confirmadas ·
  {c['interessados']} aguardando · prioritários {dt_br(d['libera_prioritarios_em'])} ·
  geral {dt_br(d['libera_geral_em']) if d['libera_geral_em'] else 'não abre'}{pedidos}</p>
  <a class="btn" href="/empresa/diarias/{d['id']}#quem-vai">👥 Quem vai ({c['confirmados']}/{d['vagas']})</a>
  <a class="btn btn-claro" href="/empresa/diarias/{d['id']}">Gerenciar</a>
</article>"""


def form_diaria(acao, categorias, token, d=None, titulo="Publicar diária"):
    d = d or {}
    valor = f"{d['valor_centavos'] / 100:.2f}".replace(".", ",") if d.get("valor_centavos") is not None else ""
    prazo_atual = d.get("prazo_pagamento_dias")
    prazo_atual = 0 if prazo_atual is None else int(prazo_atual)
    opcoes_prazo = "".join(
        f'<option value="{dias}"{" selected" if dias == prazo_atual else ""}>'
        f'{rotulo}</option>' for dias, rotulo in PRAZOS_PAGAMENTO)
    personalizado = ("" if prazo_atual in dict(PRAZOS_PAGAMENTO)
                     else str(prazo_atual))
    return f"""
<h1>{esc(titulo)}</h1>
<form method="post" action="{acao}" class="cartao form">
  {csrf(token)}
  {campo("Função / serviço", "funcao", d.get("funcao", ""), obrigatorio=True,
         placeholder="Ex.: Garçom para evento")}
  {selecao("Categoria", "categoria", categorias, d.get("categoria", ""))}
  <div class="grade2">
    {campo("Data", "data", d.get("data", ""), tipo="date", obrigatorio=True)}
    {campo("Valor da diária (R$)", "valor", valor, obrigatorio=True, inputmode="decimal",
           placeholder="150,00")}
    {campo("Início", "inicio", hora(d.get("inicio", "")), tipo="time", obrigatorio=True)}
    {campo("Término", "termino", hora(d.get("termino", "")), tipo="time", obrigatorio=True)}
    {campo("Quantidade de vagas", "vagas", d.get("vagas", 1), tipo="number",
           obrigatorio=True, min="1")}
    {campo("Cidade", "cidade", d.get("cidade", ""), obrigatorio=True)}
  </div>
  <fieldset><legend>💸 Prazo de pagamento</legend>
    <label class="campo"><span>Em quanto tempo o pagamento é efetuado? *</span>
      <select name="prazo_pagamento_dias" required>{opcoes_prazo}</select>
      <small>Contado a partir da data da diária. O freelancer vê esse
      prazo no card da vaga, antes de clicar EU VOU.</small></label>
    {campo("Outro prazo (dias) — só se não for uma opção acima",
           "prazo_pagamento_personalizado", personalizado, tipo="number",
           min="0", max="90", inputmode="numeric",
           placeholder="Ex.: 5")}
  </fieldset>
  {campo("Local", "local", d.get("local", ""), placeholder="Bairro / endereço de referência")}
  <label class="campo"><span>Descrição</span>
  <textarea name="descricao" rows="3">{esc(d.get("descricao", ""))}</textarea></label>
  <fieldset><legend>Liberação das vagas</legend>
    {campo("Abre para prioritários em", "libera_prioritarios_em",
           (d.get("libera_prioritarios_em") or "")[:16], tipo="datetime-local", obrigatorio=True)}
    {campo("Abre para todos em (opcional)", "libera_geral_em",
           (d.get("libera_geral_em") or "")[:16], tipo="datetime-local",
           dica="Deixe vazio para a diária ficar só entre os seus prioritários.")}
  </fieldset>
  <button class="btn btn-grande" type="submit">Salvar diária</button>
</form>"""


def card_diaria_freelancer(d, token, bloqueado_ate=None):
    if bloqueado_ate and d["meu_status"] not in ("interessado", "confirmado"):
        acao = (f'<span class="badge alerta">⛔ bloqueado por faltas até '
                f'{data_br(bloqueado_ate)}</span>')
    elif d["meu_status"] in ("interessado", "confirmado"):
        acao = (f'<span class="badge ok">{STATUS_INTERESSE[d["meu_status"]]}</span>'
                f'<form method="post" action="/diarias/{d["id"]}/desistir" class="inline">'
                f'{csrf(token)}<button class="btn btn-claro" type="submit">Desistir</button></form>')
    elif d["meu_status"] == "nao_confirmado":
        acao = '<span class="badge alerta">Não confirmado</span>'
    else:
        acao = (f'<form method="post" action="/diarias/{d["id"]}/eu-vou">'
                f'{csrf(token)}<button class="btn btn-euvou" type="submit">EU VOU</button></form>')
    selo = '<span class="badge destaque">Você é prioritário aqui</span>' if d.get("prioritario") else ""
    return f"""
<article class="cartao diaria">
  <div class="diaria-topo"><h3>{esc(d['funcao'])}</h3>
  <span class="valor">{dinheiro(d['valor_centavos'])}</span></div>
  <p class="meta empresa-linha">{avatar(d['empresa_nome'], d['empresa_id'],
        "logo", d.get("empresa_tem_logo"), d.get("empresa_logo_em"),
        classe="avatar avatar-mini")}<strong>{esc(d['empresa_nome'])}</strong>
  · {esc(d['categoria'])}</p>
  <p class="meta">{data_br(d['data'])} · {hora(d['inicio'])}–{hora(d['termino'])} ·
  {esc(d['cidade'])}{(' · ' + esc(d['local'])) if d['local'] else ''}</p>
  {prazo_pagamento_html(d)}
  <p class="meta">{d['vagas_restantes']} vaga(s) restante(s) de {d['vagas']}</p>
  {f'<details><summary>Detalhes da diária</summary><p>{esc(d["descricao"])}</p></details>' if d['descricao'] else ''}
  <div class="diaria-acoes">{selo}{acao}</div>
</article>"""


# ---------------------------------------------------------- avaliações

def reputacao(media, qtd):
    """★ 4,8 (12) ou 'sem avaliações ainda'. Média vem do banco."""
    if not qtd:
        return '<span class="reputacao sem">sem avaliações ainda</span>'
    texto = f"{float(media):.1f}".replace(".", ",")
    return (f'<span class="reputacao" title="{qtd} avaliação(ões)">'
            f'★ {texto} ({qtd})</span>')


def estrelas(nota):
    nota = int(nota or 0)
    return '<span class="estrelas" aria-label="' + str(nota) + ' de 5">' + \
        "★" * nota + "☆" * (5 - nota) + "</span>"


def form_avaliacao(acao, token, rotulo, nota_atual=None, comentario=""):
    """1–5 estrelas (radio) + comentário opcional. Reavaliar edita."""
    radios = ""
    for n in range(5, 0, -1):
        marcado = " checked" if nota_atual == n else ""
        radios += (f'<input type="radio" id="estrela-{n}-{abs(hash(acao)) % 99999}" '
                   f'name="estrelas" value="{n}"{marcado} required>'
                   f'<label for="estrela-{n}-{abs(hash(acao)) % 99999}" '
                   f'title="{n} estrela(s)">★</label>')
    return f"""
<form method="post" action="{acao}" class="form avaliacao-form">
  {csrf(token)}
  <p><strong>{esc(rotulo)}</strong></p>
  <div class="avaliacao-estrelas">{radios}</div>
  <label class="campo"><span>Comentário (opcional)</span>
  <textarea name="comentario" rows="2" maxlength="500"
    placeholder="Como foi?">{esc(comentario or "")}</textarea></label>
  <button class="btn btn-mini" type="submit">
    {"Atualizar avaliação" if nota_atual else "Enviar avaliação"}</button>
</form>"""


def lista_avaliacoes(avaliacoes):
    if not avaliacoes:
        return '<p class="vazio">Nenhuma avaliação ainda.</p>'
    itens = ""
    for a in avaliacoes:
        itens += f"""<article class="cartao avaliacao">
          <p>{estrelas(a['estrelas'])} <strong>{esc(a['avaliador_nome'])}</strong>
          <span class="meta">· {esc(a['funcao'])} · {data_br(a['criado_em'])}</span></p>
          {f"<p>{esc(a['comentario'])}</p>" if a['comentario'] else ""}
        </article>"""
    return itens


# ------------------------------------------- presença / pagamento / faltas

def badge_presenca(status):
    if status == "presente":
        return '<span class="badge ok">✓ presente</span>'
    if status == "ausente":
        return '<span class="badge alerta">✗ ausente</span>'
    return '<span class="badge neutro">sem marcação</span>'


def aviso_bloqueio_falta(resumo):
    """Banner do freelancer bloqueado (ou perto de bloquear)."""
    if not resumo:
        return ""
    bloqueio = resumo.get("bloqueio_atual")
    if bloqueio:
        return f"""<div class="flash erro" role="alert">
          ⛔ <strong>Bloqueado por faltas até {data_br(bloqueio['fim_em'])}
          às {hora(bloqueio['fim_em'])}</strong> ({bloqueio['dias']} dias,
          ciclo {bloqueio['ciclo']}). Nesse período você não consegue
          clicar EU VOU nem ser confirmado em nenhuma empresa.
          Reincidência aumenta o prazo: 7 → 14 → 30 → 60 → 90 dias.</div>"""
    if resumo.get("faltas_ciclo"):
        return f"""<div class="flash atencao" role="alert">
          ⚠️ Você tem <strong>{resumo['faltas_ciclo']} falta(s)</strong>
          neste ciclo. Com {resumo['faltas_para_bloqueio']} faltas, o
          bloqueio é de {resumo['proxima_duracao_dias']} dias em todas
          as empresas. Desistir avisando antes do início não conta
          como falta.</div>"""
    return ""


def resumo_presenca_html(resumo):
    if not resumo:
        return ""
    taxa = resumo.get("taxa_comparecimento")
    taxa_txt = (f"{taxa:.1f}".replace(".", ",") + "%"
                if taxa is not None else "—")
    return f"""<div class="numeros numeros-presenca">
      <div><strong>{resumo['presencas']}</strong><span>presenças</span></div>
      <div><strong>{resumo['faltas_total']}</strong><span>faltas no histórico</span></div>
      <div><strong>{taxa_txt}</strong><span>comparecimento</span></div>
      <div><strong>{resumo['faltas_ciclo']}/{resumo['faltas_para_bloqueio']}</strong>
      <span>faltas p/ bloqueio de {resumo['proxima_duracao_dias']} dias</span></div>
    </div>"""


def pagina_presenca(estado, token):
    """Lista de presença da empresa: marcar todos e fechar gera a conta."""
    diaria = estado["diaria"]
    fechada = estado["fechada"]
    linhas = ""
    for c in estado["confirmados"]:
        botoes = ""
        if not fechada and estado["abriu"]:
            for valor, rotulo, classe in (
                    ("presente", "✓ Foi", "btn"),
                    ("ausente", "✗ Não foi", "btn btn-perigo")):
                marcado = c["presenca_status"] == valor
                botoes += f"""
                <form method="post" class="inline"
                      action="/empresa/diarias/{diaria['id']}/presenca/marcar">
                  {csrf(token)}
                  <input type="hidden" name="freelancer_id"
                         value="{c['freelancer_id']}">
                  <input type="hidden" name="status" value="{valor}">
                  <button class="{classe} btn-mini{' presenca-marcada' if marcado else ''}"
                          type="submit" aria-pressed="{str(marcado).lower()}">
                    {rotulo}</button>
                </form>"""
        pagamento = ""
        if fechada and c["presenca_status"] == "presente":
            if c["pago_em"]:
                pagamento = ('<span class="badge ok">pago em '
                             f"{data_br(c['pago_em'])}</span>")
                if c["recebimento_confirmado_em"]:
                    pagamento += (' <span class="badge neutro">recebimento '
                                  'confirmado</span>')
            else:
                pagamento = f"""
                <form method="post" class="inline"
                      action="/empresa/diarias/{diaria['id']}/presenca/pagar">
                  {csrf(token)}
                  <input type="hidden" name="freelancer_id"
                         value="{c['freelancer_id']}">
                  <button class="btn btn-mini btn-ambar" type="submit">
                    Marcar {dinheiro(diaria['valor_centavos'])} como pago</button>
                </form>"""
        linhas += f"""<article class="cartao pessoa presenca-linha">
          <h3 class="com-avatar">{avatar(c['freelancer_nome'],
              c['freelancer_id'], "foto", c.get("freelancer_tem_foto"),
              c.get("freelancer_foto_em"))}
          {esc(c['freelancer_nome'])} {badge_presenca(c['presenca_status'])}</h3>
          <p class="meta">{reputacao(c.get('freelancer_reputacao_media'),
              c.get('freelancer_reputacao_qtd'))} ·
          {esc(c['freelancer_telefone'])} · {esc(c['freelancer_cidade'])}</p>
          <p>{badge_pagamento(c.get("pagamento")) if fechada else ""}</p>
          {chave_pix_html(c.get("freelancer_chave_pix"),
                          c.get("freelancer_chave_pix_tipo"))}
          <div class="presenca-acoes">{botoes}{pagamento}</div>
        </article>"""
    if not estado["abriu"]:
        corpo_lista = f"""<p class="vazio">A lista abre no início da diária:
          {data_br(diaria['data'])} às {hora(diaria['inicio'])}. Volte na
          chegada da equipe para marcar quem foi.</p>"""
        acao_fechar = ""
    elif fechada:
        lista = estado["lista"]
        a_pagar = sum(diaria["valor_centavos"] for c in estado["confirmados"]
                      if c["presenca_status"] == "presente" and not c["pago_em"])
        corpo_lista = f"""<div class="flash ok">Lista fechada em
          {dt_br(lista['fechada_em'])} · {estado['presentes']} presente(s) ·
          {estado['ausentes']} ausente(s) · total da diária
          <strong>{dinheiro(estado['total_centavos'])}</strong>
          {'· falta pagar ' + dinheiro(a_pagar) if a_pagar else '· tudo pago'}
          </div>"""
        acao_fechar = ""
        if a_pagar:
            acao_fechar = f"""
            <form method="post"
                  action="/empresa/diarias/{diaria['id']}/presenca/pagar">
              {csrf(token)}
              <button class="btn btn-grande btn-ambar" type="submit">
                Marcar todos como pagos ({dinheiro(a_pagar)})</button>
            </form>"""
    else:
        faltam = estado["faltam_marcar"]
        corpo_lista = f"""<p class="meta" data-presenca-progresso>
          {estado['marcados']} de {estado['total_confirmados']} marcado(s)
          {'— pode fechar a lista.' if not faltam else
           f'— faltam {faltam}. Todos precisam estar pontuados '
           '(presente ou ausente) para fechar.'}</p>
          <div class="progresso"><i style="width:{
              round(100 * estado['marcados'] / estado['total_confirmados'])
              if estado['total_confirmados'] else 0}%"></i></div>"""
        acao_fechar = f"""
        <form method="post"
              action="/empresa/diarias/{diaria['id']}/presenca/fechar"
              onsubmit="return confirm('Fechar a lista? Gera a conta do pagamento e as faltas entram no histórico. Depois, só a administração corrige.')">
          {csrf(token)}
          <button class="btn btn-grande" type="submit"
                  {'disabled' if faltam or not estado['total_confirmados'] else ''}>
            Fechar lista e gerar pagamento
            ({dinheiro(estado['total_centavos'])})</button>
        </form>"""
    return f"""
<p><a href="/empresa/diarias/{diaria['id']}">← Voltar para a diária</a></p>
<h1>Lista de presença</h1>
<p class="meta"><strong>{esc(diaria['funcao'])}</strong> ·
{data_br(diaria['data'])} · {hora(diaria['inicio'])}–{hora(diaria['termino'])} ·
{dinheiro(diaria['valor_centavos'])} por presente</p>
{prazo_pagamento_html(diaria)}
{corpo_lista}
{linhas or '<p class="vazio">Nenhum freelancer confirmado nesta diária.</p>'}
{acao_fechar}"""


def pagina_financeiro_empresa(financeiro):
    t = financeiro["totais"]
    linhas = ""
    for d in financeiro["diarias"]:
        linhas += f"""<article class="cartao">
          <div class="diaria-topo"><h3>{esc(d['funcao'])}</h3>
          <span class="valor">{dinheiro(d['total_centavos'])}</span></div>
          <p class="meta">{data_br(d['data'])} · {d['presentes']} presente(s) ·
          {d['ausentes']} ausente(s) · lista fechada em
          {data_br(d['fechada_em'])}</p>
          {prazo_pagamento_html(d)}
          <p>{badge_pagamento(d.get("pagamento"))}</p>
          <p class="meta">A pagar: <strong>{dinheiro(d['a_pagar_centavos'])}</strong> ·
          Pago: <strong>{dinheiro(d['pago_centavos'])}</strong></p>
          <a class="btn btn-claro btn-mini"
             href="/empresa/diarias/{d['id']}/presenca">Ver lista e pagamentos</a>
        </article>"""
    pendentes = ""
    for p in financeiro.get("pendentes", []):
        pendentes += f"""<article class="cartao pessoa">
          <div class="diaria-topo"><h3>{esc(p['freelancer_nome'])}</h3>
          <span class="valor">{dinheiro(p['valor_centavos'])}</span></div>
          <p class="meta">{esc(p['funcao'])} · {data_br(p['data'])} ·
          pagamento {rotulo_prazo(p.get("prazo_pagamento_dias"))}</p>
          <p>{badge_pagamento(p.get("pagamento"))}</p>
          {chave_pix_html(p.get("freelancer_chave_pix"),
                          p.get("freelancer_chave_pix_tipo"))}
          <a class="btn btn-claro btn-mini"
             href="/empresa/diarias/{p['diaria_id']}/presenca">Pagar / ver lista</a>
        </article>"""
    alerta = ""
    if t.get("atrasados_qtd"):
        alerta = f"""<div class="flash erro" role="alert">⚠️
          <strong>{t['atrasados_qtd']} pagamento(s) atrasado(s)</strong>
          somando {dinheiro(t['atrasados_centavos'])} — pague para manter
          sua reputação com os freelancers.</div>"""
    elif t.get("vencendo_hoje_qtd"):
        alerta = f"""<div class="flash atencao" role="alert">💸
          <strong>{t['vencendo_hoje_qtd']} pagamento(s) vence(m) hoje</strong>
          somando {dinheiro(t['vencendo_hoje_centavos'])}.</div>"""
    return f"""
<h1>Financeiro</h1>
<p class="meta">Contabilidade das listas de presença fechadas, com o prazo
de pagamento anunciado em cada diária. O Layon Work registra — o
pagamento em si é direto entre empresa e freelancer.</p>
{alerta}
<div class="numeros">
  <div><strong>{dinheiro(t['a_pagar_centavos'])}</strong><span>a pagar</span></div>
  <div><strong>{dinheiro(t.get('vencendo_hoje_centavos', 0))}</strong>
  <span>vencendo hoje ({t.get('vencendo_hoje_qtd', 0)})</span></div>
  <div><strong>{dinheiro(t.get('atrasados_centavos', 0))}</strong>
  <span>atrasado ({t.get('atrasados_qtd', 0)})</span></div>
  <div><strong>{dinheiro(t['pago_centavos'])}</strong><span>já pago</span></div>
  <div><strong>{t['presencas']}</strong><span>presenças</span></div>
  <div><strong>{t['ausencias']}</strong><span>ausências</span></div>
</div>
<h2>Pagamentos pendentes por freelancer</h2>
{pendentes or '<p class="vazio">Nenhum pagamento pendente. 🎉</p>'}
<h2>Diárias com lista fechada</h2>
{linhas or '<p class="vazio">Nenhuma lista fechada ainda. Feche a lista de presença de uma diária para gerar a conta aqui.</p>'}"""


def bloco_notificacoes_telefone():
    """Botão para ativar push no aparelho; o JS mostra o estado real
    (ativado/negado/não suportado). iPhone exige o app instalado."""
    return """
<section class="cartao" data-push-bloco>
  <h2>Notificações no telefone</h2>
  <p class="meta" data-push-estado>Verificando este aparelho…</p>
  <button class="btn" type="button" data-push-ativar hidden>
    🔔 Ativar notificações neste aparelho</button>
  <button class="btn btn-claro" type="button" data-instalar hidden>
    📲 Instalar o app no telefone</button>
  <p class="meta" data-instalar-ios hidden>No iPhone: toque em
  <strong>Compartilhar</strong> → <strong>Adicionar à Tela de Início</strong>,
  abra o app instalado e ative as notificações por lá.</p>
</section>"""


# ---------------------------------------------------- dashboard do admin
# Padrões 21st.dev reescritos em código próprio: Admin Dashboard Cards
# #45805 (KPI cards), Stats cards #51328 (count-up + tendência),
# Advanced Stats #19070 / Active Users Area Chart #29218 (área com
# gradiente). Sem biblioteca: SVG gerado no servidor, JS só atualiza.

def numero(n):
    return f"{int(n or 0):,}".replace(",", ".")


def percentual(v):
    return f"{float(v or 0):.1f}".replace(".", ",") + "%"


def mascarar_telefone(tel):
    digitos = "".join(c for c in (tel or "") if c.isdigit())
    if len(digitos) < 4:
        return "não informado"
    return f"(••) •••••-{digitos[-4:]}"


def _variacao_html(variacao, periodo):
    if variacao is None:
        return '<span class="dash-var neutra">novo no período</span>'
    sinal = "▲" if variacao > 0 else ("▼" if variacao < 0 else "•")
    classe = "sobe" if variacao > 0 else ("desce" if variacao < 0 else "neutra")
    texto = f"{abs(variacao):.1f}".replace(".", ",")
    return (f'<span class="dash-var {classe}">{sinal} {texto}% '
            f'vs. {periodo} dias anteriores</span>')


def _kpi(chave, rotulo, valor, formato="inteiro", detalhe="", variacao=None,
         periodo=30, destaque=False):
    if formato == "moeda":
        exibido = dinheiro(valor)
    elif formato == "percentual":
        exibido = percentual(valor)
    elif formato == "nota":
        exibido = ("—" if valor is None
                   else f"{float(valor):.2f}".replace(".", ",") + " ★")
    elif formato == "dias":
        exibido = ("—" if valor is None
                   else f"{float(valor):.1f}".replace(".", ",") + " dias")
    else:
        exibido = numero(valor)
    bruto = "" if valor is None else valor
    var = _variacao_html(variacao, periodo) if variacao is not None \
        or detalhe == "__variacao__" else ""
    det = "" if detalhe == "__variacao__" else detalhe
    return f"""<article class="dash-kpi{' destaque' if destaque else ''}">
      <span class="dash-kpi-rotulo">{esc(rotulo)}</span>
      <strong class="dash-kpi-valor" data-kpi="{chave}"
        data-formato="{formato}" data-valor="{bruto}">{esc(exibido)}</strong>
      {f'<span class="dash-kpi-detalhe" data-kpi-detalhe="{chave}">{esc(det)}</span>' if det else ''}
      {var}
    </article>"""


def _pontos_serie(serie, metrica, largura=640, altura=220, margem=14):
    valores = []
    for dia in serie:
        if metrica == "cadastros":
            valores.append(dia["empresas"] + dia["freelancers"])
        else:
            valores.append(dia.get(metrica, 0))
    maximo = max(valores) if valores else 0
    teto = maximo if maximo > 0 else 1
    passo = (largura - 2 * margem) / max(1, len(valores) - 1)
    pontos = []
    for i, v in enumerate(valores):
        x = margem + i * passo
        y = altura - margem - (v / teto) * (altura - 2 * margem)
        pontos.append((round(x, 1), round(y, 1)))
    return pontos, maximo


def _grafico_area(serie, metrica="cadastros"):
    pontos, maximo = _pontos_serie(serie, metrica)
    linha = "M" + " L".join(f"{x},{y}" for x, y in pontos)
    area = linha + f" L{pontos[-1][0]},206 L{pontos[0][0]},206 Z"
    circulos = "".join(
        f'<circle cx="{x}" cy="{y}" r="3" class="dash-ponto"/>'
        for x, y in pontos)
    primeiro = data_br(serie[0]["dia"]) if serie else ""
    ultimo = data_br(serie[-1]["dia"]) if serie else ""
    return f"""<svg class="dash-grafico" viewBox="0 0 640 220" role="img"
      aria-label="Gráfico dos últimos {len(serie)} dias" data-dash-grafico>
      <defs><linearGradient id="dash-grad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#f59e0b" stop-opacity=".55"/>
        <stop offset="100%" stop-color="#4338ca" stop-opacity=".05"/>
      </linearGradient></defs>
      <path d="{area}" fill="url(#dash-grad)" data-dash-area/>
      <path d="{linha}" fill="none" class="dash-linha" data-dash-linha/>
      <g data-dash-pontos>{circulos}</g>
      <text x="14" y="218" class="dash-eixo">{esc(primeiro)}</text>
      <text x="626" y="218" text-anchor="end" class="dash-eixo">{esc(ultimo)}</text>
      <text x="14" y="16" class="dash-eixo" data-dash-max>máx. {maximo}/dia</text>
    </svg>"""


def _barras(itens, rotulo_vazio):
    if not itens:
        return f'<p class="vazio">{esc(rotulo_vazio)}</p>'
    teto = max(i["diarias"] for i in itens) or 1
    linhas = ""
    for i in itens:
        largura = round(100 * i["diarias"] / teto, 1)
        linhas += f"""<div class="dash-barra-linha">
          <span class="dash-barra-rotulo">{esc(i['rotulo'])}</span>
          <span class="dash-barra-trilho"><i style="width:{largura}%"></i></span>
          <strong>{numero(i['diarias'])}</strong>
          <span class="meta">{numero(i['vagas'])} vaga(s)</span>
        </div>"""
    return linhas


def _ranking(itens, tipo):
    if not itens:
        return '<p class="vazio">Nada por aqui ainda.</p>'
    linhas = ""
    for pos, i in enumerate(itens, 1):
        media = i.get("avaliacao_media")
        nota = (f" · {float(media):.2f}".replace(".", ",") + " ★"
                if media is not None else "")
        detalhe = (f"{numero(i['diarias'])} diária(s) · "
                   f"{numero(i['confirmados'])} confirmado(s) · "
                   f"{dinheiro(i['valor_centavos'])}{nota}")
        linhas += f"""<div class="dash-ranking-linha">
          <span class="dash-pos">{pos}</span>
          <span class="dash-ranking-nome">{esc(i['nome'])}
            <small>{esc(detalhe)}</small></span>
        </div>"""
    return linhas


_ICONES_ATIVIDADE = {"cadastro": "👋", "diaria": "📋", "eu_vou": "🙋",
                     "confirmacao": "✅", "avaliacao": "⭐",
                     "presenca": "🧾", "bloqueio": "⛔"}


# ---------------------------------------------------------------- histórico

def _filtro_historico(acao, periodo_dias, busca, rotulo_busca):
    opcoes = ""
    for dias, rotulo in ((0, "Tudo"), (30, "Últimos 30 dias"),
                         (90, "Últimos 90 dias"), (365, "Último ano")):
        sel = " selected" if int(periodo_dias or 0) == dias else ""
        opcoes += f'<option value="{dias}"{sel}>{rotulo}</option>'
    return f"""<form method="get" action="{acao}" class="cartao form filtro-historico">
  <label class="campo"><span>Período</span>
  <select name="periodo">{opcoes}</select></label>
  <label class="campo"><span>{esc(rotulo_busca)}</span>
  <input type="search" name="busca" value="{esc(busca or '')}"
    placeholder="Nome…"></label>
  <button class="btn btn-mini" type="submit">Filtrar</button>
</form>"""


def _avaliacoes_historico(item, rotulo_dada, rotulo_recebida):
    partes = []
    if item.get("avaliacao_dada"):
        partes.append(f"{rotulo_dada} {estrelas(item['avaliacao_dada'])}")
    if item.get("avaliacao_recebida"):
        partes.append(
            f"{rotulo_recebida} {estrelas(item['avaliacao_recebida'])}")
    return ("<p class=\"meta\">" + " · ".join(partes) + "</p>"
            if partes else "")


def pagina_historico_empresa(historico, link_freelancer="/empresa/historico/freelancer/{}"):
    """Quem trabalhou em cada dia + diárias publicadas + totais."""
    t = historico["totais"]
    resumo = f"""<section class="numeros">
      <div ><strong>{t['diarias_publicadas']}</strong><span>diárias publicadas</span></div>
      <div ><strong>{t['mao_de_obra']}</strong><span>mão de obra contratada</span></div>
      <div ><strong>{t['presencas']}</strong><span>presenças</span></div>
      <div ><strong>{t['faltas']}</strong><span>faltas</span></div>
      <div ><strong>{dinheiro(t['pago_centavos'])}</strong><span>pago</span></div>
      <div ><strong>{dinheiro(t['a_pagar_centavos'])}</strong><span>a pagar</span></div>
    </section>"""
    dias_html = ""
    for grupo in historico["dias"]:
        itens = ""
        for item in grupo["itens"]:
            foto = avatar(item["freelancer_nome"], item["freelancer_id"],
                          "foto", item.get("freelancer_tem_imagem"),
                          item.get("freelancer_imagem_em"),
                          classe="avatar avatar-mini")
            itens += f"""<article class="cartao pessoa historico-item">
              <h3>{foto} <a href="{link_freelancer.format(item['freelancer_id'])}">{esc(item['freelancer_nome'])}</a>
              {badge_presenca(item['presenca_status'])}</h3>
              <p class="meta">{esc(item['funcao'])} · {hora(item['inicio'])}–{hora(item['fim'])} ·
              {dinheiro(item['valor_centavos'])}</p>
              <p>{prazo_pagamento_html(item)} {badge_pagamento(item.get('pagamento'))}</p>
              {chave_pix_html(item.get("freelancer_chave_pix"),
                              item.get("freelancer_chave_pix_tipo"))
               if item['presenca_status'] == 'presente' else ""}
              {_avaliacoes_historico(item, "Você avaliou", "Ele avaliou você")}
            </article>"""
        dias_html += f"""<section class="historico-dia">
          <h2>📅 {data_br(grupo['data'])} <span class="meta">
          {grupo['presentes']} presente(s) · {grupo['ausentes']} falta(s) ·
          {dinheiro(grupo['total_centavos'])}</span></h2>{itens}</section>"""
    if not dias_html:
        dias_html = ('<p class="vazio">Nenhuma lista de presença fechada '
                     'neste período ainda. Quando você fechar a presença '
                     'de uma diária, quem trabalhou aparece aqui por dia.</p>')
    diarias_html = ""
    for d in historico["diarias"]:
        diarias_html += f"""<article class="cartao">
          <h3>{esc(d['funcao'])} <span class="badge neutro">{esc(d['status'])}</span></h3>
          <p class="meta">{data_br(d['data'])} · {hora(d['inicio'])}–{hora(d['fim'])} ·
          {dinheiro(d['valor_centavos'])} · {d['confirmados']}/{d['vagas']} confirmado(s) ·
          {d['presentes']} presente(s) · {d['ausentes']} falta(s)</p>
          <p>{prazo_pagamento_html(d)}</p></article>"""
    return f"""<h1>Histórico da empresa</h1>
    <p class="meta">Quem trabalhou em cada dia, com valor, prazo e status
    do pagamento. Toque num nome para ver o histórico dele com você.</p>
    {resumo}
    {_filtro_historico("/empresa/historico", historico["periodo_dias"], historico["busca"], "Buscar freelancer")}
    {dias_html}
    <h2>Diárias publicadas</h2>
    {diarias_html or '<p class="vazio">Nenhuma diária publicada ainda.</p>'}"""


def pagina_historico_freelancer(historico):
    """Histórico completo do freelancer + faltas/bloqueios + totais."""
    t = historico["totais"]
    comparecimento = (f"{t['comparecimento_pct']}%"
                      if t["comparecimento_pct"] is not None else "—")
    resumo = f"""<section class="numeros">
      <div ><strong>{t['presencas']}</strong><span>diárias feitas</span></div>
      <div ><strong>{dinheiro(t['recebido_centavos'])}</strong><span>recebido</span></div>
      <div ><strong>{dinheiro(t['a_receber_centavos'])}</strong><span>a receber</span></div>
      <div ><strong>{comparecimento}</strong><span>comparecimento</span></div>
      <div ><strong>{t['confirmacoes']}</strong><span>confirmações</span></div>
      <div ><strong>{t['faltas']}</strong><span>faltas</span></div>
    </section>"""
    itens = ""
    for item in historico["itens"]:
        logo = avatar(item["empresa_nome"], item["empresa_id"], "logo",
                      item.get("empresa_tem_imagem"),
                      item.get("empresa_imagem_em"),
                      classe="avatar avatar-mini")
        presenca = (badge_presenca(item["presenca_status"])
                    if item.get("presenca_status") else
                    f'<span class="badge neutro">{esc(item["interesse_status"])}</span>')
        itens += f"""<article class="cartao historico-item">
          <h3>{logo} {esc(item['empresa_nome'])} {presenca}</h3>
          <p class="meta">{data_br(item['data'])} · {hora(item['inicio'])}–{hora(item['fim'])} ·
          {esc(item['funcao'])} · {dinheiro(item['valor_centavos'])}</p>
          <p>{prazo_pagamento_html(item)} {badge_pagamento(item.get('pagamento'))}</p>
          {_avaliacoes_historico(item, "Você avaliou", "A empresa avaliou você")}
        </article>"""
    if not itens:
        itens = ('<p class="vazio">Nenhum interesse ainda. Quando você '
                 'clicar EU VOU numa diária, ela entra no seu histórico.</p>')
    bloqueios = ""
    for b in historico["bloqueios"]:
        bloqueios += f"""<article class="cartao">
          <p>⛔ <strong>Bloqueio por faltas</strong> <span class="meta">
          ciclo {b['ciclo']} · {b['dias']} dias · {dt_br(b['inicio_em'])}
          até {dt_br(b['fim_em'])}</span></p></article>"""
    faltas = historico.get("faltas") or {}
    aviso_faltas = ""
    if faltas.get("faltas_recentes"):
        aviso_faltas = (f'<p class="meta">Faltas nos últimos 30 dias: '
                        f'<strong>{faltas["faltas_recentes"]}</strong> '
                        f'(3 faltas bloqueiam por 7 dias, escalando).</p>')
    return f"""<h1>Meu histórico</h1>
    <p class="meta">Todas as diárias que você pediu, fez ou faltou, com
    empresa, valor, prazo e status do pagamento.</p>
    {resumo}{aviso_faltas}
    {_filtro_historico("/historico", historico["periodo_dias"], historico["busca"], "Buscar empresa")}
    {itens}
    {('<h2>Bloqueios por faltas</h2>' + bloqueios) if bloqueios else ''}"""


def pagina_historico_freelancer_na_empresa(dados):
    """Ficha do freelancer só no contexto desta empresa."""
    f = dados["freelancer"]
    t = dados["totais"]
    foto = avatar(f["nome"], f["id"], "foto", f.get("tem_imagem"),
                  f.get("imagem_em"), classe="avatar")
    media = dados["avaliacao"]["media"]
    qtd = dados["avaliacao"]["qtd"]
    itens = ""
    for item in dados["itens"]:
        presenca = (badge_presenca(item["presenca_status"])
                    if item.get("presenca_status") else
                    f'<span class="badge neutro">{esc(item["interesse_status"])}</span>')
        itens += f"""<article class="cartao historico-item">
          <h3>{data_br(item['data'])} · {esc(item['funcao'])} {presenca}</h3>
          <p class="meta">{hora(item['inicio'])}–{hora(item['fim'])} ·
          {dinheiro(item['valor_centavos'])}</p>
          <p>{prazo_pagamento_html(item)} {badge_pagamento(item.get('pagamento'))}</p>
          {_avaliacoes_historico(item, "Você avaliou", "Ele avaliou você")}
        </article>"""
    return f"""<p><a href="/empresa/historico">← Histórico da empresa</a></p>
    <h1>{foto} {esc(f['nome'])}</h1>
    <p class="meta">{esc(f['cidade'])} · {reputacao(media, qtd)} ·
    histórico só nas suas diárias</p>
    {chave_pix_html(f.get("chave_pix"), f.get("chave_pix_tipo"))
     if f.get("chave_pix") else ""}
    <section class="numeros">
      <div ><strong>{t['diarias']}</strong><span>diárias com você</span></div>
      <div ><strong>{t['presencas']}</strong><span>presenças</span></div>
      <div ><strong>{t['faltas']}</strong><span>faltas</span></div>
      <div ><strong>{dinheiro(t['pago_centavos'])}</strong><span>pago a ele</span></div>
      <div ><strong>{dinheiro(t['a_pagar_centavos'])}</strong><span>a pagar</span></div>
    </section>
    {itens or '<p class="vazio">Sem diárias registradas.</p>'}"""


def pagina_historico_admin(dados):
    """Admin vê o histórico completo de um usuário."""
    u = dados["usuario"]
    cabecalho = f"""<p><a href="/admin">← Administração</a></p>
    <h1>Histórico de {esc(u['nome'])}</h1>
    <p class="meta">{esc(u['tipo'])} · {esc(u['cidade'])} · desde
    {data_br(u['criado_em'])}{' · bloqueado' if u['bloqueado'] else ''}</p>
    {chave_pix_html(u.get("chave_pix"), u.get("chave_pix_tipo"))
     if u["tipo"] == "freelancer" else ""}"""
    if u["tipo"] == "empresa":
        return cabecalho + pagina_historico_empresa(
            dados["historico"],
            link_freelancer="/admin/usuarios/{}/historico")
    return cabecalho + pagina_historico_freelancer(dados["historico"])


def dashboard_admin(dados, saude_extra, secoes_gestao):
    """HTML completo de /admin: dashboard dinâmica + gestão em abas."""
    import json as _json
    k = dados["kpis"]
    periodo = dados["periodo_dias"]
    per = dados["periodo"]
    var = per["variacoes"]
    saude = dict(dados["saude"])
    saude.update(saude_extra)

    def periodo_link(dias):
        ativo = " ativo" if periodo == dias else ""
        return (f'<a class="dash-periodo{ativo}" '
                f'href="/admin?periodo={dias}">{dias} dias</a>')

    kpis = "".join([
        _kpi("online_total", "Online agora", k["online_total"],
             detalhe=(f"{k['online_empresas']} empresa(s) · "
                      f"{k['online_freelancers']} freelancer(s) · "
                      f"{k['online_admin']} admin"),
             destaque=True),
        _kpi("empresas", "Empresas cadastradas", k["empresas"],
             detalhe="__variacao__", variacao=var["cad_empresas"],
             periodo=periodo),
        _kpi("freelancers", "Freelancers cadastrados", k["freelancers"],
             detalhe="__variacao__", variacao=var["cad_freelancers"],
             periodo=periodo),
        _kpi("diarias_abertas", "Diárias abertas agora", k["diarias_abertas"],
             detalhe=f"{numero(k['diarias_total'])} publicadas no total · "
                     f"{numero(k['diarias_hoje'])} hoje"),
        _kpi("vagas_ofertadas", "Vagas ofertadas", k["vagas_ofertadas"],
             detalhe="em diárias não canceladas"),
        _kpi("eu_vou_total", "EU VOU recebidos", k["eu_vou_total"],
             detalhe=f"{numero(k['aguardando'])} aguardando confirmação"),
        _kpi("confirmados", "Mão de obra conseguida", k["confirmados"],
             detalhe="__variacao__", variacao=var["confirmados"],
             periodo=periodo, destaque=True),
        _kpi("diarias_concluidas", "Diárias concluídas",
             k["diarias_concluidas"], detalhe="com confirmado e término passado"),
        _kpi("taxa_preenchimento", "Taxa de preenchimento",
             k["taxa_preenchimento"], formato="percentual",
             detalhe=f"confirmação de {percentual(k['taxa_confirmacao'])} "
                     "dos EU VOU"),
        _kpi("valor_confirmadas_centavos", "Valor das confirmadas",
             k["valor_confirmadas_centavos"], formato="moeda",
             detalhe="diária × confirmados (informativo)"),
        _kpi("valor_concluidas_centavos", "Valor das concluídas",
             k["valor_concluidas_centavos"], formato="moeda",
             detalhe="mão de obra já entregue"),
        _kpi("avaliacao_media", "Avaliação média", k["avaliacao_media"],
             formato="nota",
             detalhe=f"{numero(k['avaliacoes_qtd'])} avaliação(ões) visíveis"),
        _kpi("presencas", "Presenças confirmadas", k.get("presencas", 0),
             detalhe=f"{numero(k.get('ausencias', 0))} ausência(s) em "
                     "listas fechadas"),
        _kpi("taxa_comparecimento", "Comparecimento",
             k.get("taxa_comparecimento", 0), formato="percentual",
             detalhe="presentes ÷ marcados em listas fechadas"),
        _kpi("bloqueados_falta_agora", "Bloqueados por faltas agora",
             k.get("bloqueados_falta_agora", 0),
             detalhe=f"{numero(k.get('bloqueios_falta_total', 0))} "
                     "bloqueio(s) no histórico"),
        _kpi("listas_pendentes", "Listas de presença pendentes",
             k.get("listas_pendentes", 0),
             detalhe=f"{numero(k.get('listas_fechadas', 0))} lista(s) "
                     "já fechada(s)"),
        _kpi("valor_a_pagar_centavos", "A pagar (presenças)",
             k.get("valor_a_pagar_centavos", 0), formato="moeda",
             detalhe="listas fechadas aguardando pagamento"),
        _kpi("valor_pago_centavos", "Pago (presenças)",
             k.get("valor_pago_centavos", 0), formato="moeda",
             detalhe="marcado como pago pelas empresas"),
        _kpi("pagamentos_atrasados_qtd", "⚠️ Pagamentos atrasados",
             k.get("pagamentos_atrasados_qtd", 0),
             detalhe=(f"{dinheiro(k.get('pagamentos_atrasados_centavos', 0))} "
                      "vencidos sem pagar · "
                      f"{numero(k.get('pagamentos_vencendo_hoje_qtd', 0))} "
                      "vencendo hoje")),
        _kpi("prazo_medio_dias", "Prazo médio de pagamento",
             k.get("prazo_medio_dias"), formato="dias",
             detalhe="média do prazo anunciado nas diárias"),
    ])

    funil = ""
    for idx, etapa in enumerate(dados["funil"]):
        funil += f"""<div class="dash-funil-linha">
          <span class="dash-barra-rotulo">{esc(etapa['etapa'])}</span>
          <span class="dash-barra-trilho funil"><i data-funil-barra="{idx}"
            style="width:{etapa['pct']}%"></i></span>
          <strong data-funil-qtd="{idx}">{numero(etapa['qtd'])}</strong>
          <span class="meta" data-funil-pct="{idx}">{percentual(etapa['pct'])}</span>
        </div>"""

    atividades = ""
    for a in dados["atividades"]:
        icone = _ICONES_ATIVIDADE.get(a["tipo"], "•")
        atividades += f"""<li class="dash-atividade">
          <span class="dash-atividade-icone">{icone}</span>
          <span class="dash-atividade-texto">{esc(a['titulo'])}
            {f"<small>{esc(a['detalhe'])}</small>" if a.get('detalhe') else ''}
          </span>
          <time>{esc(dt_br(a['quando']))}</time>
        </li>"""
    atividades = atividades or '<p class="vazio">Nenhuma atividade ainda.</p>'

    def saude_item(chave, rotulo, valor, formato="inteiro"):
        exibido = numero(valor) if formato == "inteiro" else str(valor)
        return (f'<div class="dash-saude-item"><span>{esc(rotulo)}</span>'
                f'<strong data-saude="{chave}">{esc(exibido)}</strong></div>')

    saude_html = "".join([
        saude_item("banco", "Banco de dados", saude.get("banco", "—"), "texto"),
        saude_item("configurado", "Configurado",
                   "sim" if saude.get("configurado") else "não", "texto"),
        saude_item("uptime", "Processo no ar há", saude.get("uptime", "—"),
                   "texto"),
        saude_item("registros_principais", "Registros principais",
                   saude["registros_principais"]),
        saude_item("sessoes_validas", "Sessões válidas", k["sessoes_validas"]),
        saude_item("notificacoes_total", "Notificações enviadas",
                   saude["notificacoes_total"]),
        saude_item("notificacoes_nao_lidas", "Notificações não lidas",
                   saude["notificacoes_nao_lidas"]),
        saude_item("push_assinaturas", "Aparelhos com push ativo",
                   saude["push_assinaturas"]),
        saude_item("prioritarios_total", "Prioritários cadastrados",
                   saude["prioritarios_total"]),
        saude_item("imagens_total", "Logos/fotos no banco",
                   saude["imagens_total"]),
        saude_item("categorias_ativas", "Categorias ativas",
                   saude["categorias_ativas"]),
        saude_item("auditoria_total", "Eventos de auditoria",
                   saude["auditoria_total"]),
        saude_item("bloqueados", "Contas bloqueadas", k["bloqueados"]),
        saude_item("avaliacoes_ocultas", "Avaliações ocultas",
                   k["avaliacoes_ocultas"]),
    ])

    dados_json = _json.dumps(
        {"serie": dados["serie"], "periodo_dias": periodo},
        ensure_ascii=False).replace("</", "<\\/")

    return f"""
<section class="dash" data-dashboard data-periodo="{periodo}">
  <div class="dash-topo">
    <div>
      <h1>Administração geral</h1>
      <p class="meta">Como anda o Layon Work, em números reais do banco.
      Online = atividade nos últimos {dados['janela_online_min']} minutos.
      Atualiza sozinho a cada 30s ·
      <span data-dash-atualizado>atualizado às {esc(hora(dados['gerado_em']))}</span></p>
    </div>
    <div class="dash-periodos">{periodo_link(14)}{periodo_link(30)}</div>
  </div>

  <div class="dash-kpis">{kpis}</div>

  <article class="cartao dash-cartao">
    <div class="dash-cartao-topo">
      <h2>Movimento por dia</h2>
      <div class="dash-metricas" role="tablist">
        <button type="button" class="ativo" data-dash-metrica="cadastros">Cadastros</button>
        <button type="button" data-dash-metrica="diarias">Diárias</button>
        <button type="button" data-dash-metrica="eu_vou">EU VOU</button>
        <button type="button" data-dash-metrica="confirmados">Confirmações</button>
      </div>
    </div>
    {_grafico_area(dados['serie'])}
    <p class="meta">Últimos {periodo} dias · no período:
      {numero(per['cad_empresas'])} empresa(s) e
      {numero(per['cad_freelancers'])} freelancer(s) novos,
      {numero(per['diarias'])} diária(s), {numero(per['eu_vou'])} EU VOU,
      {numero(per['confirmados'])} confirmação(ões).</p>
  </article>

  <article class="cartao dash-cartao">
    <h2>Funil da operação</h2>
    {funil}
    <p class="meta">De cada diária publicada, quantas receberam
    interessados, lotaram as vagas e foram concluídas.</p>
  </article>

  <div class="dash-grade">
    <article class="cartao dash-cartao">
      <h2>Diárias por categoria</h2>
      {_barras(dados['recortes']['categoria'], 'Nenhuma diária ainda.')}
    </article>
    <article class="cartao dash-cartao">
      <h2>Diárias por cidade</h2>
      {_barras(dados['recortes']['cidade'], 'Nenhuma diária ainda.')}
    </article>
    <article class="cartao dash-cartao">
      <h2>Empresas mais ativas</h2>
      {_ranking(dados['rankings']['empresas'], 'empresa')}
    </article>
    <article class="cartao dash-cartao">
      <h2>Freelancers mais confirmados</h2>
      {_ranking(dados['rankings']['freelancers'], 'freelancer')}
    </article>
  </div>

  <article class="cartao dash-cartao">
    <h2>Últimas atividades</h2>
    <ul class="dash-atividades">{atividades}</ul>
  </article>

  <article class="cartao dash-cartao">
    <h2>Saúde do sistema</h2>
    <div class="dash-saude">{saude_html}</div>
  </article>

  <script type="application/json" id="dash-dados">{dados_json}</script>
</section>

<nav class="dash-abas" aria-label="Gestão">
  <button type="button" class="ativo" data-dash-aba="usuarios">Usuários</button>
  <button type="button" data-dash-aba="diarias">Diárias recentes</button>
  <button type="button" data-dash-aba="avaliacoes">Avaliações</button>
  <button type="button" data-dash-aba="presencas">Presenças e bloqueios</button>
  <button type="button" data-dash-aba="categorias">Categorias</button>
</nav>
{secoes_gestao}"""



# ------------------------------------------------- cobrança da plataforma
# Versão com checkout Mercado Pago: primeiras 10 confirmações de
# teste gratuitas por empresa; depois, fatura semanal de R$ 10 por
# confirmação trabalhada, Pix dentro do sistema.
_ESTADOS_FATURA = {
    "paga": ("✅ Paga", "ok"),
    "vencida": ("⚠️ Vencida", "alerta"),
    "semana_atual": ("🗓️ Semana atual", "neutro"),
    "aguardando_vencimento": ("⏳ Aguardando vencimento", "neutro"),
    "sem_saldo": ("Sem saldo a pagar", "neutro"),
    "cancelada": ("Cancelada", "neutro"),
}


def badge_fatura(fatura):
    rotulo, classe = _ESTADOS_FATURA.get(fatura.get("estado"),
                                         (fatura.get("status", ""), "neutro"))
    return f'<span class="badge {classe}">{esc(rotulo)}</span>'


def _semana_rotulo(fatura):
    return (f"Semana de {data_br(fatura['semana_inicio'])} a "
            f"{data_br(fatura['semana_fim'])}")


def pagina_faturas_empresa(faturas, cfg, pausada, saldo=None):
    aviso = ""
    if pausada:
        aviso = ('<div class="flash erro" role="alert">⛔ <strong>'
                 'Publicação de novas diárias pausada</strong> por fatura '
                 'vencida. Quite o saldo abaixo para voltar a publicar.'
                 '</div>')
    if not cfg["ativa"]:
        aviso += ('<div class="flash atencao">A cobrança da plataforma '
                  'está desligada no momento — nenhuma fatura nova é '
                  'gerada.</div>')
    elif not cfg["mercado_pago_configurado"]:
        aviso += ('<div class="flash atencao">Cobrança ainda não '
                  'ativada: o pagamento por Pix dentro do sistema ainda '
                  'não foi ligado pela administração. Suas faturas '
                  'ficam registradas aqui.</div>')
    em_aberto = sum(f["saldo_centavos"] for f in faturas
                    if f["estado"] in ("vencida", "semana_atual",
                                       "aguardando_vencimento")
                    and f["saldo_centavos"] > 0)
    cartoes = ""
    for f in faturas:
        cartoes += f"""<article class="cartao">
          <h3>{_semana_rotulo(f)} {badge_fatura(f)}</h3>
          <p class="meta">{f['qtd_itens']} confirmação(ões) trabalhada(s)
          ({f.get('qtd_gratuitas', 0)} de teste gratuito ·
          {f.get('qtd_isentas', 0)} isenta(s) ·
          {f.get('qtd_cobradas', 0)} cobrada(s))
          · total {dinheiro(f['total_centavos'])}
          {'· saldo <strong>' + dinheiro(f['saldo_centavos']) + '</strong>'
           if f['saldo_centavos'] > 0 else ''}
          · vencimento {data_br(f['vencimento'])}</p>
          <a class="btn btn-mini" href="/empresa/faturas/{f['id']}">
          Ver extrato{' e pagar' if f['saldo_centavos'] > 0 and f['estado'] != 'paga' else ''}</a>
        </article>"""
    cartoes = cartoes or ('<p class="vazio">Nenhuma fatura ainda. '
                          'Quando um freelancer confirmado trabalhar e a '
                          'lista de presença fechar, a confirmação entra '
                          'na fatura da semana.</p>')
    saldo = saldo or {"cota": cfg.get("cota_gratuita", 0), "usadas": 0,
                      "restantes": cfg.get("cota_gratuita", 0)}
    if saldo.get("isenta"):
        aviso += ('<div class="flash ok">✅ <strong>Sua empresa está '
                  'isenta da taxa da plataforma.</strong> As '
                  'confirmações trabalhadas entram no extrato a '
                  'R$ 0 como "isento", sem gerar fatura a pagar e sem '
                  'usar o teste gratuito.</div>')
    return f"""<h1>🧾 Minhas faturas</h1>
    {aviso}
    <p class="meta">🎁 <strong>Teste gratuito: as primeiras
    {saldo['cota']} confirmações trabalhadas da sua empresa são
    grátis.</strong> A partir da {saldo['cota'] + 1}ª, você paga
    {dinheiro(cfg['preco_centavos'])} por freelancer confirmado que
    realmente trabalhou — falta não é cobrada e o freelancer não paga
    nada. A fatura fecha no domingo e vence {cfg['carencia_dias']}
    dia(s) depois.</p>
    <div class="numeros">
      <div><strong>{saldo['usadas']}/{saldo['cota']}</strong>
      <span>teste gratuito usado · restam {saldo['restantes']}</span></div>
      <div><strong>{dinheiro(em_aberto)}</strong><span>em aberto</span></div>
      <div><strong>{len(faturas)}</strong><span>fatura(s)</span></div>
    </div>
    {cartoes}"""


def pagina_fatura_detalhe(fatura, cfg, token, email_cobranca="",
                          saldo=None):
    itens = ""
    for i in fatura["itens"]:
        itens += f"""<article class="cartao">
          <p><strong>{data_br(i['data'])}</strong> · {esc(i['descricao'])}
          <span class="meta">· {'R$ 0,00 (isento)' if i.get('isento') else 'R$ 0,00 (teste gratuito)' if i.get('gratuito') else dinheiro(i['valor_centavos'])}</span></p>
        </article>"""
    itens = itens or '<p class="vazio">Nenhum item nesta fatura.</p>'
    pagamento = ""
    if fatura["saldo_centavos"] <= 0 and fatura["estado"] != "paga":
        pagamento = ('<div class="flash ok">🎁 Nada a pagar nesta '
                     'fatura: as confirmações dela estão isentas, '
                     'dentro do teste gratuito ou cobertas por '
                     'crédito. Nenhum Pix é gerado.</div>')
    if fatura["estado"] == "paga":
        forma = {"mercado_pago": "Pix (Mercado Pago)",
                 "manual": "baixa manual da administração",
                 "credito": "crédito"}.get(fatura.get("forma_pagamento"),
                                            fatura.get("forma_pagamento")
                                            or "")
        pagamento = (f'<div class="flash ok">✅ Fatura paga'
                     f'{" via " + esc(forma) if forma else ""}'
                     f'{" em " + dt_br(fatura["paga_em"]) if fatura.get("paga_em") else ""}.'
                     '</div>')
    elif fatura["saldo_centavos"] > 0:
        if not cfg["mercado_pago_configurado"]:
            pagamento = ('<div class="flash atencao">Cobrança ainda não '
                         'ativada: o pagamento por Pix dentro do sistema '
                         'ainda não foi ligado pela administração.</div>')
        else:
            pix = fatura.get("pix")
            bloco_pix = ""
            if pix and pix["valor_centavos"] == fatura["saldo_centavos"]:
                imagem = ""
                if pix.get("qr_code_base64"):
                    imagem = (f'<p class="centro"><img alt="QR code do Pix" '
                              f'width="220" height="220" '
                              f'src="data:image/png;base64,'
                              f'{esc(pix["qr_code_base64"])}"></p>')
                bloco_pix = f"""{imagem}
                <label class="campo"><span>Pix copia e cola
                ({dinheiro(pix['valor_centavos'])}, válido até
                {dt_br(pix['expira_em'])})</span>
                <input type="text" readonly value="{esc(pix['qr_code'])}"
                onclick="this.select()"></label>
                <form method="post"
                      action="/empresa/faturas/{fatura['id']}/verificar">
                  {csrf(token)}
                  <button class="btn btn-grande" type="submit">
                  Já paguei — verificar pagamento</button>
                </form>"""
            pagamento = f"""<section class="cartao form">
              <h2>Pagar {dinheiro(fatura['saldo_centavos'])} no Pix</h2>
              <p class="meta">A cobrança é gerada no valor exato do
              saldo desta fatura, dentro do sistema, pelo Mercado
              Pago. Pagou, a baixa é automática.</p>
              {bloco_pix}
              <form method="post"
                    action="/empresa/faturas/{fatura['id']}/pix">
                {csrf(token)}
                {campo("E-mail do pagador (para o Mercado Pago)",
                       "email_cobranca", email_cobranca or "",
                       tipo="email", obrigatorio=True)}
                <button class="btn{' btn-claro' if bloco_pix else ' btn-grande'}"
                        type="submit">
                {'Gerar novo Pix' if bloco_pix else 'Gerar Pix para pagar'}
                </button>
              </form>
            </section>"""
    return f"""<h1>🧾 {_semana_rotulo(fatura)}</h1>
    <p>{badge_fatura(fatura)}</p>
    <div class="numeros">
      <div><strong>{dinheiro(fatura['total_centavos'])}</strong>
      <span>total ({fatura.get('qtd_gratuitas', 0)} de teste gratuito ·
      {fatura.get('qtd_isentas', 0)} isenta(s) ·
      {fatura.get('qtd_cobradas', 0)} cobrada(s))</span></div>
      {f"<div><strong>{saldo['usadas']}/{saldo['cota']}</strong><span>teste gratuito usado · restam {saldo['restantes']}</span></div>" if saldo else ''}
      <div><strong>{dinheiro(max(fatura['saldo_centavos'], 0))}</strong>
      <span>saldo · vence {data_br(fatura['vencimento'])}</span></div>
    </div>
    {pagamento}
    <h2>Extrato</h2>
    {itens}
    <p><a href="/empresa/faturas">← Todas as faturas</a></p>"""


def pagina_cobranca_admin(cfg, resumo, faturas, token, cotas=None):
    preco = f"{cfg['preco_centavos'] / 100:.2f}".replace(".", ",")
    linhas = ""
    for f in faturas:
        acoes = ""
        if f["estado"] != "paga" and f["saldo_centavos"] > 0:
            acoes = f"""
            <form method="post" class="inline"
                  action="/admin/cobranca/faturas/{f['id']}/paga"
                  onsubmit="return confirm('Marcar esta fatura como paga manualmente?')">
              {csrf(token)}
              <button class="btn btn-mini btn-claro" type="submit">
              Marcar paga (manual)</button>
            </form>"""
            if f["estado"] == "vencida":
                acoes += f"""
            <form method="post" class="inline"
                  action="/admin/cobranca/empresas/{f['empresa_id']}/liberar">
              {csrf(token)}
              <button class="btn btn-mini btn-claro" type="submit">
              Liberar publicação</button>
            </form>"""
        linhas += f"""<article class="cartao">
          <h3>{esc(f['empresa_nome'])} {badge_fatura(f)}</h3>
          <p class="meta">{_semana_rotulo(f)} · {f['qtd_itens']}
          confirmação(ões) ({f.get('qtd_gratuitas', 0)} de teste ·
          {f.get('qtd_isentas', 0)} isenta(s) ·
          {f.get('qtd_cobradas', 0)} cobrada(s))
          · total {dinheiro(f['total_centavos'])}
          · saldo {dinheiro(max(f['saldo_centavos'], 0))}
          · vencimento {data_br(f['vencimento'])}</p>
          {acoes}
        </article>"""
    linhas = linhas or '<p class="vazio">Nenhuma fatura gerada ainda.</p>'
    estado_mp = ("✅ Mercado Pago configurado (access token presente)"
                 if cfg["mercado_pago_configurado"] else
                 "⚠️ Mercado Pago ainda não configurado — falta a "
                 "variável MERCADO_PAGO_ACCESS_TOKEN no Render")
    return f"""<h1>💰 Cobrança da plataforma</h1>
    <p class="meta">{estado_mp}. O token nunca aparece aqui nem em
    log: ele vive só na variável de ambiente.</p>
    <div class="numeros">
      <div><strong>{dinheiro(resumo['faturado'])}</strong>
      <span>faturado</span></div>
      <div><strong>{dinheiro(resumo['recebido'])}</strong>
      <span>recebido</span></div>
      <div><strong>{dinheiro(resumo['em_aberto'])}</strong>
      <span>em aberto</span></div>
      <div><strong>{dinheiro(resumo['atrasado'])}</strong>
      <span>atrasado ({resumo['faturas_atrasadas']} fatura(s))</span></div>
    </div>
    <form method="post" action="/admin/cobranca/configuracao"
          class="cartao form">
      <h2>Configuração</h2>
      <label class="check"><input type="checkbox" name="ativa" value="1"
      {'checked' if cfg['ativa'] else ''}> Cobrança ativa
      (desligada: nenhuma fatura nova é gerada e ninguém é pausado)</label>
      {campo("Preço por confirmação trabalhada (R$)", "preco", preco,
             obrigatorio=True,
             dica="Vale para itens novos; fatura já gerada mantém o preço da época.")}
      {campo("Confirmações gratuitas de teste por empresa", "cota_gratuita",
             cfg.get('cota_gratuita', 10), tipo="number", obrigatorio=True,
             dica="As primeiras confirmações trabalhadas de cada empresa são grátis; da seguinte em diante cobra o preço acima. Mudar a cota não reprecifica item já lançado.")}
      {campo("Carência após o fechamento da semana (dias)", "carencia",
             cfg['carencia_dias'], tipo="number", obrigatorio=True,
             dica="Vencida além da carência, a empresa pausa para publicar até quitar.")}
      {csrf(token)}
      <button class="btn" type="submit">Salvar configuração</button>
    </form>
    <h2>🎁 Teste gratuito e isenção por empresa</h2>
    <p class="meta">Empresa <strong>isenta</strong> não gera cobrança:
    confirmação trabalhada entra a R$ 0 como "isento", sem usar o
    teste gratuito e sem pausar por fatura vencida. Retirar a isenção
    vale só para itens novos. Isso é decisão interna — não aparece em
    página pública/de vendas; a empresa vê no próprio extrato.</p>
    {''.join(f"""<article class="cartao"><h3>{esc(c['empresa_nome'])}
      {'<span class="badge ok">ISENTA</span>' if c.get('isenta_cobranca') else ''}</h3>
      <p class="meta">teste: {c['usadas']}/{c['cota']} usadas ·
      restam {c['restantes']} gratuita(s)
      {f"· isenta desde {dt_br(c['isenta_cobranca_em'])}" if c.get('isenta_cobranca') and c.get('isenta_cobranca_em') else ''}</p>
      <form method="post" class="inline"
        action="/admin/cobranca/empresas/{c['empresa_id']}/isencao"
        onsubmit="return confirm('{'Retirar a isenção desta empresa? Vale só para confirmações novas.' if c.get('isenta_cobranca') else 'Isentar esta empresa da taxa da plataforma?'}')">
        {csrf(token)}
        <input type="hidden" name="isenta" value="{'0' if c.get('isenta_cobranca') else '1'}">
        <button class="btn btn-mini {'btn-perigo' if c.get('isenta_cobranca') else 'btn-claro'}" type="submit">
        {'Retirar isenção' if c.get('isenta_cobranca') else 'Isentar empresa'}</button>
      </form></article>"""
      for c in (cotas or [])) or '<p class="vazio">Nenhuma empresa cadastrada.</p>'}
    <h2>Faturas por empresa/semana</h2>
    {linhas}"""


# ------------------------------------------------------------- portaria

def bloco_portaria_empresa(portaria, link, token):
    """Seção Portaria no painel da empresa: cadastro (nome do portão)
    + sublink exclusivo bem visível para o admin da empresa copiar e
    enviar à portaria. Sem e-mail (decisão do João, 2026-12-22)."""
    nome = portaria["nome"] if portaria else "Portaria"
    if portaria and link:
        texto_envio = ("Olá! Este é o link da portaria no Layon Work. "
                       "Os freelancers confirmados aparecem aqui "
                       f"automaticamente para liberar a entrada: {link}")
        estado_link = f"""
      <p class="meta"><strong>Sublink exclusivo da sua portaria</strong> —
      copie e envie para a portaria. Quem tem o link vê só os
      confirmados da sua empresa, sem login, e as confirmações
      aparecem lá automaticamente:</p>
      <p><input id="link-portaria" type="text" readonly value="{esc(link)}"
        style="width:100%;padding:.7rem;border:1.5px solid var(--linha);
        border-radius:12px" onclick="this.select()"></p>
      <p>
        <button class="btn" type="button" id="copiar-link-portaria"
          onclick="copiarLinkPortaria()">📋 Copiar link</button>
        <a class="btn btn-claro" target="_blank" rel="noopener"
          href="https://wa.me/?text={quote(texto_envio)}">💬 Enviar para a portaria</a>
        <a class="btn btn-claro" href="{esc(link)}" target="_blank"
          rel="noopener">Abrir página da portaria</a>
      </p>
      <script>
      function copiarLinkPortaria() {{
        var campo = document.getElementById('link-portaria');
        var botao = document.getElementById('copiar-link-portaria');
        function feito() {{ botao.textContent = '✅ Link copiado'; }}
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(campo.value).then(feito, function() {{
            campo.select(); document.execCommand('copy'); feito();
          }});
        }} else {{
          campo.select(); document.execCommand('copy'); feito();
        }}
      }}
      </script>
      <form method="post" action="/empresa/portaria/regenerar" class="inline"
        onsubmit="return confirm('Gerar um link novo? O link atual para de funcionar na hora e você precisa enviar o novo para a portaria.')">
        {csrf(token)}<button class="btn btn-claro" type="submit">🔄 Gerar link novo</button>
      </form>
      <form method="post" action="/empresa/portaria/revogar" class="inline"
        onsubmit="return confirm('Revogar o link? A página da portaria sai do ar até você gerar outro.')">
        {csrf(token)}<button class="btn btn-perigo" type="submit">Revogar link</button>
      </form>"""
    elif portaria:
        estado_link = ('<p class="meta">⚠️ O link da portaria está revogado — '
                       'salve o cadastro para gerar um link novo e enviar '
                       'para a portaria.</p>')
    else:
        estado_link = ('<p class="meta">Cadastre a portaria e o sistema gera '
                       'o sublink exclusivo dela na hora, para você copiar '
                       'e enviar para a portaria.</p>')
    return f"""
<section class="cartao" id="portaria">
  <h2>🚪 Portaria — liberar entrada</h2>
  <p class="meta">A portaria é avisada automaticamente: confirmou um
  freelancer, o nome aparece no link da portaria (foto, função e
  horário) e a liberação é automática — sem CPF, sem telefone, sem
  chave Pix. Você só copia o sublink abaixo e envia para a portaria
  uma vez.</p>
  <form method="post" action="/empresa/portaria" class="form">
    {csrf(token)}
    {campo("Nome do local / portão", "nome", nome, obrigatorio=True,
           dica="Ex.: Portaria principal, Portão B, Recepção do buffet")}
    <button class="btn" type="submit">Salvar portaria</button>
  </form>
  {estado_link}
</section>"""

def pagina_portaria(dados, token):
    """Página pública da portaria (link exclusivo): grande, legível de
    longe, atualiza sozinha a cada 30s. Só confirmados."""
    portaria = dados["portaria"]
    momento = dados["momento"]
    cartoes = ""
    for i in dados["itens"]:
        if i.get("freelancer_tem_foto"):
            foto = (f'<img class="portaria-foto" '
                    f'src="/portaria/{esc(token)}/foto/{i["freelancer_id"]}" '
                    f'alt="{esc(i["freelancer_nome"])}">')
        else:
            foto = (f'<span class="portaria-foto portaria-iniciais">'
                    f'{esc(iniciais(i["freelancer_nome"]))}</span>')
        selo = ('<span class="badge ok">✅ Horário chegou — liberar</span>'
                if i["chegou_horario"] else
                '<span class="badge destaque">🕐 Aguardando horário</span>')
        local = " · ".join(x for x in (i.get("local"), i.get("cidade")) if x)
        cartoes += f"""
      <article class="portaria-cartao">
        {foto}
        <div>
          <h2>{esc(i["freelancer_nome"])}</h2>
          <p class="portaria-funcao">{esc(i["funcao"])} · {esc(i["empresa_nome"])}</p>
          <p class="portaria-hora">📅 {data_br(i["data"])} · 🕐 início às {hora(i["inicio"])}</p>
          {f'<p class="meta">📍 {esc(local)}</p>' if local else ""}
          <p>{selo}</p>
        </div>
      </article>"""
    if not cartoes:
        cartoes = ('<p class="portaria-vazio">Nenhum freelancer confirmado '
                   'para hoje / próximas horas.</p>')
    atualizado = momento.strftime("%H:%M:%S")
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="30">
<meta name="robots" content="noindex, nofollow">
<title>Portaria · {esc(portaria["empresa_nome"])} · Layon Work</title>
<meta name="theme-color" content="#2b2a6b">
<link rel="stylesheet" href="/static/style.css?v={ASSET_VERSAO}">
<style>
.portaria-pagina{{max-width:820px;margin:0 auto;padding:1rem}}
.portaria-topo{{background:linear-gradient(150deg,var(--indigo),var(--indigo-2));
color:#fff;border-radius:18px;padding:1.2rem;margin-bottom:1rem}}
.portaria-topo h1{{margin:.1rem 0;font-size:1.7rem}}
.portaria-cartao{{display:flex;gap:1rem;align-items:center;background:var(--cartao);
border:1px solid var(--linha);border-radius:18px;padding:1rem;margin:.7rem 0}}
.portaria-cartao h2{{margin:.1rem 0;font-size:1.45rem}}
.portaria-foto{{width:96px;height:96px;border-radius:20px;object-fit:cover;flex:none}}
.portaria-iniciais{{display:inline-flex;align-items:center;justify-content:center;
background:#eef0ff;color:var(--indigo);font-size:2rem;font-weight:800}}
.portaria-funcao{{font-size:1.1rem;margin:.2rem 0}}
.portaria-hora{{font-size:1.05rem;font-weight:700;margin:.2rem 0}}
.portaria-vazio{{font-size:1.15rem;color:var(--muted);padding:1.5rem 0}}
</style></head>
<body><main class="portaria-pagina">
  <header class="portaria-topo">
    <p style="margin:0;opacity:.85">🚪 {esc(portaria["nome"])}</p>
    <h1>{esc(portaria["empresa_nome"])}</h1>
    <p style="margin:.2rem 0 0">Confirmados para liberar a entrada ·
    atualizado às {atualizado} (atualiza sozinho)</p>
  </header>
  {cartoes}
  <footer class="rodape">Layon Work — só quem está nesta lista foi confirmado pela empresa.</footer>
</main></body></html>"""
