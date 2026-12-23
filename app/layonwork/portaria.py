"""Portaria da empresa: sublink exclusivo, sem e-mail.

Decisão do João (2026-12-22 23:26): nada de disparo por e-mail. Cada
empresa cadastra a portaria dela (nome do portão) e ganha um sublink
exclusivo /portaria/<token>; o administrador da empresa (quem lança
as vagas) copia esse sublink e envia para a portaria. Quem tem o link
vê só os freelancers CONFIRMADOS daquela empresa (hoje e próximas
horas) — as confirmações aparecem lá automaticamente — para conferir
e liberar a entrada. Sem login, sem CPF, sem telefone, sem chave Pix.
O link é revogável/regenerável pela empresa. A coluna `email` da
tabela segue no banco (dados antigos intactos), sem uso.
"""
import os
import secrets
from datetime import timedelta

from . import domain as dom

BASE_URL_PADRAO = "https://layon-work-checkout.onrender.com"


def base_url():
    return (os.environ.get("LAYONWORK_BASE_URL", "").strip()
            or BASE_URL_PADRAO).rstrip("/")


# ------------------------------------------------------------- cadastro

def portaria_da_empresa(db, empresa_id):
    linhas = db.query(
        "SELECT * FROM portarias WHERE empresa_id = ?", (empresa_id,))
    return linhas[0] if linhas else None


def salvar_portaria(db, empresa_id, nome):
    """Empresa cadastra/atualiza a portaria (só o nome do portão). Na
    primeira vez o sistema gera o sublink exclusivo; atualizar o nome
    NÃO troca o link. A coluna `email` antiga não é tocada."""
    nome = (nome or "").strip() or "Portaria"
    if len(nome) > 80:
        raise dom.Erro("nome da portaria muito longo")
    atual = portaria_da_empresa(db, empresa_id)
    agora_txt = dom.fmt_dt(dom.agora())
    if atual is None:
        db.execute(
            "INSERT INTO portarias (empresa_id, nome, token, ativo, "
            "criado_em, atualizado_em) VALUES (?,?,?,1,?,?)",
            (empresa_id, nome, secrets.token_urlsafe(32),
             agora_txt, agora_txt))
        dom.auditar(db, empresa_id, "portaria_cadastrada")
    else:
        # Se estava revogada, salvar de novo reativa com link novo
        # (o link antigo nunca volta a valer).
        token = atual["token"] if atual["ativo"] and atual["token"] \
            else secrets.token_urlsafe(32)
        db.execute(
            "UPDATE portarias SET nome = ?, token = ?, "
            "ativo = 1, atualizado_em = ? WHERE empresa_id = ?",
            (nome, token, agora_txt, empresa_id))
        dom.auditar(db, empresa_id, "portaria_atualizada")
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
