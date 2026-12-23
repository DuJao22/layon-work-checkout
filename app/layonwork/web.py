"""Rotas HTTP do Layon Work (stdlib, sem dependências).

Sessão por cookie HttpOnly; CSRF por token derivado da sessão em todo POST
autenticado. Páginas protegidas por papel (empresa/freelancer/admin).
"""
import base64
import gzip
import hashlib
import re as _re
import hmac
import json
import os
import re
from datetime import date
from html import escape as esc
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from . import cobranca
from . import domain as dom
from . import portaria as portaria_mod
from . import push as push_mod
from . import pwa
from . import templates as tpl
from .db import abrir_banco, inicializar

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def _minificar_css(texto):
    texto = _re.sub(r"/\*.*?\*/", "", texto, flags=_re.S)
    texto = _re.sub(r"\s+", " ", texto)
    texto = _re.sub(r"\s*([{}:;,>])\s*", r"\1", texto)
    return texto.replace(";}", "}").strip()


def _minificar_js(texto):
    # Conservador: remove comentários de linha inteira e espaços no fim.
    linhas = [l.rstrip() for l in texto.splitlines()
              if not l.strip().startswith("//")]
    return "\n".join(l for l in linhas if l.strip())


def _carregar_estaticos():
    """CSS/JS em memória, minificados e já com gzip + ETag calculados.

    Servir estático vira só devolver bytes prontos — zero leitura de disco
    e zero compressão por requisição. A versão (hash) vai na URL e o
    cache é imutável: o navegador baixa uma vez e nunca mais, até mudar.
    """
    ativos = {}
    for nome, tipo in (("style.css", "text/css"),
                       ("app.js", "application/javascript")):
        with open(os.path.join(STATIC_DIR, nome), encoding="utf-8") as f:
            texto = f.read()
        minificado = (_minificar_css(texto) if nome.endswith(".css")
                      else _minificar_js(texto)).encode()
        ativos[nome] = {
            "tipo": tipo + "; charset=utf-8",
            "corpo": minificado,
            "gzip": gzip.compress(minificado, 9),
            "etag": '"' + hashlib.sha256(minificado).hexdigest()[:24] + '"',
        }
    versao = hashlib.sha256(
        b"".join(a["corpo"] for a in ativos.values())).hexdigest()[:12]
    tpl.ASSET_VERSAO = versao
    return ativos, versao


ESTATICOS, ASSET_VERSAO = _carregar_estaticos()


def _periodo_query(query):
    """Período do histórico: só valores conhecidos (0 = tudo)."""
    try:
        dias = int(query.get("periodo", ["0"])[0])
    except (TypeError, ValueError):
        return 0
    return dias if dias in (30, 90, 365) else 0


def _csrf(token_sessao):
    return hmac.new(b"layonwork-csrf", (token_sessao or "").encode(),
                    hashlib.sha256).hexdigest()[:32]


