"""Portaria da empresa: link exclusivo + e-mail automático (Resend).

Ordem do João (2026-12-22): a empresa cadastra a portaria dela no
sistema e ganha uma página própria da portaria — quem tem o link vê
só os freelancers CONFIRMADOS daquela empresa (hoje e próximas horas),
para conferir e liberar a entrada. Sem login, sem CPF, sem telefone,
sem chave Pix. O link é revogável/regenerável pela empresa.

E-mail automático: integração com o Resend (plano gratuito) via
RESEND_API_KEY de ambiente — o admin cola a chave direto no Render,
nunca no chat nem no repo. Sem a chave, o sistema funciona igual e a
tela da empresa avisa que o e-mail ainda não foi ativado. Falha de
e-mail NUNCA quebra a confirmação: o disparo é assíncrono e qualquer
erro vira registro de auditoria (sem segredo, sem e-mail, sem token).
"""
import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from html import escape as esc

from . import domain as dom

BASE_URL_PADRAO = "https://layon-work-checkout.onrender.com"
REMETENTE_PADRAO = "Layon Work <onboarding@resend.dev>"
_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")

# Cliente de e-mail injetável (testes usam mock; produção lê só
# RESEND_API_KEY do ambiente). ENVIAR_SINCRONO só para teste.
CLIENTE_EMAIL = None
ENVIAR_SINCRONO = False


def base_url():
    return (os.environ.get("LAYONWORK_BASE_URL", "").strip()
            or BASE_URL_PADRAO).rstrip("/")


def email_configurado():
    if CLIENTE_EMAIL is not None:
        return CLIENTE_EMAIL.configurado
    return bool(os.environ.get("RESEND_API_KEY", "").strip())


# ------------------------------------------------------------- cadastro

def portaria_da_empresa(db, empresa_id):
    linhas = db.query(
        "SELECT * FROM portarias WHERE empresa_id = ?", (empresa_id,))
    return linhas[0] if linhas else None


def _validar_email(email):
    email = (email or "").strip().lower()
    if email and (len(email) > 254 or not _RE_EMAIL.match(email)):
        raise dom.Erro("e-mail da portaria inválido — confira o endereço")
    return email or None


def salvar_portaria(db, empresa_id, nome, email):
    """Empresa cadastra/atualiza a portaria. Na primeira vez o sistema
    gera o link exclusivo; atualizar nome/e-mail NÃO troca o link."""
    nome = (nome or "").strip() or "Portaria"
    if len(nome) > 80:
        raise dom.Erro("nome da portaria muito longo")
    email = _validar_email(email)
    atual = portaria_da_empresa(db, empresa_id)
    agora_txt = dom.fmt_dt(dom.agora())
    if atual is None:
        db.execute(
            "INSERT INTO portarias (empresa_id, nome, email, token, ativo, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,1,?,?)",
            (empresa_id, nome, email, secrets.token_urlsafe(32),
             agora_txt, agora_txt))
        dom.auditar(db, empresa_id, "portaria_cadastrada",
                    "com_email" if email else "sem_email")
    else:
        # Se estava revogada, salvar de novo reativa com link novo
        # (o link antigo nunca volta a valer).
        token = atual["token"] if atual["ativo"] and atual["token"] \
            else secrets.token_urlsafe(32)
        db.execute(
            "UPDATE portarias SET nome = ?, email = ?, token = ?, "
            "ativo = 1, atualizado_em = ? WHERE empresa_id = ?",
            (nome, email, token, agora_txt, empresa_id))
        dom.auditar(db, empresa_id, "portaria_atualizada",
                    "com_email" if email else "sem_email")
    return portaria_da_empresa(db, empresa_id)


def regenerar_link(db, empresa_id):
    """Link novo: o antigo para de funcionar na hora."""
    atual = portaria_da_empresa(db, empresa_id)
    if not atual:
        raise dom.Erro("cadastre a portaria primeiro")
    db.execute(
        "UPDATE portarias SET token = ?, ativo = 1, atualizado_em = ? "
        "WHERE empresa_id = ?",
        (secrets.token_urlsafe(32), dom.fmt_dt(dom.agora()), empresa_id))
    dom.auditar(db, empresa_id, "portaria_link_regenerado")
    return portaria_da_empresa(db, empresa_id)


def revogar_link(db, empresa_id):
    """Desliga a página da portaria: o link atual morre."""
    atual = portaria_da_empresa(db, empresa_id)
    if not atual:
        raise dom.Erro("cadastre a portaria primeiro")
    db.execute(
        "UPDATE portarias SET token = NULL, ativo = 0, atualizado_em = ? "
        "WHERE empresa_id = ?",
        (dom.fmt_dt(dom.agora()), empresa_id))
    dom.auditar(db, empresa_id, "portaria_link_revogado")
    return portaria_da_empresa(db, empresa_id)


def link_portaria(portaria, base=None):
    if not portaria or not portaria.get("ativo") or not portaria.get("token"):
        return ""
    return f"{(base or base_url())}/portaria/{portaria['token']}"


# ------------------------------------------------- página da portaria

def _portaria_por_token(db, token):
    token = (token or "").strip()
    if len(token) < 20:
        return None
    linhas = db.query(
        "SELECT p.*, u.nome AS empresa_nome FROM portarias p "
        "JOIN usuarios u ON u.id = p.empresa_id "
        "WHERE p.token = ? AND p.ativo = 1 AND u.tipo = 'empresa'",
        (token,))
    return linhas[0] if linhas else None


def lista_portaria(db, token, momento=None):
    """Confirmados de hoje e das próximas 12 horas, só da empresa dona
    do link. Retorna None para token inválido/revogado (a rota responde
    404, sem confirmar que o link existiu). Nenhum dado sensível sai
    daqui: sem CPF, sem telefone, sem chave Pix, sem valor da diária."""
    portaria = _portaria_por_token(db, token)
    if not portaria:
        return None
    momento = momento or dom.agora()
    hoje = momento.date().isoformat()
    limite = dom.fmt_dt(momento + timedelta(hours=12))
    itens = db.query(
        "SELECT i.freelancer_id, u.nome AS freelancer_nome, "
        "(im.usuario_id IS NOT NULL) AS freelancer_tem_foto, "
        "im.atualizado_em AS freelancer_foto_em, "
        "d.id AS diaria_id, d.funcao, d.categoria, d.data, d.inicio, "
        "d.termino, d.local, d.cidade "
        "FROM interesses i "
        "JOIN diarias d ON d.id = i.diaria_id "
        "JOIN usuarios u ON u.id = i.freelancer_id "
        "LEFT JOIN imagens_perfil im ON im.usuario_id = u.id "
        "WHERE d.empresa_id = ? AND d.status = 'ativa' "
        "  AND i.status = 'confirmado' "
        "  AND (d.data = ? OR (d.inicio > ? AND d.inicio <= ?)) "
        "ORDER BY d.inicio, u.nome",
        (portaria["empresa_id"], hoje, dom.fmt_dt(momento), limite))
    for item in itens:
        item["empresa_nome"] = portaria["empresa_nome"]
        item["chegou_horario"] = momento >= dom.parse_dt(item["inicio"])
    return {"portaria": portaria, "itens": itens, "momento": momento}


def foto_autorizada(db, token, freelancer_id, momento=None):
    """A foto do freelancer só abre pelo link da portaria se ele está
    confirmado numa diária daquela empresa na janela da lista."""
    dados = lista_portaria(db, token, momento)
    if not dados:
        return False
    return any(i["freelancer_id"] == freelancer_id
               for i in dados["itens"])


# ------------------------------------------------------------ e-mail