class App:
    def __init__(self, db=None, configurado=None):
        if db is None:
            db, configurado = abrir_banco()
        self.db = db
        self.configurado = bool(configurado)
        # Cliente Mercado Pago injetável (testes usam mock; produção lê
        # só MERCADO_PAGO_ACCESS_TOKEN do ambiente).
        self.mp_cliente = None
        self._categorias_cache = (0, [])
        import time as _time
        self._subiu_em = _time.monotonic()
        inicializar(db)

    def uptime_texto(self):
        import time as _time
        seg = int(_time.monotonic() - self._subiu_em)
        dias, resto = divmod(seg, 86400)
        horas, resto = divmod(resto, 3600)
        minutos, segundos = divmod(resto, 60)
        if dias:
            return f"{dias}d {horas}h"
        if horas:
            return f"{horas}h {minutos}min"
        if minutos:
            return f"{minutos}min {segundos}s"
        return f"{segundos}s"

    def cfg_cobranca(self):
        cfg = cobranca.configuracao(self.db)
        if self.mp_cliente is not None:
            cfg["mercado_pago_configurado"] = \
                self.mp_cliente.configurado
        return cfg

    def categorias(self):
        """Categorias mudam raramente: cache de 60s evita roundtrip."""
        import time as _time
        quando, valor = self._categorias_cache
        if _time.time() - quando > 60:
            valor = dom.categorias_ativas(self.db)
            self._categorias_cache = (_time.time(), valor)
        return valor

    # ---------------------------------------------------------- utilidades
    def pagina(self, ctx, titulo, corpo, status=200):
        nao_lidas = ctx["usuario"].get("avisos_nao_lidos", 0) if ctx["usuario"] else 0
        html = tpl.layout(titulo, corpo, ctx["usuario"], ctx["papel"], nao_lidas,
                          aviso=ctx.get("aviso"), erro=ctx.get("erro"))
        if ctx["usuario"]:
            html = html.replace("</head>",
                                f'<meta name="csrf" content="{_csrf(ctx["token"])}">'
                                "</head>", 1)
        return status, "text/html; charset=utf-8", html.encode(), []

    def redirecionar(self, destino, cookie=None):
        headers = [("Location", quote(destino, safe="/?&=+%#"))]
        if cookie is not None:
            headers.append(("Set-Cookie", cookie))
        return 303, "text/html; charset=utf-8", b"", headers

    def cookie_sessao(self, token):
        seguro = "; Secure" if os.environ.get("RENDER") else ""
        if token:
            return (f"sessao={token}; Path=/; HttpOnly; SameSite=Lax; "
                    f"Max-Age={dom.SESSAO_DIAS * 86400}{seguro}")
        return f"sessao=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{seguro}"

    def exigir(self, ctx, papel):
        if ctx["papel"] != papel:
            raise _Redirecionar("/login" if not ctx["papel"] else "/")
        if papel != "admin" and not ctx["usuario"]:
            raise _Redirecionar("/login")

    def conferir_csrf(self, ctx, form):
        if not hmac.compare_digest(form.get("csrf", ""), _csrf(ctx["token"])):
            raise dom.Erro("sessão expirada — recarregue a página e tente de novo")

    def _credenciais_admin_ok(self, usuario, senha):
        """Admin geral (ambiente) com comparação segura dos DOIS campos
        sempre — sem vazar se o usuário é o admin. Sem rate-limit no
        login comum hoje; o admin segue o mesmo comportamento."""
        admin_usuario = os.environ.get("ADMIN_USUARIO", "")
        admin_senha = os.environ.get("ADMIN_SENHA", "")
        if not admin_usuario or not admin_senha:
            return False
        usuario_ok = hmac.compare_digest((usuario or "").strip(),
                                         admin_usuario)
        senha_ok = hmac.compare_digest(senha or "", admin_senha)
        return usuario_ok and senha_ok

    def _entrar_admin(self, db):
        token = dom.criar_sessao(db, None, "admin")
        dom.auditar(db, "admin", "login_admin")
        return self.redirecionar("/admin", self.cookie_sessao(token))

    # -------------------------------------------------------------- rotas
    def tratar(self, metodo, caminho, query, form, cookies, arquivos=None,
               cabecalhos=None):
        token = cookies.get("sessao", "")
        # HEAD nunca carimba atividade (presença só conta requisição real;
        # o ping do UptimeRobot não finge usuário online).
        usuario, papel = dom.sessao_usuario(
            self.db, token, registrar_atividade=metodo != "HEAD")
        # HEAD (ex.: UptimeRobot) despacha como o GET correspondente, mas
        # somente_leitura barra os efeitos colaterais que alguns GET têm
        # (encerrar sessão, marcar avisos como lidos, gerar avisos de
        # liberação). O handler suprime o corpo na resposta.
        ctx = {"usuario": usuario, "papel": papel, "token": token,
               "arquivos": arquivos or {},
               "somente_leitura": metodo == "HEAD",
               "cabecalhos": cabecalhos or {},
               "aviso": query.get("aviso", [None])[0]}
        try:
            return self._despachar("GET" if metodo == "HEAD" else metodo,
                                   caminho, query, form, ctx)
        except _Redirecionar as r:
            return self.redirecionar(r.destino)
        except dom.Erro as e:
            ctx["erro"] = str(e)
            return self.pagina(ctx, "Ops", f"<h1>Ops</h1><p>{esc(str(e))}</p>"
                                           '<p><a href="javascript:history.back()">Voltar</a></p>',
                               status=400)

    def imagem_enviada(self, ctx, form):
        """Bytes da imagem enviada: campo oculto base64 (canvas já reduziu)
        ou arquivo multipart. None quando nada foi escolhido."""
        bruto = (form.get("imagem_base64") or "").strip()
        if bruto:
            if bruto.startswith("data:"):
                bruto = bruto.split(",", 1)[-1]
            try:
                return base64.b64decode(bruto, validate=True)
            except Exception:
                raise dom.Erro("imagem inválida — escolha o arquivo de novo")
        arquivo = ctx["arquivos"].get("imagem")
        if arquivo and arquivo[2]:
            return arquivo[2]
        return None

    def _despachar(self, metodo, caminho, query, form, ctx):
        db = self.db
        # saúde / estáticos
        if caminho == "/api/health":
            try:
                db.query("SELECT 1 AS ok")
                corpo = {"ok": True, "servico": "layon-work", "banco": db.nome,
                         "configurado": self.configurado}
                status = 200
            except Exception:
                # Erro genérico: detalhe de exceção pode conter URL/segredo
                # e o health é público. Nunca ecoar str(e) aqui.
                corpo = {"ok": False, "servico": "layon-work", "banco": db.nome,
                         "configurado": self.configurado,
                         "erro": "banco indisponível — confira as variáveis "
                                 "de ambiente"}
                status = 503
            return status, "application/json", json.dumps(corpo).encode(), []
        if caminho.startswith("/static/"):
            ativo = ESTATICOS.get(os.path.basename(caminho))
            if not ativo:
                return 404, "text/plain", b"nao encontrado", []
            if ctx["cabecalhos"].get("if-none-match") == ativo["etag"]:
                return 304, ativo["tipo"], b"", [("ETag", ativo["etag"])]
            # URL versionada (?v=hash) é imutável: cache de 1 ano.
            cache = ("public, max-age=31536000, immutable"
                     if query.get("v", [""])[0] == ASSET_VERSAO
                     else "public, max-age=3600")
            return 200, ativo["tipo"], ativo["corpo"], [
                ("ETag", ativo["etag"]), ("Cache-Control", cache)]

        # PWA: manifest, service worker, ícones e tela offline
        if caminho == "/manifest.webmanifest":
            return 200, "application/manifest+json; charset=utf-8", \
                pwa.manifest_json(), [("Cache-Control", "public, max-age=86400")]
        if caminho == "/sw.js":
            return 200, "application/javascript; charset=utf-8", \
                pwa.service_worker(ASSET_VERSAO), \
                [("Cache-Control", "no-cache"),
                 ("Service-Worker-Allowed", "/")]
        if caminho == "/offline":
            return 200, "text/html; charset=utf-8", \
                pwa.OFFLINE_HTML.encode(), [("Cache-Control", "public, max-age=86400")]
        m = re.match(r"^/icones/([a-z0-9-]+\.png)$", caminho)
        if m:
            dados = pwa.icone(m.group(1))
            if dados:
                etag = '"' + hashlib.sha256(dados).hexdigest()[:24] + '"'
                if ctx["cabecalhos"].get("if-none-match") == etag:
                    return 304, "image/png", b"", [("ETag", etag)]
                return 200, "image/png", dados, [
                    ("ETag", etag),
                    ("Cache-Control", "public, max-age=31536000, immutable")]
            return 404, "text/plain", b"nao encontrado", []

        # API leve de avisos (sino por polling + service worker do push)
        if caminho == "/api/avisos/contador":
            if not ctx["usuario"]:
                return 401, "application/json", b'{"nao_lidas":0}', []
            return 200, "application/json", json.dumps(
                {"nao_lidas": dom.nao_lidas(db, ctx["usuario"]["id"])}
            ).encode(), [("Cache-Control", "no-store")]
        if caminho == "/api/avisos/ultimo":
            if not ctx["usuario"]:
                return 401, "application/json", b"{}", []
            avisos = dom.notificacoes_do_usuario(db, ctx["usuario"]["id"], 1)
            if not avisos:
                return 200, "application/json", b"{}", \
                    [("Cache-Control", "no-store")]
            a = avisos[0]
            return 200, "application/json", json.dumps(
                {"titulo": a["titulo"], "mensagem": a["mensagem"],
                 "url": "/notificacoes"}).encode(), \
                [("Cache-Control", "no-store")]

        # Web Push: chave pública e assinatura do aparelho (salva no banco)
        if caminho == "/api/push/chave-publica":
            return 200, "application/json", json.dumps(
                {"chave_publica": push_mod.chave_publica(db=db),
                 "configurado": push_mod.configurado(db=db)}).encode(), \
                [("Cache-Control", "no-store")]
        if caminho in ("/api/push/assinar", "/api/push/desassinar") \
                and metodo == "POST":
            if not ctx["usuario"]:
                return 401, "application/json", b'{"ok":false}', []
            self.conferir_csrf(ctx, form)
            if caminho.endswith("desassinar"):
                dom.remover_assinatura_push(db, ctx["usuario"]["id"],
                                            form.get("endpoint", ""))
            else:
                dom.salvar_assinatura_push(
                    db, ctx["usuario"]["id"], form.get("endpoint", ""),
                    form.get("p256dh", ""), form.get("auth", ""))
            return 200, "application/json", b'{"ok":true}', \
                [("Cache-Control", "no-store")]

        m = re.match(r"^/midia/(logo|foto)/(\d+)$", caminho)
        if m and metodo == "GET":
            tipo_midia, dono_id = m.group(1), int(m.group(2))
            # Uma consulta só (dono + metadados), sem baixar o BLOB:
            # revalidação 304 não traz a foto inteira do Turso.
            meta = dom.buscar_imagem_meta(db, dono_id)
            esperado = "empresa" if tipo_midia == "logo" else "freelancer"
            if not meta or meta["dono_tipo"] != esperado \
                    or not meta["imagem_mime"] or not meta["imagem_bytes"]:
                return 404, "text/plain", b"nao encontrado", \
                    [("Cache-Control", "no-store")]
            if tipo_midia == "foto":
                quem = "admin" if ctx["papel"] == "admin" else ctx["usuario"]
                if not dom.pode_ver_foto(db, quem, dono_id):
                    # 404 (não 403): não confirma nem que a foto existe.
                    return 404, "text/plain", b"nao encontrado", \
                        [("Cache-Control", "no-store")]
            mime = meta["imagem_mime"]
            etag = '"' + hashlib.sha256(
                f"{dono_id}:{meta['imagem_em']}:{meta['imagem_bytes']}"
                .encode()).hexdigest()[:24] + '"'
            cache = ("public" if tipo_midia == "logo" else "private") \
                + ", max-age=86400"
            if ctx["cabecalhos"].get("if-none-match") == etag:
                return 304, mime, b"", [("ETag", etag),
                                        ("Cache-Control", cache)]
            imagem = dom.buscar_imagem(db, dono_id)
            if not imagem:
                # Dado antigo/corrompido: 404 sem cache (nunca 200 vazio,
                # que o navegador guardaria como imagem quebrada).
                return 404, "text/plain", b"nao encontrado", \
                    [("Cache-Control", "no-store")]
            mime, dados, atualizado = imagem
            return 200, mime, dados, [("ETag", etag),
                                      ("Cache-Control", cache),
                                      ("X-Content-Type-Options", "nosniff")]

        # Webhook do Mercado Pago (versão com checkout): sem sessão e
        # sem CSRF — a segurança é conferir o pagamento na API antes
        # de baixar qualquer fatura. Sempre 200 para notificação
        # estranha não virar repetição infinita.
        if caminho == "/webhooks/mercado-pago" and metodo == "POST":
            try:
                corpo = json.loads(form.get("_json") or "{}")
            except ValueError:
                corpo = {}
            cobranca.processar_webhook(db, corpo, query,
                                       cliente=self.mp_cliente)
            return 200, "application/json", b'{"ok":true}', [
                ("Cache-Control", "no-store")]


        # Página da portaria (link exclusivo, sem login): só os
        # confirmados da empresa dona do link. Token inválido ou
        # revogado = 404, sem confirmar que o link existiu.
        m = re.match(r"^/portaria/([A-Za-z0-9_-]+)(?:/foto/(\d+))?$", caminho)
        if m and metodo == "GET":
            token_portaria = m.group(1)
            if m.group(2):
                freelancer_id = int(m.group(2))
                if not portaria_mod.foto_autorizada(
                        db, token_portaria, freelancer_id):
                    return 404, "text/plain", b"nao encontrado", []
                imagem = dom.buscar_imagem(db, freelancer_id)
                if not imagem:
                    return 404, "text/plain", b"nao encontrado", \
                        [("Cache-Control", "no-store")]
                mime, dados_img, _atualizado = imagem
                return 200, mime, dados_img, [
                    ("Cache-Control", "private, max-age=300"),
                    ("X-Content-Type-Options", "nosniff")]
            dados = portaria_mod.lista_portaria(db, token_portaria)
            if not dados:
                return self.pagina(
                    ctx, "Não encontrado",
                    "<h1>Página não encontrada</h1>"
                    "<p>Confira o link da portaria com a empresa.</p>",
                    status=404)
            return 200, "text/html; charset=utf-8", \
                tpl.pagina_portaria(dados, token_portaria).encode(), \
                [("Cache-Control", "no-store"),
                 ("X-Robots-Tag", "noindex, nofollow")]

        # público
        if caminho == "/" and metodo == "GET":
            if ctx["papel"] == "empresa":
                return self.redirecionar("/empresa")
            if ctx["papel"] == "freelancer":
                return self.redirecionar("/freelancer")
            if ctx["papel"] == "admin":
                return self.redirecionar("/admin")
            return self.pagina(ctx, "Diárias com prioridade", tpl.landing())
        if caminho == "/cadastro":
            if metodo == "GET":
                tipo = query.get("tipo", ["freelancer"])[0]
                if tipo not in ("empresa", "freelancer"):
                    tipo = "freelancer"
                return self.pagina(ctx, "Criar conta", tpl.form_cadastro(tipo))
            imagem = self.imagem_enviada(ctx, form)
            if imagem is not None:
                dom.validar_imagem(imagem)  # erro claro antes de criar a conta
            usuario = dom.cadastrar(
                db, form.get("tipo", ""), form.get("nome", ""),
                form.get("telefone", ""), form.get("cpf", ""),
                form.get("cidade", ""), form.get("senha", ""),
                form.get("consentimento"),
                chave_pix=form.get("chave_pix", ""),
                chave_pix_tipo=form.get("chave_pix_tipo", ""),
                declaracao_pix=form.get("declaracao_pix"))
            if imagem is not None:
                dom.salvar_imagem(db, usuario, imagem)
            token = dom.criar_sessao(db, usuario["id"], usuario["tipo"])
            destino = "/empresa" if usuario["tipo"] == "empresa" else "/freelancer"
            return self.redirecionar(destino, self.cookie_sessao(token))
        if caminho == "/login":
            if metodo == "GET":
                return self.pagina(ctx, "Entrar", tpl.form_login())
            # Admin geral entra pela MESMA tela: credenciais de ambiente
            # no campo de telefone/usuário caem direto no dashboard,
            # com a mesma sessão admin separada de /admin/login.
            if self._credenciais_admin_ok(form.get("telefone", ""),
                                          form.get("senha", "")):
                return self._entrar_admin(db)
            usuario = dom.autenticar(db, form.get("telefone", ""), form.get("senha", ""))
            token = dom.criar_sessao(db, usuario["id"], usuario["tipo"])
            destino = "/empresa" if usuario["tipo"] == "empresa" else "/freelancer"
            return self.redirecionar(destino, self.cookie_sessao(token))
        if caminho == "/sair":
            if ctx["somente_leitura"]:  # HEAD nunca encerra a sessão
                return self.redirecionar("/")
            dom.encerrar_sessao(db, ctx["token"])
            return self.redirecionar("/", self.cookie_sessao(None))

        # admin
        if caminho == "/admin/login":
            if metodo == "GET":
                corpo = f"""<h1>Admin geral</h1>
                <form method="post" action="/admin/login" class="cartao form">
                {tpl.campo("Usuário", "usuario", "", obrigatorio=True)}
                {tpl.campo("Senha", "senha", "", tipo="password", obrigatorio=True)}
                <button class="btn btn-grande" type="submit">Entrar</button></form>"""
                return self.pagina(ctx, "Admin geral", corpo)
            if not (os.environ.get("ADMIN_USUARIO", "")
                    and os.environ.get("ADMIN_SENHA", "")):
                raise dom.Erro("admin não configurado (ADMIN_USUARIO/ADMIN_SENHA no Render)")
            if not self._credenciais_admin_ok(form.get("usuario", ""),
                                              form.get("senha", "")):
                raise dom.Erro("usuário ou senha incorretos")
            return self._entrar_admin(db)
        if caminho == "/admin/api/dashboard":
            # Polling da dashboard: JSON só para admin logado (401, sem
            # redirect, para o JS saber que a sessão caiu).
            if ctx["papel"] != "admin":
                return 401, "application/json", b'{"erro":"nao autorizado"}', \
                    [("Cache-Control", "no-store")]
            periodo = 14 if query.get("periodo", ["30"])[0] == "14" else 30
            dados = dom.dashboard_admin(db, periodo)
            dados["saude"].update({
                "banco": db.nome, "configurado": self.configurado,
                "uptime": self.uptime_texto()})
            return 200, "application/json", json.dumps(
                dados, ensure_ascii=False).encode(), \
                [("Cache-Control", "no-store")]
        if caminho.startswith("/admin"):
            self.exigir(ctx, "admin")
            return self._admin(metodo, caminho, query, form, ctx)

        # empresa
        if caminho.startswith("/empresa"):
            self.exigir(ctx, "empresa")
            return self._empresa(metodo, caminho, query, form, ctx)

        # freelancer
        if caminho in ("/freelancer", "/diarias", "/minhas-diarias", "/perfil",
                       "/historico", "/perfil/chave-pix",
                       "/perfil/foto", "/perfil/foto/remover") \
                or re.match(r"^/diarias/\d+/(eu-vou|desistir|avaliar|recebimento)$", caminho):
            self.exigir(ctx, "freelancer")
            return self._freelancer(metodo, caminho, query, form, ctx)

        if caminho == "/notificacoes":
            if not ctx["usuario"]:
                return self.redirecionar("/login")
            avisos = dom.notificacoes_do_usuario(db, ctx["usuario"]["id"])
            if not ctx["somente_leitura"]:  # HEAD não marca como lido
                dom.marcar_notificacoes_lidas(db, ctx["usuario"]["id"])
            hoje = date.today().isoformat()
            itens, grupo_atual = "", None
            for a in avisos:
                dia = a["criado_em"][:10]
                grupo = "Hoje" if dia == hoje else tpl.data_br(dia)
                if grupo != grupo_atual:
                    itens += f'<p class="grupo-avisos">{esc(grupo)}</p>'
                    grupo_atual = grupo
                itens += (f'<article class="cartao"><h3>{esc(a["titulo"])}</h3>'
                          f'<p>{esc(a["mensagem"])}</p>'
                          f'<p class="meta">{tpl.dt_br(a["criado_em"])}</p></article>')
            itens = itens or '<p class="vazio">Nenhum aviso ainda.</p>'
            return self.pagina(ctx, "Avisos", f"<h1>Avisos</h1>{itens}")

        return self.pagina(ctx, "Não encontrado", "<h1>Página não encontrada</h1>", status=404)

    # ------------------------------------------------------------- empresa
    def _empresa(self, metodo, caminho, query, form, ctx):
        db, empresa = self.db, ctx["usuario"]
        token_csrf = _csrf(ctx["token"])
        if caminho == "/empresa" and metodo == "GET":
            diarias = dom.diarias_da_empresa(db, empresa["id"])
            hoje = date.today().isoformat()
            de_hoje = [d for d in diarias if d["data"] == hoje and d["status"] == "ativa"]
            proximas = [d for d in diarias if d["data"] > hoje and d["status"] == "ativa"]
            aguardando = sum(d["contagens"]["interessados"] for d in diarias)
            confirmados = sum(d["contagens"]["confirmados"] for d in diarias)
            pendentes = dom.presencas_pendentes_empresa(
                db, empresa["id"], gerar_aviso=not ctx["somente_leitura"])
            pag = dom.avisos_pagamento_empresa(
                db, empresa["id"], gerar_aviso=not ctx["somente_leitura"])
            if pag["criou_aviso"]:
                push_mod.enviar_async(db, empresa["id"])
            atrasados = [p for p in pag["pendentes"]
                         if p["pagamento"]["estado"] == "atrasado"]
            vencendo = [p for p in pag["pendentes"]
                        if p["pagamento"]["estado"] == "vence_hoje"]
            aviso_pagamento = ""
            if atrasados or vencendo:
                partes = []
                if atrasados:
                    partes.append(
                        f"<strong>{len(atrasados)} pagamento(s) "
                        "atrasado(s)</strong> somando "
                        + tpl.dinheiro(sum(p["valor_centavos"]
                                           for p in atrasados)))
                if vencendo:
                    partes.append(
                        f"<strong>{len(vencendo)} vencendo hoje</strong> "
                        "somando " + tpl.dinheiro(
                            sum(p["valor_centavos"] for p in vencendo)))
                aviso_pagamento = f"""<div class="flash {
                    'erro' if atrasados else 'atencao'}" role="alert">
                  💸 {' · '.join(partes)}.
                  <a href="/empresa/financeiro">Ver financeiro e pagar</a>
                  </div>"""
            aviso_presenca = ""
            if pendentes:
                itens = "".join(
                    f'<li><a href="/empresa/diarias/{p["id"]}/presenca">'
                    f'{esc(p["funcao"])}</a> — {p["marcados"]} de '
                    f'{p["confirmados"]} marcado(s)</li>'
                    for p in pendentes)
                aviso_presenca = f"""<div class="flash atencao" role="alert">
                  🧾 <strong>Lista(s) de presença pendente(s):</strong>
                  marque presente/ausente de todos e feche para gerar o
                  pagamento.<ul>{itens}</ul></div>"""
            aviso_fatura = ""
            cfg_cob = self.cfg_cobranca()
            if cfg_cob["ativa"]:
                saldo_cota = cobranca.saldo_cota(db, empresa["id"], cfg_cob)
                if saldo_cota["restantes"] > 0:
                    aviso_fatura += f"""<div class="flash atencao">
                      🎁 <strong>Teste gratuito:
                      {saldo_cota['usadas']}/{saldo_cota['cota']}
                      confirmações usadas</strong> — restam
                      {saldo_cota['restantes']} gratuita(s); depois,
                      {tpl.dinheiro(cfg_cob['preco_centavos'])} por
                      confirmação trabalhada.
                      <a href="/empresa/faturas">Ver faturas</a></div>"""
            if not ctx["somente_leitura"]:
                vencidas = cobranca.empresa_pausada(
                    db, empresa["id"], cfg=cfg_cob)
                if vencidas:
                    saldo = sum(f["total_centavos"]
                                - f["valor_pago_centavos"]
                                for f in vencidas)
                    aviso_fatura += f"""<div class="flash erro" role="alert">
                      ⛔ <strong>Publicação pausada por fatura vencida</strong>
                      — saldo de {tpl.dinheiro(saldo)}.
                      <a href="/empresa/faturas">Ver faturas e pagar no Pix</a>
                      </div>"""
            corpo = f"""
            <h1 class="com-avatar">{tpl.avatar(empresa['nome'], empresa['id'],
                "logo", empresa.get("tem_imagem"), empresa.get("imagem_em"),
                classe="avatar avatar-grande")} Olá, {esc(empresa['nome'])}</h1>
            {aviso_fatura}
            {aviso_pagamento}
            {aviso_presenca}
            {'' if empresa.get("tem_imagem") else
             '<p class="meta">Sua empresa ainda não tem logo — '
             '<a href="/empresa/configuracoes">adicionar agora</a> '
             'para os freelancers reconhecerem você nos cards.</p>'}
            <div class="numeros">
              <div><strong>{len(de_hoje)}</strong><span>diárias hoje</span></div>
              <div><strong>{len(proximas)}</strong><span>próximas</span></div>
              <div><strong>{aguardando}</strong><span>aguardando confirmação</span></div>
              <div><strong>{confirmados}</strong><span>confirmados</span></div>
            </div>
            <p><a class="btn btn-grande" href="/empresa/diarias/nova">+ Publicar diária</a></p>
            <p><a class="btn" href="/empresa/quem-vai">👥 Quem vai hoje/amanhã</a>
            <a class="btn btn-claro" href="/empresa/financeiro">🧾 Financeiro — presenças e pagamentos</a>
            <a class="btn btn-claro" href="/empresa/historico">🗂️ Histórico — quem trabalhou</a>
            <a class="btn btn-claro" href="/empresa/prioritarios">⭐ Prioritários</a>
            <a class="btn btn-claro" href="/empresa/configuracoes#portaria">🚪 Portaria</a></p>
            <h2>Hoje</h2>{''.join(tpl.card_diaria_empresa(d) for d in de_hoje) or '<p class="vazio">Nenhuma diária hoje.</p>'}
            <h2>Próximas</h2>{''.join(tpl.card_diaria_empresa(d) for d in proximas[:5]) or '<p class="vazio">Nenhuma diária próxima.</p>'}"""
            return self.pagina(ctx, "Início", corpo)
        if caminho == "/empresa/quem-vai" and metodo == "GET":
            dias = dom.quem_vai_empresa(db, empresa["id"])
            corpo = "<h1>👥 Quem vai</h1>"
            if not dias:
                corpo += ('<p class="vazio">Nenhuma diária ativa hoje ou '
                          'amanhã.</p>')
            for dia in dias:
                corpo += (f"<h2>{esc(dia['rotulo'])} — "
                          f"{tpl.data_br(dia['data'])}</h2>")
                for d in dia["diarias"]:
                    faltam = max(d["vagas"] - len(d["confirmados"]), 0)

                    def pessoa(p, rotulo, mostrar_pix=False):
                        wa = tpl.whatsapp_url(p["freelancer_telefone"])
                        contato = esc(p["freelancer_telefone"])
                        if wa:
                            contato += (f' · <a href="{wa}" target="_blank" '
                                        f'rel="noopener">💬 WhatsApp</a>')
                        bloqueio = ""
                        if p.get("freelancer_bloqueio_ate"):
                            bloqueio = (' <span class="badge alerta">⛔ '
                                        'bloqueado por faltas</span>')
                        return f"""<article class="cartao pessoa">
                          <h3 class="com-avatar">{tpl.avatar(
                              p['freelancer_nome'], p['freelancer_id'],
                              "foto", p.get("freelancer_tem_foto"),
                              p.get("freelancer_foto_em"))}
                          {esc(p['freelancer_nome'])}{bloqueio}</h3>
                          <p class="meta">{tpl.reputacao(
                              p.get('freelancer_reputacao_media'),
                              p.get('freelancer_reputacao_qtd'))} ·
                          {contato} · {rotulo} {tpl.dt_br(
                              p['atualizado_em'] if rotulo == 'confirmado em'
                              else p['criado_em'])}</p>
                          {tpl.chave_pix_html(
                              p.get("freelancer_chave_pix"),
                              p.get("freelancer_chave_pix_tipo"))
                           if mostrar_pix else ""}</article>"""

                    corpo += f"""
                    <h3>{esc(d['funcao'])} · {tpl.hora(d['inicio'])}–{tpl.hora(d['termino'])}
                    · {esc(d['cidade'])}</h3>
                    <p class="meta">Vagas {d['vagas']} · confirmados
                    {len(d['confirmados'])} · pedidos {len(d['pedidos'])} ·
                    faltam {faltam} vaga(s) ·
                    <a href="/empresa/diarias/{d['id']}#quem-vai">abrir diária</a></p>
                    <h4>✅ Confirmados — vão trabalhar ({len(d['confirmados'])})</h4>
                    {''.join(pessoa(p, 'confirmado em', mostrar_pix=True)
                             for p in d['confirmados'])
                     or '<p class="vazio">Ninguém confirmado ainda.</p>'}
                    <h4>🙋 Pediram pra ir — aguardando você ({len(d['pedidos'])})</h4>
                    {''.join(pessoa(p, 'pediu em') for p in d['pedidos'])
                     or '<p class="vazio">Nenhum pedido aguardando.</p>'}"""
            return self.pagina(ctx, "Quem vai", corpo)
        if caminho == "/empresa/diarias" and metodo == "GET":
            diarias = dom.diarias_da_empresa(db, empresa["id"])
            corpo = ('<h1>Minhas diárias</h1>'
                     '<p><a class="btn" href="/empresa/diarias/nova">+ Publicar diária</a></p>'
                     + (''.join(tpl.card_diaria_empresa(d) for d in diarias)
                        or '<p class="vazio">Nenhuma diária ainda.</p>'))
            return self.pagina(ctx, "Minhas diárias", corpo)
        if caminho == "/empresa/diarias/nova":
            if metodo == "GET":
                return self.pagina(ctx, "Publicar diária",
                                   tpl.form_diaria("/empresa/diarias/nova",
                                                   self.categorias(), token_csrf))
            self.conferir_csrf(ctx, form)
            diaria = dom.publicar_diaria(db, empresa["id"], form)
            return self.redirecionar(f"/empresa/diarias/{diaria['id']}?aviso=Diária+publicada")
        m = re.match(r"^/empresa/diarias/(\d+)(?:/(editar|duplicar|cancelar|pausar|retomar))?$", caminho)
        if m:
            diaria_id, acao = int(m.group(1)), m.group(2)
            if metodo == "GET" and not acao:
                diaria = dom.diaria_da_empresa(db, empresa["id"], diaria_id)
                c = dom.contagens(db, diaria_id)
                diaria["contagens"] = c
                diaria["fase"] = dom.fase(diaria, c["confirmados"])
                interessados = dom.interessados_da_diaria(db, empresa["id"], diaria_id)
                # "Quem vai": confirmados x pedidos separados, sem misturar
                # com a lista de presença de fechamento (foi/não foi, depois).
                grupos = {"confirmado": [], "interessado": [], "outros": []}
                rotulos = {"confirmado": "✅ Confirmado — vai trabalhar",
                           "interessado": "🙋 Pediu pra ir",
                           "nao_confirmado": "Recusado por você",
                           "desistiu": "Desistiu",
                           "cancelado": "Cancelado"}
                for i in interessados:
                    botoes = ""
                    if i["status"] == "interessado":
                        botoes = f"""
                        <form method="post" class="inline" action="/empresa/diarias/{diaria_id}/confirmar">
                        {tpl.csrf(token_csrf)}<input type="hidden" name="interesse_id" value="{i['id']}">
                        <button class="btn btn-mini" type="submit">✅ Confirmar</button></form>
                        <form method="post" class="inline" action="/empresa/diarias/{diaria_id}/nao-confirmar">
                        {tpl.csrf(token_csrf)}<input type="hidden" name="interesse_id" value="{i['id']}">
                        <button class="btn btn-mini btn-claro" type="submit">Recusar</button></form>"""
                    if i["status"] == "confirmado" and dom.agora() < dom.parse_dt(diaria["inicio"]):
                        botoes += f"""
                        <form method="post" class="inline" action="/empresa/diarias/{diaria_id}/cancelar-confirmacao"
                          onsubmit="return confirm('Cancelar a confirmação de {esc(i['freelancer_nome'])}? A vaga reabre e a portaria é avisada para não liberar a entrada.')">
                        {tpl.csrf(token_csrf)}<input type="hidden" name="interesse_id" value="{i['id']}">
                        <button class="btn btn-mini btn-perigo" type="submit">Cancelar confirmação</button></form>"""
                    selo = ' <span class="badge destaque">prioritário</span>' if i["prioritario"] else ""
                    if i.get("freelancer_bloqueio_ate"):
                        selo += (f' <span class="badge alerta">⛔ bloqueado '
                                 f'por faltas até '
                                 f'{tpl.data_br(i["freelancer_bloqueio_ate"])}</span>')
                    presencas_n = i.get("freelancer_presencas") or 0
                    faltas_n = i.get("freelancer_faltas") or 0
                    historico_presenca = (
                        f" · {presencas_n} presença(s), {faltas_n} falta(s)"
                        if (presencas_n or faltas_n) else "")
                    if i.get("presenca_status"):
                        selo += " " + tpl.badge_presenca(i["presenca_status"])
                    avaliar = ""
                    if i["status"] == "confirmado":
                        if dom.avaliacao_liberada(diaria):
                            minha = next((a for a in dom.avaliacoes_da_diaria(db, diaria_id)
                                          if a["avaliador_id"] == empresa["id"]
                                          and a["avaliado_id"] == i["freelancer_id"]), None)
                            avaliar = tpl.form_avaliacao(
                                f"/empresa/diarias/{diaria_id}/avaliar/{i['freelancer_id']}",
                                token_csrf,
                                f"Avaliar {i['freelancer_nome'].split()[0]}",
                                minha["estrelas"] if minha else None,
                                minha["comentario"] if minha else "")
                        else:
                            avaliar = ('<p class="meta">A avaliação libera depois do '
                                       'término da diária.</p>')
                    wa = tpl.whatsapp_url(i["freelancer_telefone"])
                    contato = esc(i["freelancer_telefone"])
                    if wa:
                        contato += (f' · <a href="{wa}" target="_blank" '
                                    f'rel="noopener">💬 WhatsApp</a>')
                    if i["status"] == "confirmado":
                        quando = (f"EU VOU em {tpl.dt_br(i['criado_em'])} · "
                                  f"confirmado em {tpl.dt_br(i['atualizado_em'])}")
                    elif i["status"] == "interessado":
                        quando = f"pediu pra ir em {tpl.dt_br(i['criado_em'])}"
                    else:
                        quando = (f"EU VOU em {tpl.dt_br(i['criado_em'])} · "
                                  f"{rotulos.get(i['status'], i['status']).lower()} "
                                  f"em {tpl.dt_br(i['atualizado_em'])}")
                    cartao = f"""<article class="cartao pessoa">
                      <h3 class="com-avatar">{tpl.avatar(i['freelancer_nome'],
                          i['freelancer_id'], "foto",
                          i.get("freelancer_tem_foto"),
                          i.get("freelancer_foto_em"))}
                      {esc(i['freelancer_nome'])}{selo}</h3>
                      <p class="meta">{tpl.reputacao(i.get('freelancer_reputacao_media'), i.get('freelancer_reputacao_qtd'))}{historico_presenca} ·
                      {contato} · {esc(i['freelancer_cidade'])} · {quando}</p>
                      <p><span class="badge {'ok' if i['status'] == 'confirmado' else 'destaque' if i['status'] == 'interessado' else 'neutro'}">{rotulos.get(i['status'], i['status'])}</span></p>
                      {tpl.chave_pix_html(i.get("freelancer_chave_pix"),
                                          i.get("freelancer_chave_pix_tipo"))
                       if i['status'] == 'confirmado' else ""}
                      {botoes}{avaliar}</article>"""
                    chave = i["status"] if i["status"] in grupos else "outros"
                    grupos[chave].append(cartao)
                faltam = max(diaria["vagas"] - c["confirmados"], 0)
                quem_vai = f"""
                <h2 id="quem-vai">👥 Quem vai</h2>
                <div class="numeros">
                  <div><strong>{diaria['vagas']}</strong><span>vagas</span></div>
                  <div><strong>{c['confirmados']}</strong><span>confirmados</span></div>
                  <div><strong>{c['interessados']}</strong><span>pedidos aguardando</span></div>
                  <div><strong>{faltam}</strong><span>vagas faltando</span></div>
                </div>
                <h3>✅ Confirmados — vão trabalhar ({len(grupos['confirmado'])})</h3>
                {''.join(grupos['confirmado']) or '<p class="vazio">Ninguém confirmado ainda.</p>'}
                <h3>🙋 Pediram pra ir — aguardando você confirmar ({len(grupos['interessado'])})</h3>
                {''.join(grupos['interessado']) or '<p class="vazio">Nenhum pedido aguardando.</p>'}"""
                if grupos["outros"]:
                    quem_vai += f"""
                <h3>↩️ Desistências e recusados ({len(grupos['outros'])})</h3>
                {''.join(grupos['outros'])}"""
                pausar = (f'<form method="post" class="inline" action="/empresa/diarias/{diaria_id}/'
                          f'{"retomar" if diaria["status"] == "pausada" else "pausar"}">'
                          f'{tpl.csrf(token_csrf)}<button class="btn btn-claro" type="submit">'
                          f'{"Retomar" if diaria["status"] == "pausada" else "Pausar"}</button></form>')
                estado_presenca = dom.lista_presenca(
                    db, empresa["id"], diaria_id)
                if estado_presenca["fechada"]:
                    botao_presenca = (
                        f'<a class="btn btn-ambar" href="/empresa/diarias/'
                        f'{diaria_id}/presenca">🧾 Lista fechada — '
                        f'{tpl.dinheiro(estado_presenca["total_centavos"])}'
                        f'</a>')
                elif estado_presenca["abriu"] and c["confirmados"]:
                    botao_presenca = (
                        f'<a class="btn btn-ambar" href="/empresa/diarias/'
                        f'{diaria_id}/presenca">🧾 Lista de presença (fechamento) '
                        f'({estado_presenca["marcados"]}/'
                        f'{estado_presenca["total_confirmados"]} marcados)</a>')
                elif c["confirmados"]:
                    botao_presenca = (
                        f'<a class="btn btn-claro" href="/empresa/diarias/'
                        f'{diaria_id}/presenca">🧾 Lista de presença (fechamento — foi/não foi, abre no início)</a>')
                else:
                    botao_presenca = ""
                corpo = f"""
                <h1>{esc(diaria['funcao'])}</h1>
                {tpl.card_diaria_empresa(diaria)}
                <p>{botao_presenca}</p>
                <div class="acoes">
                  <a class="btn btn-claro" href="/empresa/diarias/{diaria_id}/editar">Editar</a>
                  <form method="post" class="inline" action="/empresa/diarias/{diaria_id}/duplicar">
                  {tpl.csrf(token_csrf)}<button class="btn btn-claro" type="submit">Duplicar</button></form>
                  {pausar}
                  <form method="post" class="inline" action="/empresa/diarias/{diaria_id}/cancelar"
                        onsubmit="return confirm('Cancelar esta diária? Interessados serão avisados.')">
                  {tpl.csrf(token_csrf)}<button class="btn btn-perigo" type="submit">Cancelar diária</button></form>
                </div>
                {quem_vai}"""
                return self.pagina(ctx, diaria["funcao"], corpo)
            if metodo == "GET" and acao == "editar":
                diaria = dom.diaria_da_empresa(db, empresa["id"], diaria_id)
                return self.pagina(ctx, "Editar diária",
                                   tpl.form_diaria(f"/empresa/diarias/{diaria_id}/editar",
                                                   self.categorias(), token_csrf,
                                                   diaria, titulo="Editar diária"))
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                if acao == "editar":
                    dom.editar_diaria(db, empresa["id"], diaria_id, form)
                    return self.redirecionar(f"/empresa/diarias/{diaria_id}?aviso=Diária+atualizada")
                if acao == "duplicar":
                    nova = dom.duplicar_diaria(db, empresa["id"], diaria_id,
                                               form.get("nova_data") or None)
                    return self.redirecionar(f"/empresa/diarias/{nova['id']}/editar"
                                             "?aviso=Cópia+criada+—+ajuste+a+data+e+os+horários")
                if acao == "cancelar":
                    dom.cancelar_diaria(db, empresa["id"], diaria_id)
                    return self.redirecionar("/empresa/diarias?aviso=Diária+cancelada")
                if acao in ("pausar", "retomar"):
                    dom.pausar_diaria(db, empresa["id"], diaria_id, acao == "pausar")
                    return self.redirecionar(f"/empresa/diarias/{diaria_id}")
        m = re.match(r"^/empresa/diarias/(\d+)/avaliar/(\d+)$", caminho)
        if m and metodo == "POST":
            self.conferir_csrf(ctx, form)
            diaria_id, freelancer_id = int(m.group(1)), int(m.group(2))
            dom.avaliar_freelancer(db, empresa, diaria_id, freelancer_id,
                                   form.get("estrelas"), form.get("comentario", ""))
            push_mod.enviar_async(db, freelancer_id)
            return self.redirecionar(
                f"/empresa/diarias/{diaria_id}?aviso=Avaliação+salva")
        m = re.match(r"^/empresa/diarias/(\d+)/(confirmar|nao-confirmar|cancelar-confirmacao)$", caminho)
        if m and metodo == "POST":
            self.conferir_csrf(ctx, form)
            diaria_id = int(m.group(1))
            interesse_id = int(form.get("interesse_id") or 0)
            if m.group(2) == "confirmar":
                dom.confirmar(db, empresa["id"], diaria_id, interesse_id)
                aviso = "Freelancer+confirmado"
            elif m.group(2) == "cancelar-confirmacao":
                dom.cancelar_confirmacao(db, empresa["id"], diaria_id,
                                         interesse_id)
                aviso = "Confirmação+cancelada+—+vaga+reaberta+e+portaria+avisada"
            else:
                dom.nao_confirmar(db, empresa["id"], diaria_id, interesse_id)
                aviso = "Interesse+não+confirmado"
            interesse = db.query("SELECT freelancer_id FROM interesses WHERE id = ?",
                                 (interesse_id,))
            if interesse:
                push_mod.enviar_async(db, interesse[0]["freelancer_id"])
            return self.redirecionar(f"/empresa/diarias/{diaria_id}?aviso={aviso}")
        if caminho == "/empresa/historico" and metodo == "GET":
            historico = dom.historico_empresa(
                db, empresa["id"],
                periodo_dias=_periodo_query(query),
                busca=query.get("busca", [""])[0][:80])
            return self.pagina(ctx, "Histórico",
                               tpl.pagina_historico_empresa(historico))
        m = re.match(r"^/empresa/historico/freelancer/(\d+)$", caminho)
        if m and metodo == "GET":
            dados = dom.historico_freelancer_na_empresa(
                db, empresa["id"], int(m.group(1)))
            return self.pagina(
                ctx, "Histórico do freelancer",
                tpl.pagina_historico_freelancer_na_empresa(dados))
        # Faturas da plataforma (versão com checkout Mercado Pago):
        # extrato semanal + Pix dentro do sistema. Freelancer nunca
        # vê esta cobrança.
        if caminho == "/empresa/faturas" and metodo == "GET":
            faturas = cobranca.faturas_da_empresa(db, empresa["id"])
            # Config lida uma vez só nesta requisição (antes: 3 leituras
            # da mesma config — pausada, página e saldo da cota).
            cfg_cob = self.cfg_cobranca()
            pausada = bool(cobranca.empresa_pausada(
                db, empresa["id"], cfg=cfg_cob)) \
                if not ctx["somente_leitura"] else False
            return self.pagina(
                ctx, "Minhas faturas",
                tpl.pagina_faturas_empresa(
                    faturas, cfg_cob, pausada,
                    cobranca.saldo_cota(db, empresa["id"], cfg_cob)))
        m = re.match(r"^/empresa/faturas/(\d+)(?:/(pix|verificar))?$",
                     caminho)
        if m:
            fatura_id, acao = int(m.group(1)), m.group(2)
            if metodo == "GET" and not acao:
                fatura = cobranca.detalhe_fatura(db, empresa["id"],
                                                 fatura_id)
                cfg_cob = self.cfg_cobranca()
                return self.pagina(
                    ctx, "Fatura",
                    tpl.pagina_fatura_detalhe(
                        fatura, cfg_cob, token_csrf,
                        empresa.get("email_cobranca") or "",
                        cobranca.saldo_cota(db, empresa["id"], cfg_cob)))
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                if acao == "pix":
                    host = ctx["cabecalhos"].get("host", "")
                    proto = ctx["cabecalhos"].get(
                        "x-forwarded-proto",
                        "https" if os.environ.get("RENDER") else "http")
                    base_url = f"{proto}://{host}" if host else None
                    cobranca.gerar_pix_fatura(
                        db, empresa["id"], fatura_id,
                        email=form.get("email_cobranca", ""),
                        base_url=base_url, cliente=self.mp_cliente)
                    return self.redirecionar(
                        f"/empresa/faturas/{fatura_id}"
                        "?aviso=Pix+gerado+—+pague+para+baixar+a+fatura")
                if acao == "verificar":
                    cobranca.verificar_pagamento(
                        db, empresa["id"], fatura_id,
                        cliente=self.mp_cliente)
                    return self.redirecionar(
                        f"/empresa/faturas/{fatura_id}"
                        "?aviso=Pagamento+confirmado+—+fatura+baixada")
        if caminho == "/empresa/financeiro" and metodo == "GET":
            pag = dom.avisos_pagamento_empresa(
                db, empresa["id"], gerar_aviso=not ctx["somente_leitura"])
            if pag["criou_aviso"]:
                push_mod.enviar_async(db, empresa["id"])
            return self.pagina(
                ctx, "Financeiro",
                tpl.pagina_financeiro_empresa(
                    dom.financeiro_empresa(db, empresa["id"])))
        m = re.match(r"^/empresa/diarias/(\d+)/presenca"
                     r"(?:/(marcar|fechar|pagar))?$", caminho)
        if m:
            diaria_id, acao = int(m.group(1)), m.group(2)
            if metodo == "GET" and not acao:
                estado = dom.lista_presenca(db, empresa["id"], diaria_id)
                return self.pagina(ctx, "Lista de presença",
                                   tpl.pagina_presenca(estado, token_csrf))
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                if acao == "marcar":
                    dom.marcar_presenca(
                        db, empresa["id"], diaria_id,
                        int(form.get("freelancer_id") or 0),
                        form.get("status", ""))
                    return self.redirecionar(
                        f"/empresa/diarias/{diaria_id}/presenca")
                if acao == "fechar":
                    resultado = dom.fechar_lista_presenca(
                        db, empresa["id"], diaria_id)
                    for fid in (resultado["presentes"]
                                + resultado["ausentes"]):
                        push_mod.enviar_async(db, fid)
                    return self.redirecionar(
                        f"/empresa/diarias/{diaria_id}/presenca"
                        "?aviso=Lista+fechada+—+pagamento+gerado")
                if acao == "pagar":
                    freelancer_id = form.get("freelancer_id")
                    pagos = dom.marcar_pago(
                        db, empresa["id"], diaria_id,
                        int(freelancer_id) if freelancer_id else None)
                    for fid in pagos:
                        push_mod.enviar_async(db, fid)
                    return self.redirecionar(
                        f"/empresa/diarias/{diaria_id}/presenca"
                        "?aviso=Pagamento+marcado")
        if caminho == "/empresa/prioritarios":
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                dom.adicionar_prioritario(db, empresa["id"], form.get("telefone", ""),
                                          form.get("nome", ""))
                return self.redirecionar("/empresa/prioritarios?aviso=Prioritário+adicionado")
            lista = dom.listar_prioritarios(db, empresa["id"])
            linhas = ""
            for p in lista:
                estado = ("com conta" if p["freelancer_id"]
                          else "pendente — vincula quando se cadastrar com esse telefone")
                linhas += f"""<article class="cartao pessoa">
                  <h3>{esc(p['nome'] or 'Sem nome ainda')}</h3>
                  <p class="meta">{esc(p['telefone'])} · {estado}</p>
                  <form method="post" action="/empresa/prioritarios/{p['id']}/remover" class="inline">
                  {tpl.csrf(token_csrf)}<button class="btn btn-mini btn-claro" type="submit">Remover</button></form>
                </article>"""
            corpo = f"""
            <h1>Meus prioritários</h1>
            <p>Quem está aqui vê suas diárias antes de todo mundo. A lista é privada:
            só você enxerga.</p>
            <form method="post" action="/empresa/prioritarios" class="cartao form">
              {tpl.csrf(token_csrf)}
              {tpl.campo("Telefone / WhatsApp do freelancer", "telefone", "", tipo="tel",
                         obrigatorio=True, inputmode="tel",
                         dica="Se ele ainda não tem conta, fica pendente e vincula no cadastro.")}
              {tpl.campo("Nome (opcional)", "nome", "")}
              <button class="btn" type="submit">Adicionar prioritário</button>
            </form>
            {linhas or '<p class="vazio">Nenhum prioritário ainda.</p>'}"""
            return self.pagina(ctx, "Prioritários", corpo)
        if caminho == "/empresa/configuracoes":
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                nome = (form.get("nome") or "").strip()
                cidade = (form.get("cidade") or "").strip()
                if len(nome) < 2:
                    raise dom.Erro("informe o nome da empresa")
                db.execute("UPDATE usuarios SET nome = ?, cidade = ? WHERE id = ?",
                           (nome, cidade, empresa["id"]))
                return self.redirecionar(
                    "/empresa/configuracoes?aviso=Dados+da+empresa+atualizados")
            corpo = f"""
            <h1>Minha empresa</h1>
            <p>{tpl.reputacao(empresa.get('reputacao_media'), empresa.get('reputacao_qtd'))}</p>
            {tpl.form_imagem("/empresa/logo", "/empresa/logo/remover",
                             token_csrf, "Logo da empresa", empresa, "logo")}
            <form method="post" action="/empresa/configuracoes" class="cartao form">
              {tpl.csrf(token_csrf)}
              {tpl.campo("Nome da empresa", "nome", empresa["nome"], obrigatorio=True)}
              {tpl.campo("Cidade", "cidade", empresa["cidade"])}
              <p class="meta">Telefone (login): {esc(empresa['telefone'])} ·
              CPF do responsável: {esc(dom.mascarar_cpf(empresa.get('cpf')))}</p>
              <button class="btn" type="submit">Salvar dados</button>
            </form>
            {tpl.bloco_portaria_empresa(
                portaria_mod.portaria_da_empresa(db, empresa["id"]),
                portaria_mod.link_portaria(
                    portaria_mod.portaria_da_empresa(db, empresa["id"])),
                token_csrf)}
            {tpl.bloco_notificacoes_telefone()}
            <h2>Avaliações recebidas</h2>
            {tpl.lista_avaliacoes(dom.avaliacoes_recebidas(db, empresa["id"]))}"""
            return self.pagina(ctx, "Minha empresa", corpo)
        if caminho in ("/empresa/portaria", "/empresa/portaria/regenerar",
                       "/empresa/portaria/revogar") and metodo == "POST":
            self.conferir_csrf(ctx, form)
            if caminho == "/empresa/portaria":
                portaria_mod.salvar_portaria(
                    db, empresa["id"], form.get("nome", ""))
                aviso = "Portaria+salva"
            elif caminho.endswith("/regenerar"):
                portaria_mod.regenerar_link(db, empresa["id"])
                aviso = "Link+novo+gerado+—+o+antigo+não+funciona+mais"
            else:
                portaria_mod.revogar_link(db, empresa["id"])
                aviso = "Link+da+portaria+revogado"
            return self.redirecionar(
                f"/empresa/configuracoes?aviso={aviso}#portaria")
        if caminho == "/empresa/logo" and metodo == "POST":
            self.conferir_csrf(ctx, form)
            imagem = self.imagem_enviada(ctx, form)
            if imagem is None:
                raise dom.Erro("escolha uma imagem para enviar")
            dom.salvar_imagem(db, empresa, imagem)
            return self.redirecionar("/empresa/configuracoes?aviso=Logo+atualizada")
        if caminho == "/empresa/logo/remover" and metodo == "POST":
            self.conferir_csrf(ctx, form)
            dom.remover_imagem(db, empresa)
            return self.redirecionar("/empresa/configuracoes?aviso=Logo+removida")
        m = re.match(r"^/empresa/prioritarios/(\d+)/remover$", caminho)
        if m and metodo == "POST":
            self.conferir_csrf(ctx, form)
            dom.remover_prioritario(db, empresa["id"], int(m.group(1)))
            return self.redirecionar("/empresa/prioritarios?aviso=Prioritário+removido")
        return self.pagina(ctx, "Não encontrado", "<h1>Página não encontrada</h1>", status=404)

    # ----------------------------------------------------------- freelancer
    def _freelancer(self, metodo, caminho, query, form, ctx):
        db, freelancer = self.db, ctx["usuario"]
        token_csrf = _csrf(ctx["token"])
        if caminho == "/freelancer" and metodo == "GET":
            pag = dom.avisos_pagamento_freelancer(
                db, freelancer["id"],
                gerar_aviso=not ctx["somente_leitura"])
            if pag["criou_aviso"]:
                push_mod.enviar_async(db, freelancer["id"])
            disponiveis = dom.diarias_disponiveis(
                db, freelancer["id"], gerar_avisos=not ctx["somente_leitura"])
            minhas = dom.minhas_diarias(db, freelancer["id"])
            resumo = dom.resumo_faltas(db, freelancer["id"])
            bloqueio = resumo["bloqueio_atual"]
            corpo = f"""
            <h1 class="com-avatar">{tpl.avatar(freelancer['nome'],
                freelancer['id'], "foto", freelancer.get("tem_imagem"),
                freelancer.get("imagem_em"),
                classe="avatar avatar-grande")}
            Olá, {esc(freelancer['nome'].split()[0])}</h1>
            {tpl.aviso_chave_pix(freelancer)}
            {tpl.aviso_bloqueio_falta(resumo)}
            <div class="numeros">
              <div><strong>{len(disponiveis)}</strong><span>diárias abertas pra você</span></div>
              <div><strong>{len(minhas['aguardando'])}</strong><span>aguardando confirmação</span></div>
              <div><strong>{len(minhas['confirmadas'])}</strong><span>confirmadas</span></div>
            </div>
            <p><a class="btn btn-grande" href="/diarias">Encontrar diárias</a></p>
            <h2>Abertas agora</h2>
            {''.join(tpl.card_diaria_freelancer(
                d, token_csrf,
                bloqueio["fim_em"] if bloqueio else None)
                for d in disponiveis[:5])
             or '<p class="vazio">Nenhuma diária aberta pra você neste momento.</p>'}"""
            return self.pagina(ctx, "Início", corpo)
        if caminho == "/diarias" and metodo == "GET":
            filtros = {}
            if query.get("cidade", [""])[0]:
                filtros["cidade"] = query["cidade"][0]
            if query.get("categoria", [""])[0]:
                filtros["categoria"] = query["categoria"][0]
            if query.get("data", [""])[0]:
                filtros["data"] = query["data"][0]
            for chave in ("valor_min", "valor_max"):
                bruto = query.get(chave, [""])[0].replace(",", ".")
                if bruto:
                    try:
                        filtros[chave] = int(round(float(bruto) * 100))
                    except ValueError:
                        pass
            if query.get("prazo_max", [""])[0] != "":
                try:
                    filtros["prazo_max"] = int(query["prazo_max"][0])
                except ValueError:
                    pass
            disponiveis = dom.diarias_disponiveis(
                db, freelancer["id"], filtros,
                gerar_avisos=not ctx["somente_leitura"])
            categorias = [""] + self.categorias()
            resumo = dom.resumo_faltas(db, freelancer["id"])
            bloqueio = resumo["bloqueio_atual"]
            corpo = f"""
            <h1>Encontrar diárias</h1>
            {tpl.aviso_bloqueio_falta(resumo)}
            <form method="get" action="/diarias" class="cartao form filtros">
              {tpl.campo("Cidade", "cidade", filtros.get("cidade", ""))}
              {tpl.selecao("Categoria", "categoria", categorias, filtros.get("categoria", ""))}
              {tpl.campo("Data", "data", filtros.get("data", ""), tipo="date")}
              <div class="grade2">
                {tpl.campo("Valor mín. (R$)", "valor_min", query.get("valor_min", [""])[0], inputmode="decimal")}
                {tpl.campo("Valor máx. (R$)", "valor_max", query.get("valor_max", [""])[0], inputmode="decimal")}
              </div>
              <label class="campo"><span>💸 Pagamento em até</span>
                <select name="prazo_max">
                  <option value="">Qualquer prazo</option>
                  {''.join(
                      f'<option value="{dias}"'
                      f'{" selected" if filtros.get("prazo_max") == dias else ""}>'
                      f'{rotulo}</option>'
                      for dias, rotulo in tpl.PRAZOS_PAGAMENTO)}
                </select></label>
              <button class="btn btn-claro" type="submit">Filtrar</button>
            </form>
            {''.join(tpl.card_diaria_freelancer(
                d, token_csrf, bloqueio["fim_em"] if bloqueio else None)
                for d in disponiveis)
             or '<p class="vazio">Nenhuma diária aberta com esses filtros agora.</p>'}"""
            return self.pagina(ctx, "Encontrar diárias", corpo)
        m = re.match(r"^/diarias/(\d+)/(eu-vou|desistir|avaliar|recebimento)$", caminho)
        if m and metodo == "POST":
            self.conferir_csrf(ctx, form)
            diaria_id = int(m.group(1))
            if m.group(2) == "recebimento":
                dom.confirmar_recebimento(db, freelancer["id"], diaria_id)
                diaria = dom.buscar_diaria(db, diaria_id)
                if diaria:
                    push_mod.enviar_async(db, diaria["empresa_id"])
                return self.redirecionar(
                    "/minhas-diarias?aviso=Recebimento+confirmado")
            if m.group(2) == "avaliar":
                dom.avaliar(db, freelancer, diaria_id, form.get("estrelas"),
                            form.get("comentario", ""))
                diaria = dom.buscar_diaria(db, diaria_id)
                if diaria:
                    push_mod.enviar_async(db, diaria["empresa_id"])
                return self.redirecionar("/minhas-diarias?aviso=Avaliação+salva")
            if m.group(2) == "eu-vou":
                dom.eu_vou(db, freelancer["id"], diaria_id)
                diaria = dom.buscar_diaria(db, diaria_id)
                if diaria:  # novo freelancer interessado: acorda a empresa
                    push_mod.enviar_async(db, diaria["empresa_id"])
                return self.redirecionar("/minhas-diarias?aviso=EU+VOU+registrado+—+aguardando+a+empresa+confirmar")
            dom.desistir(db, freelancer["id"], diaria_id)
            return self.redirecionar("/minhas-diarias?aviso=Desistência+registrada")
        if caminho == "/minhas-diarias" and metodo == "GET":
            pag = dom.avisos_pagamento_freelancer(
                db, freelancer["id"],
                gerar_aviso=not ctx["somente_leitura"])
            if pag["criou_aviso"]:
                push_mod.enviar_async(db, freelancer["id"])
            grupos = dom.minhas_diarias(db, freelancer["id"])

            def secao(titulo, itens, com_desistir=False):
                if not itens:
                    return f"<h2>{titulo}</h2><p class='vazio'>Nada aqui.</p>"
                cards = ""
                for d in itens:
                    desistir = ""
                    if com_desistir:
                        desistir = (f'<form method="post" class="inline" action="/diarias/{d["id"]}/desistir">'
                                    f'{tpl.csrf(token_csrf)}<button class="btn btn-claro" type="submit">Desistir</button></form>')
                    presenca_html = tpl.prazo_pagamento_html(d)
                    if d["meu_status"] == "confirmado":
                        extras = ""
                        if d.get("lista_status") == "fechada" and \
                                d.get("presenca_status"):
                            extras = tpl.badge_presenca(
                                d["presenca_status"]) + " "
                            if d["presenca_status"] == "ausente":
                                extras += ('<span class="meta">falta '
                                           'registrada — 3 faltas '
                                           'bloqueiam</span> ')
                        confirmar_rec = ""
                        if d.get("pago_em") and not d.get(
                                "recebimento_confirmado_em"):
                            confirmar_rec = f"""
                                <form method="post" class="inline"
                                      action="/diarias/{d['id']}/recebimento">
                                  {tpl.csrf(token_csrf)}
                                  <button class="btn btn-mini btn-ambar"
                                          type="submit">
                                    Confirmar recebimento</button>
                                </form>"""
                        presenca_html += (
                            f"<p>{extras}"
                            f"{tpl.badge_pagamento(d.get('pagamento'))}"
                            f"{confirmar_rec}</p>")
                    avaliar = ""
                    if d["meu_status"] == "confirmado":
                        if dom.avaliacao_liberada(d):
                            avaliar = tpl.form_avaliacao(
                                f"/diarias/{d['id']}/avaliar", token_csrf,
                                f"Avaliar {d['empresa_nome']}",
                                d.get("minha_avaliacao"),
                                d.get("meu_comentario") or "")
                        else:
                            avaliar = ('<p class="meta">A avaliação libera depois '
                                       'do término da diária.</p>')
                    cards += f"""<article class="cartao diaria">
                      <div class="diaria-topo"><h3>{esc(d['funcao'])}</h3>
                      <span class="valor">{tpl.dinheiro(d['valor_centavos'])}</span></div>
                      <p class="meta empresa-linha">{tpl.avatar(
                          d['empresa_nome'], d['empresa_id'], "logo",
                          d.get("empresa_tem_logo"), d.get("empresa_logo_em"),
                          classe="avatar avatar-mini")}
                      <strong>{esc(d['empresa_nome'])}</strong>
                      {tpl.reputacao(d.get('empresa_reputacao_media'), d.get('empresa_reputacao_qtd'))} ·
                      {tpl.data_br(d['data'])} · {tpl.hora(d['inicio'])}–{tpl.hora(d['termino'])} ·
                      {esc(d['cidade'])}</p>
                      <p><span class="badge neutro">{tpl.STATUS_INTERESSE.get(d['meu_status'], d['meu_status'])}</span>
                      {desistir}</p>{presenca_html}{avaliar}</article>"""
                return f"<h2>{titulo}</h2>{cards}"

            resumo = dom.resumo_faltas(db, freelancer["id"])
            financeiro = dom.financeiro_freelancer(db, freelancer["id"])
            corpo = ("<h1>Minhas diárias</h1>"
                     + tpl.aviso_bloqueio_falta(resumo)
                     + f"""<div class="numeros">
                       <div><strong>{tpl.dinheiro(financeiro['a_receber_centavos'])}</strong>
                       <span>a receber</span></div>
                       <div><strong>{tpl.dinheiro(financeiro.get('vencendo_hoje_centavos', 0))}</strong>
                       <span>vencendo hoje ({financeiro.get('vencendo_hoje_qtd', 0)})</span></div>
                       <div><strong>{tpl.dinheiro(financeiro.get('atrasados_centavos', 0))}</strong>
                       <span>⚠️ atrasado ({financeiro.get('atrasados_qtd', 0)})</span></div>
                       <div><strong>{tpl.dinheiro(financeiro['recebido_centavos'])}</strong>
                       <span>já recebido</span></div>
                       <div><strong>{resumo['presencas']}</strong>
                       <span>presenças</span></div>
                       <div><strong>{resumo['faltas_total']}</strong>
                       <span>faltas no histórico</span></div>
                     </div>"""
                     + secao("Confirmadas", grupos["confirmadas"], True)
                     + secao("Aguardando confirmação", grupos["aguardando"], True)
                     + secao("Histórico", grupos["encerradas"]))
            return self.pagina(ctx, "Minhas diárias", corpo)
        if caminho == "/historico" and metodo == "GET":
            historico = dom.historico_freelancer(
                db, freelancer["id"],
                periodo_dias=_periodo_query(query),
                busca=query.get("busca", [""])[0][:80])
            return self.pagina(ctx, "Meu histórico",
                               tpl.pagina_historico_freelancer(historico))
        if caminho == "/perfil":
            if metodo == "POST":
                self.conferir_csrf(ctx, form)
                nome = (form.get("nome") or "").strip()
                cidade = (form.get("cidade") or "").strip()
                if len(nome) < 2:
                    raise dom.Erro("informe o nome")
                db.execute("UPDATE usuarios SET nome = ?, cidade = ? WHERE id = ?",
                           (nome, cidade, freelancer["id"]))
                return self.redirecionar("/perfil?aviso=Perfil+atualizado")
            resumo = dom.resumo_faltas(db, freelancer["id"])
            financeiro = dom.financeiro_freelancer(db, freelancer["id"])
            corpo = f"""
            <h1>Meu perfil</h1>
            <p>{tpl.reputacao(freelancer.get('reputacao_media'), freelancer.get('reputacao_qtd'))}</p>
            {tpl.aviso_chave_pix(freelancer)}
            {tpl.aviso_bloqueio_falta(resumo)}
            <h2>Presença e faltas</h2>
            {tpl.resumo_presenca_html(resumo)}
            <p class="meta">Regra: 3 faltas em diárias confirmadas bloqueiam
            por {resumo['proxima_duracao_dias']} dias em todas as empresas
            (progressivo: 7 → 14 → 30 → 60 → 90 dias). Desistir avisando
            antes do início não é falta. A receber:
            <strong>{tpl.dinheiro(financeiro['a_receber_centavos'])}</strong> ·
            já recebido:
            <strong>{tpl.dinheiro(financeiro['recebido_centavos'])}</strong>.</p>
            {tpl.form_imagem("/perfil/foto", "/perfil/foto/remover",
                             token_csrf, "Foto de perfil", freelancer, "foto")}
            <form method="post" action="/perfil" class="cartao form">
              {tpl.csrf(token_csrf)}
              {tpl.campo("Nome completo", "nome", freelancer["nome"], obrigatorio=True)}
              {tpl.campo("Cidade", "cidade", freelancer["cidade"])}
              <p class="meta">Telefone (login): {esc(freelancer['telefone'])} ·
              CPF: {esc(dom.mascarar_cpf(freelancer.get('cpf')))}</p>
              <button class="btn" type="submit">Salvar</button>
            </form>
            <form method="post" action="/perfil/chave-pix" id="chave-pix"
                  class="cartao form">
              {tpl.csrf(token_csrf)}
              <h2>🔑 Minha chave Pix</h2>
              <p class="meta">É nela que a empresa deposita o pagamento
              da diária, depois de confirmar você. A conta precisa
              estar no mesmo CPF do seu cadastro.</p>
              {tpl.campos_chave_pix(freelancer.get("chave_pix") or "",
                                    freelancer.get("chave_pix_tipo")
                                    or "cpf")}
              <button class="btn" type="submit">Salvar chave Pix</button>
            </form>
            {tpl.bloco_notificacoes_telefone()}
            <h2>Avaliações recebidas</h2>
            {tpl.lista_avaliacoes(dom.avaliacoes_recebidas(db, freelancer["id"]))}"""
            return self.pagina(ctx, "Perfil", corpo)
        if caminho == "/perfil/chave-pix" and metodo == "POST":
            self.conferir_csrf(ctx, form)
            dom.atualizar_chave_pix(
                db, freelancer, form.get("chave_pix", ""),
                form.get("chave_pix_tipo", ""),
                form.get("declaracao_pix"))
            return self.redirecionar(
                "/perfil?aviso=Chave+Pix+salva#chave-pix")
        if caminho == "/perfil/foto" and metodo == "POST":
            self.conferir_csrf(ctx, form)
            imagem = self.imagem_enviada(ctx, form)
            if imagem is None:
                raise dom.Erro("escolha uma imagem para enviar")
            dom.salvar_imagem(db, freelancer, imagem)
            return self.redirecionar("/perfil?aviso=Foto+atualizada")
        if caminho == "/perfil/foto/remover" and metodo == "POST":
            self.conferir_csrf(ctx, form)
            dom.remover_imagem(db, freelancer)
            return self.redirecionar("/perfil?aviso=Foto+removida")
        return self.pagina(ctx, "Não encontrado", "<h1>Página não encontrada</h1>", status=404)

    # ---------------------------------------------------------------- admin
    def _admin(self, metodo, caminho, query, form, ctx):
        db = self.db
        token_csrf = _csrf(ctx["token"])
        if metodo == "POST":
            self.conferir_csrf(ctx, form)
            m = re.match(r"^/admin/usuarios/(\d+)/(bloquear|desbloquear)$", caminho)
            if m:
                db.execute("UPDATE usuarios SET bloqueado = ? WHERE id = ?",
                           (1 if m.group(2) == "bloquear" else 0, int(m.group(1))))
                dom.auditar(db, "admin", m.group(2) + "_usuario", m.group(1))
                return self.redirecionar("/admin?aviso=Feito")
            if caminho == "/admin/categorias":
                nome = (form.get("nome") or "").strip()
                if len(nome) < 2:
                    raise dom.Erro("informe a categoria")
                db.execute("INSERT OR IGNORE INTO categorias (nome) VALUES (?)", (nome,))
                db.execute("UPDATE categorias SET ativa = 1 WHERE nome = ?", (nome,))
                dom.auditar(db, "admin", "categoria_adicionar", nome)
                return self.redirecionar("/admin?aviso=Categoria+salva")
            m = re.match(r"^/admin/avaliacoes/(\d+)/(ocultar|reexibir)$", caminho)
            if m:
                dom.ocultar_avaliacao(db, int(m.group(1)),
                                      m.group(2) == "ocultar")
                return self.redirecionar("/admin?aviso=Avaliação+atualizada")
            m = re.match(r"^/admin/categorias/(\d+)/desativar$", caminho)
            if m:
                db.execute("UPDATE categorias SET ativa = 0 WHERE id = ?", (int(m.group(1)),))
                dom.auditar(db, "admin", "categoria_desativar", m.group(1))
                return self.redirecionar("/admin?aviso=Categoria+desativada")
            m = re.match(r"^/admin/bloqueios-falta/(\d+)/desbloquear$", caminho)
            if m:
                bloqueio = dom.desbloquear_falta_admin(db, int(m.group(1)))
                push_mod.enviar_async(db, bloqueio["freelancer_id"])
                return self.redirecionar("/admin?aviso=Bloqueio+removido")
            m = re.match(r"^/admin/presencas/(\d+)/corrigir$", caminho)
            if m:
                resultado = dom.corrigir_presenca_admin(
                    db, int(m.group(1)), form.get("status", ""))
                push_mod.enviar_async(
                    db, resultado["presenca"]["freelancer_id"])
                return self.redirecionar("/admin?aviso=Presença+corrigida")
            # Cobrança da plataforma (versão com checkout Mercado Pago)
            if caminho == "/admin/cobranca/configuracao":
                preco_txt = (form.get("preco") or "0").replace(".", "") \
                    .replace(",", ".")
                try:
                    preco = int(round(float(preco_txt) * 100))
                    carencia = int(form.get("carencia") or 3)
                    cota = int(form.get("cota_gratuita")
                               if form.get("cota_gratuita") not in (None, "")
                               else cobranca.COTA_GRATUITA_PADRAO)
                except ValueError:
                    raise dom.Erro("preço, carência ou cota inválidos")
                cobranca.salvar_configuracao(
                    db, form.get("ativa") == "1", preco, carencia,
                    cota_gratuita=cota)
                return self.redirecionar(
                    "/admin/cobranca?aviso=Configuração+salva")
            m = re.match(r"^/admin/cobranca/faturas/(\d+)/paga$", caminho)
            if m:
                fatura = cobranca.marcar_fatura_paga_admin(
                    db, int(m.group(1)))
                push_mod.enviar_async(db, fatura["empresa_id"])
                return self.redirecionar(
                    "/admin/cobranca?aviso=Fatura+marcada+como+paga")
            m = re.match(r"^/admin/cobranca/empresas/(\d+)/liberar$",
                         caminho)
            if m:
                cobranca.liberar_empresa_admin(db, int(m.group(1)))
                return self.redirecionar(
                    "/admin/cobranca?aviso=Publicação+liberada")
            # Isenção da taxa por empresa: só admin geral (esta área
            # já exige papel admin); nada em página pública/de vendas.
            m = re.match(r"^/admin/cobranca/empresas/(\d+)/isencao$",
                         caminho)
            if m:
                isenta = form.get("isenta") == "1"
                cobranca.definir_isencao_admin(db, int(m.group(1)),
                                               isenta)
                return self.redirecionar(
                    "/admin/cobranca?aviso="
                    + ("Empresa+isenta+da+taxa" if isenta
                       else "Isenção+retirada"))
        if caminho == "/admin/cobranca" and metodo == "GET":
            return self.pagina(
                ctx, "Cobrança da plataforma",
                tpl.pagina_cobranca_admin(
                    self.cfg_cobranca(),
                    cobranca.resumo_receita(db),
                    cobranca.faturas_admin(db), token_csrf,
                    cobranca.cotas_admin(db)))
        m = re.match(r"^/admin/usuarios/(\d+)/historico$", caminho)
        if m and metodo == "GET":
            dados = dom.historico_admin_usuario(db, int(m.group(1)))
            return self.pagina(ctx, "Histórico do usuário",
                               tpl.pagina_historico_admin(dados))
        # Dashboard dinâmica (5 consultas agregadas) + gestão abaixo.
        periodo = 14 if query.get("periodo", ["30"])[0] == "14" else 30
        dados = dom.dashboard_admin(db, periodo)
        # Só os campos exibidos: nunca senha_hash; telefone vai mascarado.
        usuarios = db.query(
            "SELECT id, tipo, nome, telefone, cpf, cidade, bloqueado, "
            "criado_em FROM usuarios ORDER BY tipo, nome LIMIT 200")
        diarias = db.query(
            "SELECT d.*, u.nome AS empresa_nome FROM diarias d "
            "JOIN usuarios u ON u.id = d.empresa_id ORDER BY d.id DESC LIMIT 50")
        categorias = db.query("SELECT * FROM categorias ORDER BY nome")
        avaliacoes = db.query(
            "SELECT a.*, u.nome AS avaliador_nome, v.nome AS avaliado_nome, "
            "d.funcao FROM avaliacoes a "
            "JOIN usuarios u ON u.id = a.avaliador_id "
            "JOIN usuarios v ON v.id = a.avaliado_id "
            "JOIN diarias d ON d.id = a.diaria_id "
            "ORDER BY a.id DESC LIMIT 50")
        linhas_usuarios = ""
        for u in usuarios:
            acao = "desbloquear" if u["bloqueado"] else "bloquear"
            linhas_usuarios += f"""<article class="cartao pessoa">
              <h3>{esc(u['nome'])} <span class="badge neutro">{esc(u['tipo'])}</span>
              {'<span class="badge alerta">bloqueado</span>' if u['bloqueado'] else ''}</h3>
              <p class="meta">{esc(tpl.mascarar_telefone(u['telefone']))} · CPF {esc(dom.mascarar_cpf(u.get('cpf')))} ·
              {esc(u['cidade'])} · desde {tpl.data_br(u['criado_em'])}</p>
              <a class="btn btn-mini btn-claro" href="/admin/usuarios/{u['id']}/historico">🗂️ Histórico</a>
              <form method="post" class="inline" action="/admin/usuarios/{u['id']}/{acao}">
              {tpl.csrf(token_csrf)}<button class="btn btn-mini btn-claro" type="submit">{acao.capitalize()}</button></form>
            </article>"""
        linhas_diarias = "".join(
            f"""<article class="cartao"><h3>{esc(d['funcao'])}</h3>
            <p class="meta">{esc(d['empresa_nome'])} · {tpl.data_br(d['data'])} ·
            {tpl.dinheiro(d['valor_centavos'])} · {d['vagas']} vaga(s) · {esc(d['status'])}</p></article>"""
            for d in diarias) or '<p class="vazio">Nenhuma diária.</p>'
        linhas_categorias = ""
        for c in categorias:
            desativar = ""
            if c["ativa"]:
                desativar = (f'<form method="post" class="inline" action="/admin/categorias/{c["id"]}/desativar">'
                             f'{tpl.csrf(token_csrf)}<button class="btn btn-mini btn-claro" type="submit">Desativar</button></form>')
            linhas_categorias += (f'<p>{esc(c["nome"])} '
                                  f'{"<span class=badge alerta>inativa</span>" if not c["ativa"] else ""} '
                                  f'{desativar}</p>')
        linhas_avaliacoes = ""
        for a in avaliacoes:
            acao = "reexibir" if a["oculta"] else "ocultar"
            linhas_avaliacoes += f"""<article class="cartao">
              <p>{tpl.estrelas(a['estrelas'])} {esc(a['avaliador_nome'])} →
              {esc(a['avaliado_nome'])} <span class="meta">· {esc(a['funcao'])} ·
              {tpl.data_br(a['criado_em'])}</span>
              {'<span class="badge alerta">oculta</span>' if a['oculta'] else ''}</p>
              {f"<p>{esc(a['comentario'])}</p>" if a['comentario'] else ''}
              <form method="post" class="inline" action="/admin/avaliacoes/{a['id']}/{acao}">
              {tpl.csrf(token_csrf)}<button class="btn btn-mini btn-claro" type="submit">{acao.capitalize()}</button></form>
            </article>"""
        linhas_avaliacoes = linhas_avaliacoes or '<p class="vazio">Nenhuma avaliação ainda.</p>'
        bloqueios = db.query(
            "SELECT b.*, u.nome AS freelancer_nome FROM bloqueios_falta b "
            "JOIN usuarios u ON u.id = b.freelancer_id "
            "ORDER BY b.id DESC LIMIT 50")
        linhas_bloqueios = ""
        for b in bloqueios:
            vigente = (not b["desbloqueado_em"]
                       and b["fim_em"] > dom.fmt_dt(dom.agora()))
            acao_bloqueio = ""
            if not b["desbloqueado_em"]:
                acao_bloqueio = f"""
              <form method="post" class="inline"
                    action="/admin/bloqueios-falta/{b['id']}/desbloquear">
              {tpl.csrf(token_csrf)}
              <button class="btn btn-mini btn-claro" type="submit">
                Desbloquear</button></form>"""
            estado_bloqueio = ("vigente" if vigente else
                               "desbloqueado" if b["desbloqueado_em"]
                               else "cumprido")
            linhas_bloqueios += f"""<article class="cartao">
              <p><strong>{esc(b['freelancer_nome'])}</strong>
              <span class="badge {'alerta' if vigente else 'neutro'}">
                {estado_bloqueio}</span></p>
              <p class="meta">ciclo {b['ciclo']} · {b['dias']} dias ·
              {tpl.dt_br(b['inicio_em'])} até {tpl.dt_br(b['fim_em'])}</p>
              {acao_bloqueio}</article>"""
        linhas_bloqueios = linhas_bloqueios or \
            '<p class="vazio">Nenhum bloqueio por faltas ainda.</p>'
        presencas = db.query(
            "SELECT p.*, f.nome AS freelancer_nome, d.funcao, "
            "u.nome AS empresa_nome FROM presencas p "
            "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
            "JOIN diarias d ON d.id = p.diaria_id "
            "JOIN usuarios f ON f.id = p.freelancer_id "
            "JOIN usuarios u ON u.id = d.empresa_id "
            "WHERE l.status = 'fechada' ORDER BY p.id DESC LIMIT 50")
        linhas_presencas = ""
        for p in presencas:
            outro = "ausente" if p["status"] == "presente" else "presente"
            linhas_presencas += f"""<article class="cartao">
              <p>{tpl.badge_presenca(p['status'])}
              <strong>{esc(p['freelancer_nome'])}</strong>
              <span class="meta">· {esc(p['funcao'])} ·
              {esc(p['empresa_nome'])} ·
              {tpl.dinheiro(p['valor_centavos'])}
              {'· pago' if p['pago_em'] else ''}</span></p>
              <form method="post" class="inline"
                    action="/admin/presencas/{p['id']}/corrigir"
                    onsubmit="return confirm('Corrigir para {outro}? A conta da diária é recalculada.')">
              {tpl.csrf(token_csrf)}
              <input type="hidden" name="status" value="{outro}">
              <button class="btn btn-mini btn-claro" type="submit">
                Corrigir para {outro}</button></form>
            </article>"""
        linhas_presencas = linhas_presencas or \
            '<p class="vazio">Nenhuma presença em lista fechada ainda.</p>'
        total_usuarios = dados["kpis"]["empresas"] + dados["kpis"]["freelancers"]
        receita = cobranca.resumo_receita(db)
        secoes = f"""
        <section>
          <h2>💰 Receita da plataforma</h2>
          <div class="numeros">
            <div><strong>{tpl.dinheiro(receita['faturado'])}</strong>
            <span>faturado</span></div>
            <div><strong>{tpl.dinheiro(receita['recebido'])}</strong>
            <span>recebido</span></div>
            <div><strong>{tpl.dinheiro(receita['em_aberto'])}</strong>
            <span>em aberto</span></div>
            <div><strong>{tpl.dinheiro(receita['atrasado'])}</strong>
            <span>atrasado ({receita['faturas_atrasadas']} fatura(s))</span></div>
          </div>
          <p><a class="btn btn-mini" href="/admin/cobranca">
          Gerenciar cobrança e faturas</a></p>
        </section>
        <section data-dash-painel="usuarios">
          <h2>Empresas e freelancers ({total_usuarios})</h2>
          {linhas_usuarios or '<p class="vazio">Nenhum usuário ainda.</p>'}
        </section>
        <section data-dash-painel="diarias" hidden>
          <h2>Diárias recentes</h2>{linhas_diarias}
        </section>
        <section data-dash-painel="avaliacoes" hidden>
          <h2>Avaliações recentes (moderação)</h2>
          {linhas_avaliacoes}
        </section>
        <section data-dash-painel="presencas" hidden>
          <h2>Bloqueios por faltas</h2>
          {linhas_bloqueios}
          <h2>Presenças em listas fechadas (correção)</h2>
          <p class="meta">Depois do fechamento, só o admin corrige a
          marcação — a conta da diária é recalculada e tudo fica em
          auditoria.</p>
          {linhas_presencas}
        </section>
        <section data-dash-painel="categorias" hidden>
          <h2>Categorias</h2>
          <form method="post" action="/admin/categorias" class="cartao form">
            {tpl.csrf(token_csrf)}
            {tpl.campo("Nova categoria", "nome", "", obrigatorio=True)}
            <button class="btn" type="submit">Adicionar</button>
          </form>
          {linhas_categorias}
        </section>"""
        corpo = tpl.dashboard_admin(
            dados,
            {"banco": db.nome, "configurado": self.configurado,
             "uptime": self.uptime_texto()},
            secoes)
        return self.pagina(ctx, "Administração geral", corpo)

class _Redirecionar(Exception):
    def __init__(self, destino):
        self.destino = destino


# Foto de celular tem vários MB: o navegador reduz antes de enviar e o
# original nem vai junto, mas o limite precisa acomodar o caminho sem JS
# (arquivo original de até 12 MB) para o usuário receber o erro claro de
# validação, e não um corte seco de conexão.
CORPO_MAX_BYTES = 13 * 1024 * 1024


def _parse_multipart(bruto, content_type):
    """Parser multipart/form-data mínimo: devolve (form, arquivos).

    arquivos: {nome: (filename, content_type, bytes)}. Sem biblioteca
    externa e sem gravar nada em disco.
    """
    m = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not m:
        return {}, {}
    fronteira = b"--" + m.group(1).encode()
    form, arquivos = {}, {}
    for parte in bruto.split(fronteira):
        if not parte or parte in (b"--", b"--\r\n", b"\r\n"):
            continue
        if parte.startswith(b"\r\n"):
            parte = parte[2:]
        if parte.endswith(b"--"):
            parte = parte[:-2]
        if parte.endswith(b"\r\n"):
            parte = parte[:-2]
        cabecalho, _, conteudo = parte.partition(b"\r\n\r\n")
        if not _:
            continue
        texto_cab = cabecalho.decode("utf-8", "replace")
        nome_m = re.search(r'name="([^"]+)"', texto_cab)
        if not nome_m:
            continue
        nome = nome_m.group(1)
        arquivo_m = re.search(r'filename="([^"]*)"', texto_cab)
        if arquivo_m is not None:
            tipo_m = re.search(r"Content-Type:\s*([^\r\n]+)", texto_cab, re.I)
            arquivos[nome] = (arquivo_m.group(1),
                              tipo_m.group(1).strip() if tipo_m else "",
                              conteudo)
        else:
            form[nome] = conteudo.decode("utf-8", "replace")
    return form, arquivos