class ClienteResend:
    """API do Resend via urllib (stdlib, zero dependências)."""

    def __init__(self, chave=None, remetente=None, transporte=None):
        self.chave = (chave if chave is not None
                      else os.environ.get("RESEND_API_KEY", "")).strip()
        self.remetente = (remetente
                          or os.environ.get("EMAIL_REMETENTE", "").strip()
                          or REMETENTE_PADRAO)
        self._transporte = transporte

    @property
    def configurado(self):
        return bool(self.chave)

    def enviar(self, para, assunto, texto, html):
        if not self.configurado:
            raise RuntimeError("e-mail não configurado")
        corpo = json.dumps({
            "from": self.remetente, "to": [para], "subject": assunto,
            "text": texto, "html": html}).encode()
        if self._transporte is not None:
            return self._transporte(corpo)
        req = urllib.request.Request(
            "https://api.resend.com/emails", data=corpo, method="POST",
            headers={"Authorization": f"Bearer {self.chave}",
                     "Content-Type": "application/json",
                     "User-Agent": "LayonWork/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode() or "{}")


def _cliente():
    return CLIENTE_EMAIL if CLIENTE_EMAIL is not None else ClienteResend()


_EVENTOS = {
    "confirmacao": ("✅ Liberar entrada", "foi confirmado e está "
                    "autorizado a entrar"),
    "cancelamento_confirmacao": ("⛔ Não liberar", "teve a confirmação "
                                 "cancelada — NÃO liberar a entrada"),
    "desistencia": ("⛔ Não liberar", "desistiu da diária — NÃO liberar "
                    "a entrada"),
    "diaria_cancelada": ("⛔ Diária cancelada", "estava confirmado numa "
                         "diária que foi cancelada — NÃO liberar a entrada"),
}


def _fmt_item(item):
    data = item["data"]
    return (f"{item['freelancer_nome']} — {item['funcao']} — "
            f"{data[8:10]}/{data[5:7]} às {item['inicio'][11:16]}")


def enviar_email_portaria(db, empresa_id, evento, itens, base=None):
    """Dispara o e-mail para a portaria (síncrono). Retorna o status:
    enviado | falhou | nao_configurado | sem_portaria. Nunca levanta:
    e-mail é aviso, não pode quebrar confirmação nenhuma. Auditoria
    registra só evento/status/quantidade — sem e-mail, token ou chave."""
    try:
        portaria = portaria_da_empresa(db, empresa_id)
        if not portaria or not portaria.get("email") or not itens:
            return "sem_portaria"
        cliente = _cliente()
        if not cliente.configurado:
            dom.auditar(db, empresa_id, "email_portaria",
                        f"{evento} nao_configurado qtd={len(itens)}")
            return "nao_configurado"
        empresa = dom.buscar_usuario(db, empresa_id)
        empresa_nome = empresa["nome"] if empresa else "Empresa"
        titulo, frase = _EVENTOS.get(evento, _EVENTOS["confirmacao"])
        link = link_portaria(portaria, base)
        linhas = "\n".join(f"- {_fmt_item(i)}" for i in itens)
        assunto = f"{titulo}: {itens[0]['freelancer_nome']} — {empresa_nome}"
        if len(itens) > 1:
            assunto = f"{titulo}: {len(itens)} freelancers — {empresa_nome}"
        texto = (f"Olá, {portaria['nome']}!\n\n"
                 f"Na {empresa_nome}, o(s) freelancer(es) abaixo {frase}:\n\n"
                 f"{linhas}\n\n"
                 + (f"Lista atualizada da portaria: {link}\n\n" if link else "")
                 + "— Layon Work")
        itens_html = "".join(
            f"<li><strong>{esc(i['freelancer_nome'])}</strong> — "
            f"{esc(i['funcao'])} — {i['data'][8:10]}/{i['data'][5:7]} "
            f"às {i['inicio'][11:16]}</li>" for i in itens)
        link_html = (f'<p><a href="{esc(link)}">Abrir a lista atualizada '
                     f"da portaria</a></p>") if link else ""
        html = (f"<p>Olá, {esc(portaria['nome'])}!</p>"
                f"<p>Na <strong>{esc(empresa_nome)}</strong>, o(s) "
                f"freelancer(es) abaixo {esc(frase)}:</p>"
                f"<ul>{itens_html}</ul>{link_html}<p>— Layon Work</p>")
        cliente.enviar(portaria["email"], assunto, texto, html)
        dom.auditar(db, empresa_id, "email_portaria",
                    f"{evento} enviado qtd={len(itens)}")
        return "enviado"
    except Exception:
        # Sem detalhe da exceção: pode conter e-mail/URL/chave.
        try:
            dom.auditar(db, empresa_id, "email_portaria",
                        f"{evento} falhou qtd={len(itens)}")
        except Exception:
            pass
        return "falhou"


def notificar_portaria(db, empresa_id, evento, itens):
    """Versão assíncrona usada pelos ganchos do domínio: a confirmação
    responde na hora e o e-mail vai em segundo plano."""
    if ENVIAR_SINCRONO:
        return enviar_email_portaria(db, empresa_id, evento, itens)
    threading.Thread(
        target=enviar_email_portaria,
        args=(db, empresa_id, evento, list(itens)),
        daemon=True).start()
    return "agendado"