def criar_handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _cookies(self):
            cookies = {}
            for parte in (self.headers.get("Cookie") or "").split(";"):
                if "=" in parte:
                    k, v = parte.strip().split("=", 1)
                    cookies[k] = v
            return cookies

        def _atender(self, metodo, enviar_corpo=True):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            form, arquivos = {}, {}
            if metodo == "POST":
                tamanho = int(self.headers.get("Content-Length") or 0)
                if tamanho > CORPO_MAX_BYTES:
                    # Drena o corpo antes de responder: fechar com dados
                    # não lidos no socket gera RST e o navegador nem vê
                    # a mensagem (falha silenciosa para o usuário).
                    restante = min(tamanho, 32 * 1024 * 1024)
                    while restante > 0:
                        bloco = self.rfile.read(min(restante, 65536))
                        if not bloco:
                            break
                        restante -= len(bloco)
                    self.close_connection = True
                    status, tipo = 413, "text/html; charset=utf-8"
                    corpo = ("<h1>Arquivo muito grande</h1>"
                             "<p>Essa foto passou de 12 MB e não foi enviada. "
                             "Escolha uma imagem menor — foto comum do celular "
                             "o app reduz sozinho antes de enviar.</p>"
                             '<p><a href="javascript:history.back()">'
                             "Voltar e tentar de novo</a></p>").encode()
                    self.send_response(status)
                    self.send_header("Content-Type", tipo)
                    self.send_header("Content-Length", str(len(corpo)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(corpo)
                    return
                bruto_bytes = self.rfile.read(tamanho)
                tipo_envio = self.headers.get("Content-Type") or ""
                if tipo_envio.startswith("multipart/form-data"):
                    form, arquivos = _parse_multipart(bruto_bytes, tipo_envio)
                elif "application/json" in tipo_envio:
                    # Webhook do Mercado Pago: corpo JSON cru em _json.
                    form = {"_json": bruto_bytes.decode("utf-8", "replace")}
                else:
                    bruto = bruto_bytes.decode("utf-8", "replace")
                    form = {k: v[0] for k, v in parse_qs(bruto).items()}
            cabecalhos = {k.lower(): v for k, v in self.headers.items()}
            try:
                status, tipo, corpo, headers = app.tratar(
                    metodo, parsed.path, query, form, self._cookies(), arquivos,
                    cabecalhos)
            except Exception as e:  # nunca derruba o servidor
                # Página e log genéricos: str(e) pode conter URL, token ou
                # senha (ex.: exceção de rede do cliente Turso). Só o tipo.
                print(f"erro interno: {type(e).__name__}", flush=True)
                status, tipo = 500, "text/html; charset=utf-8"
                corpo = ("<h1>Erro interno</h1><p>Algo falhou por aqui — "
                         "tente de novo em instantes.</p>").encode()
                headers = []
            # gzip de texto (HTML/CSS/JS/JSON/manifest): os estáticos já
            # vêm pré-comprimidos da memória; o resto comprime aqui.
            aceita_gzip = "gzip" in (self.headers.get("Accept-Encoding") or "")
            if aceita_gzip and status == 200 and len(corpo) > 512 and \
                    tipo.split(";")[0] in ("text/html", "text/css",
                                           "application/javascript",
                                           "application/json",
                                           "application/manifest+json"):
                ativo = ESTATICOS.get(os.path.basename(parsed.path)) \
                    if parsed.path.startswith("/static/") else None
                corpo = ativo["gzip"] if ativo else gzip.compress(corpo, 6)
                headers = headers + [("Content-Encoding", "gzip"),
                                     ("Vary", "Accept-Encoding")]
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            # HEAD: Content-Length é o do corpo que o GET devolveria,
            # mas nenhum byte de corpo vai na resposta.
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in headers:
                self.send_header(k, v)
            self.end_headers()
            if corpo and enviar_corpo:
                self.wfile.write(corpo)

        def do_GET(self):
            self._atender("GET")

        def do_HEAD(self):
            # Monitores (UptimeRobot) checam com HEAD: mesmo status e
            # cabeçalhos do GET, sem corpo e sem efeito colateral.
            self._atender("HEAD", enviar_corpo=False)

        def do_POST(self):
            self._atender("POST")

    return Handler


def servir(host="0.0.0.0", porta=None):
    porta = porta or int(os.environ.get("PORT", "8000"))
    app = App()
    servidor = ThreadingHTTPServer((host, porta), criar_handler(app))
    print(f"Layon Work no ar em http://{host}:{porta} "
          f"(banco={app.db.nome}, configurado={app.configurado})", flush=True)
    servidor.serve_forever()
