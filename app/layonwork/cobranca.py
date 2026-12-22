"""Cobrança da plataforma (versão com checkout Mercado Pago).

Modelo (decisão de João):
- Limite gratuito de teste: as primeiras 10 confirmações trabalhadas
  de cada empresa (cota configurável pelo admin) são R$ 0, lançadas
  no extrato como "teste gratuito"; a partir da 11ª, R$ 10 por
  freelancer confirmado que REALMENTE trabalhou (presença "presente"
  em lista fechada) — nunca por clique de confirmação nem por falta.
  Freelancer nunca paga nada.
- A cota é consumida na ordem em que as presenças são registradas
  (fechamento da lista/sincronização) após a ativação. Item já
  lançado NUNCA é reprecificado: mudar a cota (para mais ou menos)
  ou corrigir uma presença não transforma item cobrado em gratuito
  nem item gratuito em cobrado — a vaga liberada por uma correção
  vale para a próxima confirmação nova. Assim não há cobrança
  retroativa indevida nem crédito surpresa.
- Fatura semanal por empresa (segunda a domingo, pela data da diária),
  com extrato detalhado. Fecha no domingo; vence 3 dias depois
  (carência configurável pelo admin). Vencida além da carência, a
  empresa fica pausada para publicar novas diárias até quitar — o
  admin pode liberar uma fatura específica.
- Pagamento por Pix do Mercado Pago DENTRO do sistema, pela API de
  Orders (Checkout Transparente; a API de Payments foi descontinuada):
  a página da fatura cria uma order online no valor exato do saldo
  (QR code + copia e cola na própria página), com descrição
  personalizada. O webhook do tópico "Order (Mercado Pago)" — que
  João configura uma vez no painel da aplicação apontando para
  /webhooks/mercado-pago, pois a API de Orders não aceita
  notification_url na criação — baixa a fatura automaticamente (a
  order é sempre conferida na API; o corpo do webhook nunca é
  confiado sozinho) e o botão "já paguei / verificar" consulta o
  status como reserva. Status da order action_required/
  waiting_transfer = aguardando; processed/accredited = pago.
- João configura SOMENTE a variável MERCADO_PAGO_ACCESS_TOKEN (cola
  direto no Render). Sem token, o sistema funciona normal e a página
  da fatura avisa "cobrança ainda não ativada". O token nunca é
  logado, nunca aparece em erro, página ou auditoria.
- ISENÇÃO por empresa (decisão do admin geral, 2026-12-22): empresa
  marcada isenta não gera cobrança — confirmação trabalhada entra no
  extrato a R$ 0 como "isento", SEM consumir a cota de teste (a
  isenção tem prioridade sobre a cota), fatura semanal R$ 0 sem Pix e
  nunca pausa por fatura vencida enquanto isenta. Retirar a isenção
  vale só para itens novos: item isento já lançado fica R$ 0, sem
  retroativo. A empresa vê a isenção no próprio extrato; nada disso
  aparece em página pública/de vendas.
- Correção de presença pelo admin ajusta fatura aberta; em fatura já
  paga, gera crédito/ajuste registrado na fatura atual — nunca
  cobrança duplicada silenciosa. Pagamento parcial (valor mudou depois
  do Pix gerado) abate do saldo; excedente vira crédito.

Zero dependências: API do Mercado Pago via urllib da stdlib, com
timeout e erro tratado em português. Nos testes, o transporte HTTP é
mockado — nenhuma chamada real, nenhum token real.
"""
import json
import os
import re
import secrets
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from . import domain as dom

Erro = dom.Erro

PRECO_PADRAO_CENTAVOS = 1000          # R$ 10,00 por confirmação trabalhada
COTA_GRATUITA_PADRAO = 10             # confirmações de teste por empresa
CARENCIA_PADRAO_DIAS = 3              # dias após o fechamento (domingo)
PIX_VALIDADE_HORAS = 24
MP_API = "https://api.mercadopago.com"

_CHAVES = ("cobranca_ativa", "cobranca_preco_centavos",
           "cobranca_carencia_dias", "cobranca_ativada_em",
           "cobranca_cota_gratuita")


# ------------------------------------------------------------ configuração
def _config_bruta(db):
    linhas = db.query(
        "SELECT chave, valor FROM configuracao_sistema WHERE chave IN "
        "(?,?,?,?,?)", _CHAVES)
    return {l["chave"]: l["valor"] for l in linhas}


def _gravar_config(db, chave, valor, momento=None):
    momento = momento or dom.agora()
    db.execute(
        "INSERT INTO configuracao_sistema (chave, valor, atualizado_em) "
        "VALUES (?,?,?) ON CONFLICT(chave) DO UPDATE SET "
        "valor = excluded.valor, atualizado_em = excluded.atualizado_em",
        (chave, str(valor), dom.fmt_dt(momento)))


def configuracao(db):
    """Configuração da cobrança. Nasce DESLIGADA: o admin liga em
    /admin/cobranca depois de colar o access token no Render — assim
    nenhuma empresa é pausada antes de existir meio de pagar.
    Padrões: 10 confirmações gratuitas de teste por empresa, depois
    R$ 10 por confirmação trabalhada, carência de 3 dias."""
    bruta = _config_bruta(db)
    try:
        preco = int(bruta.get("cobranca_preco_centavos")
                    or PRECO_PADRAO_CENTAVOS)
    except ValueError:
        preco = PRECO_PADRAO_CENTAVOS
    try:
        carencia = int(bruta.get("cobranca_carencia_dias")
                       or CARENCIA_PADRAO_DIAS)
    except ValueError:
        carencia = CARENCIA_PADRAO_DIAS
    try:
        cota = int(bruta.get("cobranca_cota_gratuita")
                   if bruta.get("cobranca_cota_gratuita") is not None
                   else COTA_GRATUITA_PADRAO)
    except ValueError:
        cota = COTA_GRATUITA_PADRAO
    return {
        "ativa": bruta.get("cobranca_ativa", "0") == "1",
        "preco_centavos": max(preco, 0),
        "cota_gratuita": min(max(cota, 0), 10000),
        "carencia_dias": min(max(carencia, 0), 30),
        "ativada_em": bruta.get("cobranca_ativada_em"),
        "mercado_pago_configurado": bool(token_mercado_pago()),
    }


def salvar_configuracao(db, ativa, preco_centavos, carencia_dias,
                        momento=None, cota_gratuita=COTA_GRATUITA_PADRAO):
    """Admin liga/desliga e define preço/carência/cota gratuita.

    Ao (re)ligar, carimba ativada_em: presença fechada antes disso não
    entra em fatura (sem cobrança retroativa do período desligado).
    Preço e cota novos valem só para itens novos; item já lançado
    mantém o valor da época (gratuito continua gratuito, cobrado
    continua cobrado — sem reprecificação retroativa).
    """
    momento = momento or dom.agora()
    if preco_centavos < 0 or preco_centavos > 100_000:
        raise Erro("preço por confirmação inválido")
    if not 0 <= carencia_dias <= 30:
        raise Erro("carência precisa ser de 0 a 30 dias")
    if not 0 <= cota_gratuita <= 10000:
        raise Erro("cota gratuita precisa ser de 0 a 10000 confirmações")
    antes = configuracao(db)
    _gravar_config(db, "cobranca_ativa", "1" if ativa else "0", momento)
    _gravar_config(db, "cobranca_preco_centavos", preco_centavos, momento)
    _gravar_config(db, "cobranca_carencia_dias", carencia_dias, momento)
    _gravar_config(db, "cobranca_cota_gratuita", cota_gratuita, momento)
    if ativa and (not antes["ativa"] or not antes["ativada_em"]):
        # Microssegundos: presença fechada no mesmo segundo, mas antes
        # de religar, não entra (sem retroativo).
        _gravar_config(db, "cobranca_ativada_em",
                       momento.strftime("%Y-%m-%dT%H:%M:%S.%f"), momento)
    dom.auditar(db, "admin", "cobranca_configuracao",
                f"ativa={int(bool(ativa))} preco_centavos={preco_centavos} "
                f"carencia_dias={carencia_dias} "
                f"cota_gratuita={cota_gratuita}")
    return configuracao(db)


def _garantir_ativada_em(db, cfg, momento):
    """Primeira sincronização com a cobrança ativa carimba o início:
    presença fechada antes da versão com checkout não é cobrada."""
    if cfg["ativa"] and not cfg["ativada_em"]:
        carimbo = momento.strftime("%Y-%m-%dT%H:%M:%S.%f")
        _gravar_config(db, "cobranca_ativada_em", carimbo, momento)
        cfg = dict(cfg, ativada_em=carimbo)
    return cfg


def token_mercado_pago():
    """Só o access token, só do ambiente. Nunca logar este valor."""
    return os.environ.get("MERCADO_PAGO_ACCESS_TOKEN", "").strip()


def _cota_usada(db, empresa_id):
    """Confirmações gratuitas já consumidas pela empresa: item de
    teste cuja presença continua presente (correção para ausente
    libera a vaga da cota para a próxima confirmação nova)."""
    linha = db.query(
        "SELECT COUNT(*) AS n FROM itens_fatura i "
        "JOIN faturas f ON f.id = i.fatura_id "
        "JOIN presencas p ON p.id = i.presenca_id "
        "WHERE f.empresa_id = ? AND i.tipo = 'confirmacao' "
        "AND i.gratuito = 1 AND f.status != 'cancelada' "
        "AND p.status = 'presente'", (empresa_id,))[0]
    return int(linha["n"] or 0)


def empresa_isenta(db, empresa_id):
    """Empresa marcada isenta da taxa pelo admin geral?"""
    linhas = db.query(
        "SELECT isenta_cobranca FROM usuarios WHERE id = ? "
        "AND tipo = 'empresa'", (empresa_id,))
    return bool(linhas and linhas[0]["isenta_cobranca"])


def definir_isencao_admin(db, empresa_id, isenta, momento=None):
    """Admin geral marca/desmarca a isenção da taxa de uma empresa.

    Vale só para itens novos: item já lançado (isento ou cobrado)
    nunca é reprecificado — retirar a isenção não cobra retroativo e
    isentar não apaga fatura já gerada. Auditoria registra quem
    (admin) e quando; a empresa é avisada no sistema (transparência
    pra ela; nada em página pública/de vendas).
    """
    momento = momento or dom.agora()
    linhas = db.query(
        "SELECT id, nome, isenta_cobranca FROM usuarios WHERE id = ? "
        "AND tipo = 'empresa'", (empresa_id,))
    if not linhas:
        raise Erro("empresa não encontrada")
    empresa = linhas[0]
    isenta = bool(isenta)
    if bool(empresa["isenta_cobranca"]) == isenta:
        return empresa  # já estava assim: nada muda, sem ruído
    db.execute(
        "UPDATE usuarios SET isenta_cobranca = ?, isenta_cobranca_em = ? "
        "WHERE id = ?",
        (1 if isenta else 0, dom.fmt_dt(momento), empresa_id))
    dom.auditar(db, "admin",
                "cobranca_isencao_definida" if isenta
                else "cobranca_isencao_removida",
                f"empresa={empresa_id} isenta={int(isenta)}")
    if isenta:
        dom.notificar(
            db, empresa_id, "isencao_cobranca",
            "Sua empresa está isenta da taxa da plataforma",
            "A administração marcou sua empresa como isenta: as "
            "confirmações trabalhadas entram no extrato a R$ 0 como "
            "'isento', sem gerar fatura a pagar.")
    else:
        dom.notificar(
            db, empresa_id, "isencao_cobranca",
            "Isenção da taxa encerrada",
            "Sua empresa não está mais isenta da taxa da plataforma. "
            "Vale só para confirmações novas: o que já foi lançado "
            "como isento continua R$ 0.")
    return dict(empresa, isenta_cobranca=1 if isenta else 0)


def saldo_cota(db, empresa_id, cfg=None):
    """Saldo do teste gratuito da empresa: cota, usadas e restantes.
    Inclui a isenção (a empresa vê no extrato; item isento não
    consome cota)."""
    cfg = cfg or configuracao(db)
    usadas = _cota_usada(db, empresa_id)
    return {"cota": cfg["cota_gratuita"], "usadas": usadas,
            "restantes": max(cfg["cota_gratuita"] - usadas, 0),
            "isenta": empresa_isenta(db, empresa_id)}


def cotas_admin(db, cfg=None, limite=100):
    """Cota de teste usada por empresa, para a tela do admin."""
    cfg = cfg or configuracao(db)
    linhas = db.query(
        "SELECT u.id AS empresa_id, u.nome AS empresa_nome, "
        "u.isenta_cobranca, u.isenta_cobranca_em, "
        "COUNT(i.id) AS usadas FROM usuarios u "
        "LEFT JOIN faturas f ON f.empresa_id = u.id "
        "AND f.status != 'cancelada' "
        "LEFT JOIN itens_fatura i ON i.fatura_id = f.id "
        "AND i.tipo = 'confirmacao' AND i.gratuito = 1 "
        "AND EXISTS (SELECT 1 FROM presencas p WHERE p.id = i.presenca_id "
        "AND p.status = 'presente') "
        "WHERE u.tipo = 'empresa' "
        "GROUP BY u.id, u.nome, u.isenta_cobranca, u.isenta_cobranca_em "
        "ORDER BY usadas DESC, u.nome LIMIT ?", (limite,))
    return [dict(l, usadas=int(l["usadas"] or 0), cota=cfg["cota_gratuita"],
                 restantes=max(cfg["cota_gratuita"]
                               - int(l["usadas"] or 0), 0))
            for l in linhas]


# ------------------------------------------------------------------ semana
def semana_de(data_iso):
    """(segunda, domingo) da semana de uma data 'YYYY-MM-DD'."""
    dia = date.fromisoformat(data_iso[:10])
    segunda = dia - timedelta(days=dia.weekday())
    return segunda, segunda + timedelta(days=6)


def _vencimento(semana_fim, carencia_dias):
    return semana_fim + timedelta(days=carencia_dias)


# ----------------------------------------------------------------- faturas
def _fatura_aberta(db, empresa_id, semana_inicio, semana_fim, cfg, momento):
    linhas = db.query(
        "SELECT * FROM faturas WHERE empresa_id = ? AND semana_inicio = ? "
        "AND status = 'aberta' ORDER BY id LIMIT 1",
        (empresa_id, semana_inicio.isoformat()))
    if linhas:
        return linhas[0]
    venc = _vencimento(semana_fim, cfg["carencia_dias"])
    _, fid = db.execute(
        "INSERT INTO faturas (empresa_id, semana_inicio, semana_fim, "
        "vencimento, status, criado_em, atualizado_em) "
        "VALUES (?,?,?,?,'aberta',?,?)",
        (empresa_id, semana_inicio.isoformat(), semana_fim.isoformat(),
         venc.isoformat(), dom.fmt_dt(momento), dom.fmt_dt(momento)))
    return buscar_fatura(db, fid)


def buscar_fatura(db, fatura_id):
    linhas = db.query(
        "SELECT f.*, u.nome AS empresa_nome, u.email_cobranca, u.cpf "
        "AS empresa_cpf, " + "(SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 1) AS qtd_gratuitas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 0 AND i.isento = 0) AS qtd_cobradas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.isento = 1) AS qtd_isentas, "
        "f.id AS _id FROM faturas f JOIN usuarios u "
        "ON u.id = f.empresa_id WHERE f.id = ?", (fatura_id,))
    return linhas[0] if linhas else None


def fatura_da_empresa(db, empresa_id, fatura_id):
    fatura = buscar_fatura(db, fatura_id)
    if not fatura or fatura["empresa_id"] != empresa_id:
        raise Erro("fatura não encontrada")
    return fatura


def itens_da_fatura(db, fatura_id):
    return db.query(
        "SELECT * FROM itens_fatura WHERE fatura_id = ? "
        "ORDER BY data, id", (fatura_id,))


def _recalcular_fatura(db, fatura_id, momento):
    """Total/qtd a partir dos itens; saldo = total - pago.

    Saldo zerado com pagamento registrado fecha a fatura. Excedente
    (pagou mais do que o total depois de um ajuste) vira crédito na
    fatura da semana atual — registrado, nunca some em silêncio.
    """
    fatura = buscar_fatura(db, fatura_id)
    if not fatura:
        return None
    soma = db.query(
        "SELECT COALESCE(SUM(valor_centavos),0) AS total, "
        "SUM(CASE WHEN tipo = 'confirmacao' THEN 1 ELSE 0 END) AS qtd "
        "FROM itens_fatura WHERE fatura_id = ?", (fatura_id,))[0]
    total, qtd = int(soma["total"]), int(soma["qtd"] or 0)
    pago = int(fatura["valor_pago_centavos"] or 0)
    status, paga_em, forma = (fatura["status"], fatura["paga_em"],
                              fatura["forma_pagamento"])
    if status != "cancelada":
        if total - pago <= 0 and pago > 0:
            status = "paga"
            paga_em = paga_em or dom.fmt_dt(momento)
            forma = forma or ("credito" if total <= 0 else forma)
        # Total negativo sem pagamento = crédito a abater: a fatura
        # continua aberta para receber as próximas confirmações.
        elif status == "paga" and total - pago > 0:
            # Ajuste reabriu uma fatura paga: volta a dever o saldo.
            status, paga_em, forma = "aberta", None, None
    db.execute(
        "UPDATE faturas SET total_centavos = ?, qtd_itens = ?, "
        "status = ?, paga_em = ?, forma_pagamento = ?, atualizado_em = ? "
        "WHERE id = ?",
        (total, qtd, status, paga_em, forma, dom.fmt_dt(momento),
         fatura_id))
    if pago > total and total >= 0:
        excedente = pago - total
        db.execute(
            "UPDATE faturas SET valor_pago_centavos = ? WHERE id = ?",
            (total, fatura_id))
        _lancar_ajuste(db, fatura["empresa_id"], -excedente,
                       "Crédito de pagamento a maior da fatura "
                       f"#{fatura_id}", momento,
                       chave=f"excedente-fatura-{fatura_id}-{pago}")
    return buscar_fatura(db, fatura_id)


def _lancar_ajuste(db, empresa_id, valor_centavos, descricao, momento,
                   chave, presenca_id=None, diaria_id=None,
                   freelancer_id=None, data=None):
    """Item de ajuste (crédito negativo ou débito) na fatura aberta da
    semana atual. Idempotente pela chave."""
    cfg = configuracao(db)
    segunda, domingo = semana_de(momento.date().isoformat())
    fatura = _fatura_aberta(db, empresa_id, segunda, domingo, cfg, momento)
    tipo = "ajuste_credito" if valor_centavos < 0 else "ajuste_debito"
    afetadas, _ = db.execute(
        "INSERT OR IGNORE INTO itens_fatura (fatura_id, presenca_id, "
        "diaria_id, freelancer_id, data, descricao, valor_centavos, "
        "tipo, chave, criado_em) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (fatura["id"], presenca_id, diaria_id, freelancer_id,
         data or momento.date().isoformat(), descricao, valor_centavos,
         tipo, chave, dom.fmt_dt(momento)))
    if afetadas:
        _recalcular_fatura(db, fatura["id"], momento)
    return fatura


def _consolidar_creditos(db, empresa_id, momento):
    """Crédito parado em fatura antiga (total negativo) anda para a
    fatura da semana atual, para abater as próximas confirmações."""
    cfg = configuracao(db)
    segunda, _ = semana_de(momento.date().isoformat())
    antigas = db.query(
        "SELECT * FROM faturas WHERE empresa_id = ? AND status = 'aberta' "
        "AND total_centavos < 0 AND semana_inicio < ? ORDER BY id",
        (empresa_id, segunda.isoformat()))
    for antiga in antigas:
        itens = db.query(
            "SELECT * FROM itens_fatura WHERE fatura_id = ? AND "
            "valor_centavos < 0", (antiga["id"],))
        for item in itens:
            _lancar_ajuste(
                db, empresa_id, item["valor_centavos"],
                item["descricao"] + " (crédito transferido)", momento,
                chave=f"credito-transferido-{item['id']}",
                presenca_id=item["presenca_id"],
                diaria_id=item["diaria_id"],
                freelancer_id=item["freelancer_id"], data=item["data"])
            db.execute("DELETE FROM itens_fatura WHERE id = ?",
                       (item["id"],))
        _recalcular_fatura(db, antiga["id"], momento)
        db.execute(
            "UPDATE faturas SET status = 'cancelada', atualizado_em = ? "
            "WHERE id = ? AND total_centavos = 0",
            (dom.fmt_dt(momento), antiga["id"]))


# ------------------------------------------------- sincronização da presença
def sincronizar_presenca(db, presenca_id, momento=None,
                         ignorar_corte=False):
    """Espelha uma presença na fatura da empresa. Idempotente.

    - presente em lista fechada -> item na fatura da semana da diária
      (uma vez só, pela chave da presença): R$ 0 "teste gratuito"
      enquanto houver cota da empresa, senão R$ preço;
    - virou ausente com fatura aberta -> item sai e o total ajusta;
    - virou ausente com fatura paga -> crédito registrado na fatura
      atual;
    - voltou a presente depois do crédito -> o crédito é desfeito (ou,
      se o crédito já foi consumido numa fatura paga, novo débito).
    Cobrança desligada ou presença fechada antes da ativação: nada é
    lançado (sem retroativo).
    """
    momento = momento or dom.agora()
    cfg = _garantir_ativada_em(db, configuracao(db), momento)
    if not cfg["ativa"]:
        return None
    linhas = db.query(
        "SELECT p.id, p.diaria_id, p.freelancer_id, p.status, "
        "d.empresa_id, d.data, d.funcao, l.status AS lista_status, "
        "l.fechada_em, f.nome AS freelancer_nome, "
        "e.isenta_cobranca AS empresa_isenta FROM presencas p "
        "JOIN diarias d ON d.id = p.diaria_id "
        "JOIN usuarios e ON e.id = d.empresa_id "
        "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "JOIN usuarios f ON f.id = p.freelancer_id WHERE p.id = ?",
        (presenca_id,))
    if not linhas:
        return None
    p = linhas[0]
    if p["lista_status"] != "fechada":
        return None
    if (not ignorar_corte and cfg["ativada_em"]
            and (p["fechada_em"] or "") < cfg["ativada_em"][:19]):
        return None
    chave_item = f"presenca-{presenca_id}"
    item = db.query("SELECT * FROM itens_fatura WHERE chave = ?",
                    (chave_item,))
    item = item[0] if item else None
    if p["status"] == "presente":
        if item:
            # Já faturado: se havia crédito de correção, desfaz.
            _desfazer_credito_correcao(db, p, item, momento)
            return buscar_fatura(db, item["fatura_id"])
        segunda, domingo = semana_de(p["data"])
        fatura = _fatura_aberta(db, p["empresa_id"], segunda, domingo,
                                cfg, momento)
        # Isenção tem prioridade sobre a cota de teste: item isento
        # entra a R$ 0 e NÃO consome confirmação gratuita.
        isento = bool(p.get("empresa_isenta"))
        usadas = _cota_usada(db, p["empresa_id"])
        gratuito = not isento and usadas < cfg["cota_gratuita"]
        descricao = f"{p['funcao']} — {p['freelancer_nome']} trabalhou"
        if isento:
            descricao += " — isento"
        elif gratuito:
            descricao += (f" — teste gratuito "
                          f"({usadas + 1}/{cfg['cota_gratuita']})")
        db.execute(
            "INSERT OR IGNORE INTO itens_fatura (fatura_id, presenca_id, "
            "diaria_id, freelancer_id, data, descricao, valor_centavos, "
            "preco_centavos, gratuito, isento, tipo, chave, criado_em) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'confirmacao',?,?)",
            (fatura["id"], presenca_id, p["diaria_id"], p["freelancer_id"],
             p["data"], descricao,
             0 if (gratuito or isento) else cfg["preco_centavos"],
             cfg["preco_centavos"], 1 if gratuito else 0,
             1 if isento else 0,
             chave_item, dom.fmt_dt(momento)))
        return _recalcular_fatura(db, fatura["id"], momento)
    # ausente: falta nunca é cobrada
    if not item:
        return None
    fatura = buscar_fatura(db, item["fatura_id"])
    if fatura["status"] == "aberta" and not fatura["valor_pago_centavos"]:
        # Sai o item (cobrado ou gratuito): a vaga da cota, se era
        # teste, fica liberada para a próxima confirmação nova.
        db.execute("DELETE FROM itens_fatura WHERE id = ?", (item["id"],))
        return _recalcular_fatura(db, fatura["id"], momento)
    if not item["valor_centavos"]:
        # Teste gratuito em fatura já fechada/paga: nada a creditar;
        # a cota é liberada porque a presença não está mais presente
        # (e volta a consumir se a correção for desfeita).
        return fatura
    # Fatura paga (ou parcialmente paga): crédito registrado.
    _lancar_ajuste(
        db, p["empresa_id"], -item["valor_centavos"],
        f"Crédito — presença corrigida para ausente "
        f"({p['funcao']} — {p['freelancer_nome']})", momento,
        chave=f"credito-correcao-presenca-{presenca_id}",
        presenca_id=presenca_id, diaria_id=p["diaria_id"],
        freelancer_id=p["freelancer_id"], data=p["data"])
    return fatura


def _desfazer_credito_correcao(db, p, item, momento):
    chave = f"credito-correcao-presenca-{p['id']}"
    credito = db.query("SELECT * FROM itens_fatura WHERE chave = ?",
                       (chave,))
    if not credito:
        return
    credito = credito[0]
    if not credito["valor_centavos"]:
        db.execute("DELETE FROM itens_fatura WHERE id = ?",
                   (credito["id"],))
        return
    fatura_credito = buscar_fatura(db, credito["fatura_id"])
    if fatura_credito["status"] == "aberta":
        db.execute("DELETE FROM itens_fatura WHERE id = ?",
                   (credito["id"],))
        _recalcular_fatura(db, fatura_credito["id"], momento)
    else:
        # Crédito já consumido: a volta a presente gera novo débito.
        _lancar_ajuste(
            db, p["empresa_id"], item["valor_centavos"],
            f"Ajuste — presença corrigida de volta para presente "
            f"({p['funcao']} — {p['freelancer_nome']})", momento,
            chave=f"debito-correcao-presenca-{p['id']}-"
                  f"{dom.fmt_dt(momento)}",
            presenca_id=p["id"], diaria_id=p["diaria_id"],
            freelancer_id=p["freelancer_id"], data=p["data"])


def sincronizar_empresa(db, empresa_id, momento=None):
    """Backfill idempotente das presenças da empresa (página de faturas
    e publicação): cobre qualquer presença fechada ainda sem item."""
    momento = momento or dom.agora()
    cfg = _garantir_ativada_em(db, configuracao(db), momento)
    if not cfg["ativa"]:
        return
    _consolidar_creditos(db, empresa_id, momento)
    pendentes = db.query(
        "SELECT p.id FROM presencas p JOIN diarias d ON d.id = p.diaria_id "
        "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "WHERE d.empresa_id = ? AND l.status = 'fechada' "
        "AND l.fechada_em > ? AND p.status = 'presente' AND NOT EXISTS "
        "(SELECT 1 FROM itens_fatura i WHERE i.chave = "
        "'presenca-' || p.id) ORDER BY d.data, p.id LIMIT 200",
        (empresa_id, cfg["ativada_em"] or ""))
    for linha in pendentes:
        sincronizar_presenca(db, linha["id"], momento)


def sincronizar_diaria(db, diaria_id, momento=None):
    """Após fechar a lista: lança os presentes na fatura da semana."""
    momento = momento or dom.agora()
    cfg = _garantir_ativada_em(db, configuracao(db), momento)
    if not cfg["ativa"]:
        return None
    presencas = db.query(
        "SELECT id FROM presencas WHERE diaria_id = ? AND "
        "status = 'presente' ORDER BY id", (diaria_id,))
    fatura = None
    for linha in presencas:
        # Veio do fechamento agora, com a cobrança ativa: entra mesmo
        # se a ativação foi neste mesmo segundo.
        fatura = sincronizar_presenca(db, linha["id"], momento,
                                      ignorar_corte=True) or fatura
    if fatura:
        dom.notificar(
            db, fatura["empresa_id"], "fatura_atualizada",
            "Fatura da semana atualizada",
            f"Semana de {fatura['semana_inicio'][8:10]}/"
            f"{fatura['semana_inicio'][5:7]}: "
            f"{fatura['qtd_itens']} confirmação(ões) trabalhada(s) "
            f"({fatura.get('qtd_gratuitas', 0)} de teste gratuito, "
            f"{fatura.get('qtd_isentas', 0)} isenta(s), "
            f"{fatura.get('qtd_cobradas', 0)} cobrada(s)), "
            f"total R$ {fatura['total_centavos'] / 100:.2f}"
            + (f" (vencimento {fatura['vencimento'][8:10]}/"
               f"{fatura['vencimento'][5:7]})"
               if fatura["total_centavos"] > 0
               else " — nada a pagar nesta fatura")
            + ".".replace(".", ","),
            chave=f"fatura-{fatura['id']}-{fatura['total_centavos']}")
    return fatura


# ------------------------------------------------------------ pausa / atraso
def faturas_vencidas(db, empresa_id, momento=None):
    momento = momento or dom.agora()
    hoje = momento.date().isoformat()
    return db.query(
        "SELECT * FROM faturas WHERE empresa_id = ? AND status = 'aberta' "
        "AND total_centavos > valor_pago_centavos AND vencimento < ? "
        "ORDER BY vencimento, id", (empresa_id, hoje))


def empresa_pausada(db, empresa_id, momento=None, cfg=None):
    """Fatura vencida além da carência e não liberada pelo admin.

    `cfg` opcional: quem já leu a configuração nesta requisição passa
    adiante e evita reler a mesma config do banco (roundtrip a menos,
    mesmo retrato). Sem cfg, lê na hora — nada é cacheado entre
    requisições, saldo/fatura continuam sempre frescos do banco.
    """
    momento = momento or dom.agora()
    if not (cfg or configuracao(db))["ativa"]:
        return []
    sincronizar_empresa(db, empresa_id, momento)
    if empresa_isenta(db, empresa_id):
        # Isenta nunca pausa por fatura vencida (fatura antiga de
        # antes da isenção continua registrada, sem travar a empresa).
        return []
    vencidas = faturas_vencidas(db, empresa_id, momento)
    if not vencidas:
        return []
    liberadas = {l["fatura_id"] for l in db.query(
        "SELECT fatura_id FROM cobranca_liberacoes WHERE empresa_id = ?",
        (empresa_id,))}
    return [f for f in vencidas if f["id"] not in liberadas]


def garantir_empresa_pode_publicar(db, empresa_id, momento=None):
    vencidas = empresa_pausada(db, empresa_id, momento)
    if vencidas:
        f = vencidas[0]
        saldo = f["total_centavos"] - f["valor_pago_centavos"]
        saldo_txt = f"{saldo / 100:.2f}".replace(".", ",")
        raise Erro(
            "publicação pausada por fatura vencida: semana de "
            f"{f['semana_inicio'][8:10]}/{f['semana_inicio'][5:7]} com "
            f"saldo de R$ {saldo_txt} (venceu em "
            f"{f['vencimento'][8:10]}/{f['vencimento'][5:7]}). "
            "Quite em Minhas faturas para voltar a publicar.")
    return True


def liberar_empresa_admin(db, empresa_id, momento=None):
    """Admin libera a publicação apesar da(s) fatura(s) vencida(s)
    atual(is). Fatura nova que vencer depois pausa de novo."""
    momento = momento or dom.agora()
    vencidas = faturas_vencidas(db, empresa_id, momento)
    for f in vencidas:
        db.execute(
            "INSERT OR IGNORE INTO cobranca_liberacoes (empresa_id, "
            "fatura_id, liberado_em, liberado_por) VALUES (?,?,?,'admin')",
            (empresa_id, f["id"], dom.fmt_dt(momento)))
    dom.auditar(db, "admin", "cobranca_liberar_empresa",
                f"empresa={empresa_id} faturas={len(vencidas)}")
    return len(vencidas)


# ---------------------------------------------------------------- listagens
def _anotar(fatura, momento):
    hoje = momento.date().isoformat()
    saldo = fatura["total_centavos"] - fatura["valor_pago_centavos"]
    fatura = dict(fatura)
    fatura["saldo_centavos"] = saldo
    if fatura["status"] == "paga":
        fatura["estado"] = "paga"
    elif fatura["status"] == "cancelada":
        fatura["estado"] = "cancelada"
    elif saldo <= 0:
        fatura["estado"] = "sem_saldo"
    elif fatura["vencimento"] < hoje:
        fatura["estado"] = "vencida"
    elif fatura["semana_fim"] >= hoje:
        fatura["estado"] = "semana_atual"
    else:
        fatura["estado"] = "aguardando_vencimento"
    return fatura


def faturas_da_empresa(db, empresa_id, momento=None):
    momento = momento or dom.agora()
    sincronizar_empresa(db, empresa_id, momento)
    linhas = db.query(
        "SELECT f.*, u.nome AS empresa_nome, " + "(SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 1) AS qtd_gratuitas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 0 AND i.isento = 0) AS qtd_cobradas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.isento = 1) AS qtd_isentas, "
        "f.id AS _id FROM faturas f "
        "JOIN usuarios u ON u.id = f.empresa_id WHERE f.empresa_id = ? "
        "ORDER BY f.semana_inicio DESC, f.id DESC LIMIT 60", (empresa_id,))
    return [_anotar(f, momento) for f in linhas]


def detalhe_fatura(db, empresa_id, fatura_id, momento=None):
    momento = momento or dom.agora()
    sincronizar_empresa(db, empresa_id, momento)
    fatura = _anotar(fatura_da_empresa(db, empresa_id, fatura_id), momento)
    fatura["itens"] = itens_da_fatura(db, fatura_id)
    fatura["pix"] = pix_vigente(db, fatura_id, momento)
    return fatura


def faturas_admin(db, momento=None, limite=100):
    momento = momento or dom.agora()
    linhas = db.query(
        "SELECT f.*, u.nome AS empresa_nome, " + "(SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 1) AS qtd_gratuitas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.gratuito = 0 AND i.isento = 0) AS qtd_cobradas, (SELECT COUNT(*) FROM itens_fatura i WHERE i.fatura_id = f.id AND i.tipo = 'confirmacao' AND i.isento = 1) AS qtd_isentas, "
        "f.id AS _id FROM faturas f "
        "JOIN usuarios u ON u.id = f.empresa_id "
        "ORDER BY f.semana_inicio DESC, f.id DESC LIMIT ?", (limite,))
    return [_anotar(f, momento) for f in linhas]


def resumo_receita(db, momento=None):
    """Receita da plataforma para a dashboard do admin."""
    momento = momento or dom.agora()
    hoje = momento.date().isoformat()
    linha = db.query(
        "SELECT COALESCE(SUM(CASE WHEN status != 'cancelada' "
        "THEN total_centavos ELSE 0 END),0) AS faturado, "
        "COALESCE(SUM(valor_pago_centavos),0) AS recebido, "
        "COALESCE(SUM(CASE WHEN status = 'aberta' "
        "THEN total_centavos - valor_pago_centavos ELSE 0 END),0) "
        "AS em_aberto, "
        "COALESCE(SUM(CASE WHEN status = 'aberta' AND vencimento < ? "
        "THEN total_centavos - valor_pago_centavos ELSE 0 END),0) "
        "AS atrasado, "
        "SUM(CASE WHEN status = 'aberta' AND vencimento < ? "
        "AND total_centavos > valor_pago_centavos THEN 1 ELSE 0 END) "
        "AS faturas_atrasadas, "
        "SUM(CASE WHEN status = 'paga' THEN 1 ELSE 0 END) AS pagas "
        "FROM faturas", (hoje, hoje))[0]
    return {k: int(v or 0) for k, v in linha.items()}


def marcar_fatura_paga_admin(db, fatura_id, momento=None):
    """Baixa manual (Pix direto fora do sistema, acordo etc.)."""
    momento = momento or dom.agora()
    fatura = buscar_fatura(db, fatura_id)
    if not fatura:
        raise Erro("fatura não encontrada")
    if fatura["status"] == "paga":
        raise Erro("esta fatura já está paga")
    if fatura["total_centavos"] - fatura["valor_pago_centavos"] <= 0:
        raise Erro("esta fatura não tem saldo a pagar "
                   "(teste gratuito ou crédito)")
    db.execute(
        "UPDATE faturas SET valor_pago_centavos = total_centavos, "
        "status = 'paga', paga_em = ?, forma_pagamento = 'manual', "
        "atualizado_em = ? WHERE id = ?",
        (dom.fmt_dt(momento), dom.fmt_dt(momento), fatura_id))
    dom.auditar(db, "admin", "cobranca_fatura_paga_manual",
                f"fatura={fatura_id} empresa={fatura['empresa_id']} "
                f"total_centavos={fatura['total_centavos']}")
    dom.notificar(db, fatura["empresa_id"], "fatura_paga",
                  "Fatura baixada",
                  "Sua fatura da semana de "
                  f"{fatura['semana_inicio'][8:10]}/"
                  f"{fatura['semana_inicio'][5:7]} foi marcada como paga. "
                  "Obrigado!")
    return buscar_fatura(db, fatura_id)


# ------------------------------------------------------------- Mercado Pago
class MercadoPago:
    """Cliente mínimo da API de pagamentos (Pix) do Mercado Pago.

    transporte injetável para testes: função
    (metodo, url, cabecalhos, corpo_dict) -> (status_http, json_dict).
    Erros viram Erro em português, sem ecoar token nem corpo da API.
    """

    def __init__(self, token=None, transporte=None):
        self._token = token if token is not None else token_mercado_pago()
        self._transporte = transporte or self._transporte_http

    @property
    def configurado(self):
        return bool(self._token)

    def _transporte_http(self, metodo, url, cabecalhos, corpo):
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(url, data=dados, method=metodo,
                                     headers=cabecalhos)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode() or "{}")
            except Exception:
                return e.code, {}
        except Exception:
            raise Erro("não consegui falar com o Mercado Pago agora — "
                       "tente de novo em instantes") from None

    def _chamar(self, metodo, caminho, corpo=None, idempotencia=None):
        if not self.configurado:
            raise Erro("cobrança ainda não ativada — o access token do "
                       "Mercado Pago ainda não foi configurado")
        cabecalhos = {"Authorization": "Bearer " + self._token,
                      "Content-Type": "application/json"}
        if idempotencia:
            cabecalhos["X-Idempotency-Key"] = idempotencia
        status, dados = self._transporte(metodo, MP_API + caminho,
                                         cabecalhos, corpo)
        if status >= 400 or not isinstance(dados, dict):
            if status in (401, 403):
                raise Erro("o Mercado Pago recusou o acesso — confira se "
                           "o access token configurado está correto")
            raise Erro("o Mercado Pago não aceitou a operação agora — "
                       "tente de novo em instantes")
        return dados

    @staticmethod
    def _status_interno(dados, pagamento):
        """Traduz status da order (API de Orders) p/ o vocabulário local."""
        status = (pagamento.get("status") or dados.get("status") or "")
        detalhe = (pagamento.get("status_detail")
                   or dados.get("status_detail") or "")
        if status == "processed" or detalhe == "accredited":
            return "approved"
        if status in ("action_required", "processing", "in_process",
                      "pending", "created"):
            return "pending"
        return status or "pending"

    @staticmethod
    def _pagamento_da_order(dados):
        pagamentos = ((dados.get("transactions") or {})
                      .get("payments") or [])
        return pagamentos[0] if pagamentos else {}

    def criar_pix(self, fatura, empresa, email, base_url=None,
                  momento=None):
        """Cria a order Pix (API de Orders) no valor exato do saldo.

        base_url é mantido por compatibilidade, mas não vai no corpo:
        a API de Orders não aceita notification_url na criação — o
        webhook do tópico Order é configurado no painel da aplicação.
        """
        momento = momento or dom.agora()
        saldo = fatura["total_centavos"] - fatura["valor_pago_centavos"]
        expira = momento + timedelta(hours=PIX_VALIDADE_HORAS)
        descricao = (
            f"Layon Work — fatura semana "
            f"{fatura['semana_inicio'][8:10]}/{fatura['semana_inicio'][5:7]}"
            f" a {fatura['semana_fim'][8:10]}/{fatura['semana_fim'][5:7]}"
            f" — {empresa['nome']} — "
            f"{fatura.get('qtd_cobradas', fatura['qtd_itens'])} "
            f"confirmação(ões) cobrada(s)")[:255]
        valor = f"{saldo / 100:.2f}"
        pagador = {"email": email}
        cpf = re.sub(r"\D", "", empresa.get("cpf") or "")
        if len(cpf) == 11:
            pagador["identification"] = {"type": "CPF", "number": cpf}
        corpo = {
            "type": "online",
            "processing_mode": "automatic",
            "total_amount": valor,
            "external_reference": f"layonwork-fatura-{fatura['id']}",
            "description": descricao,
            "transactions": {"payments": [{
                "amount": valor,
                "payment_method": {"id": "pix", "type": "bank_transfer"},
                # ISO 8601 duration; Pix aceita de 30 min a 30 dias.
                "expiration_time": f"PT{PIX_VALIDADE_HORAS}H",
            }]},
            "payer": pagador,
        }
        dados = self._chamar("POST", "/v1/orders", corpo,
                             idempotencia=secrets.token_hex(16))
        pagamento = self._pagamento_da_order(dados)
        metodo = pagamento.get("payment_method") or {}
        return {
            # Guardamos o id da ORDER (ORD...): é ele que o webhook do
            # tópico Order entrega e que o GET /v1/orders/{id} consulta.
            "mp_payment_id": str(dados.get("id") or ""),
            "status": self._status_interno(dados, pagamento),
            "qr_code": metodo.get("qr_code") or "",
            "qr_code_base64": metodo.get("qr_code_base64") or "",
            "valor_centavos": saldo,
            "expira_em": dom.fmt_dt(expira),
            "descricao": descricao,
        }

    def consultar_pagamento(self, mp_payment_id):
        """Consulta a order na API de Orders e traduz o status."""
        dados = self._chamar("GET", f"/v1/orders/{mp_payment_id}")
        pagamento = self._pagamento_da_order(dados)
        bruto = (pagamento.get("paid_amount")
                 or dados.get("total_paid_amount")
                 or pagamento.get("amount")
                 or dados.get("total_amount") or 0)
        return {
            "mp_payment_id": str(dados.get("id") or mp_payment_id),
            "status": self._status_interno(dados, pagamento),
            "valor_centavos": int(round(float(bruto) * 100)),
            "external_reference": dados.get("external_reference") or "",
        }


def pix_vigente(db, fatura_id, momento=None):
    momento = momento or dom.agora()
    linhas = db.query(
        "SELECT * FROM cobrancas_pix WHERE fatura_id = ? AND "
        "status IN ('pending','in_process') AND expira_em > ? "
        "ORDER BY id DESC LIMIT 1", (fatura_id, dom.fmt_dt(momento)))
    return linhas[0] if linhas else None


def gerar_pix_fatura(db, empresa_id, fatura_id, email=None, base_url=None,
                     cliente=None, momento=None):
    """Gera (ou reaproveita) o Pix do saldo exato da fatura."""
    momento = momento or dom.agora()
    fatura = fatura_da_empresa(db, empresa_id, fatura_id)
    if fatura["status"] == "paga":
        raise Erro("esta fatura já está paga — nada a cobrar")
    saldo = fatura["total_centavos"] - fatura["valor_pago_centavos"]
    if saldo <= 0:
        raise Erro("esta fatura não tem saldo a pagar")
    cliente = cliente or MercadoPago()
    if not cliente.configurado:
        raise Erro("cobrança ainda não ativada — o pagamento por Pix "
                   "ainda não foi ligado pela administração")
    vigente = pix_vigente(db, fatura_id, momento)
    if vigente and vigente["valor_centavos"] == saldo:
        return vigente
    empresa = dom.buscar_usuario(db, empresa_id)
    email = (email or "").strip().lower() or (empresa.get("email_cobranca")
                                              or "")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise Erro("informe um e-mail válido para gerar o Pix "
                   "(o Mercado Pago pede o e-mail do pagador)")
    if email != (empresa.get("email_cobranca") or ""):
        db.execute("UPDATE usuarios SET email_cobranca = ? WHERE id = ?",
                   (email, empresa_id))
        empresa = dict(empresa, email_cobranca=email)
    empresa = dict(empresa, cpf=fatura.get("empresa_cpf"))
    pix = cliente.criar_pix(fatura, empresa, email, base_url, momento)
    if not pix["mp_payment_id"] or not pix["qr_code"]:
        raise Erro("o Mercado Pago não devolveu o Pix — tente de novo")
    db.execute(
        "INSERT INTO cobrancas_pix (fatura_id, mp_payment_id, status, "
        "qr_code, qr_code_base64, valor_centavos, expira_em, criado_em, "
        "atualizado_em) VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(mp_payment_id) DO UPDATE SET status = excluded.status, "
        "qr_code = excluded.qr_code, "
        "qr_code_base64 = excluded.qr_code_base64, "
        "atualizado_em = excluded.atualizado_em",
        (fatura_id, pix["mp_payment_id"], pix["status"], pix["qr_code"],
         pix["qr_code_base64"], pix["valor_centavos"], pix["expira_em"],
         dom.fmt_dt(momento), dom.fmt_dt(momento)))
    dom.auditar(db, empresa_id, "cobranca_pix_gerado",
                f"fatura={fatura_id} valor_centavos={saldo}")
    return pix_vigente(db, fatura_id, momento) or pix


def _baixar_pagamento(db, fatura, pagamento, momento):
    """Baixa idempotente de um pagamento aprovado do Mercado Pago."""
    mp_id = pagamento["mp_payment_id"]
    ja = db.query(
        "SELECT * FROM cobrancas_pix WHERE mp_payment_id = ? AND "
        "status = 'approved'", (mp_id,))
    if ja:
        return buscar_fatura(db, fatura["id"])
    db.execute(
        "UPDATE cobrancas_pix SET status = 'approved', atualizado_em = ? "
        "WHERE mp_payment_id = ?", (dom.fmt_dt(momento), mp_id))
    db.execute(
        "UPDATE faturas SET valor_pago_centavos = valor_pago_centavos + ?, "
        "forma_pagamento = 'mercado_pago', atualizado_em = ? WHERE id = ?",
        (pagamento["valor_centavos"], dom.fmt_dt(momento), fatura["id"]))
    fatura = _recalcular_fatura(db, fatura["id"], momento)
    dom.auditar(db, "mercado_pago", "cobranca_fatura_paga_pix",
                f"fatura={fatura['id']} empresa={fatura['empresa_id']} "
                f"valor_centavos={pagamento['valor_centavos']}")
    if fatura["status"] == "paga":
        dom.notificar(db, fatura["empresa_id"], "fatura_paga",
                      "Fatura paga ✓",
                      "Recebemos o Pix da fatura da semana de "
                      f"{fatura['semana_inicio'][8:10]}/"
                      f"{fatura['semana_inicio'][5:7]}. Obrigado! "
                      "Sua publicação está liberada.")
    return fatura


def verificar_pagamento(db, empresa_id, fatura_id, cliente=None,
                        momento=None):
    """Botão 'já paguei / verificar': consulta a API e baixa se aprovou."""
    momento = momento or dom.agora()
    fatura = fatura_da_empresa(db, empresa_id, fatura_id)
    if fatura["status"] == "paga":
        return fatura
    cliente = cliente or MercadoPago()
    if not cliente.configurado:
        raise Erro("cobrança ainda não ativada — o pagamento por Pix "
                   "ainda não foi ligado pela administração")
    cobrancas = db.query(
        "SELECT * FROM cobrancas_pix WHERE fatura_id = ? AND "
        "status != 'approved' ORDER BY id DESC LIMIT 5", (fatura_id,))
    if not cobrancas:
        raise Erro("nenhum Pix gerado para esta fatura ainda — "
                   "gere o Pix primeiro")
    for cobranca in cobrancas:
        pagamento = cliente.consultar_pagamento(cobranca["mp_payment_id"])
        if pagamento["status"] == "approved":
            return _baixar_pagamento(db, fatura, pagamento, momento)
        db.execute(
            "UPDATE cobrancas_pix SET status = ?, atualizado_em = ? "
            "WHERE id = ?",
            (pagamento["status"] or cobranca["status"],
             dom.fmt_dt(momento), cobranca["id"]))
    raise Erro("o Pix ainda não foi confirmado pelo Mercado Pago — "
               "se você acabou de pagar, aguarde alguns instantes e "
               "verifique de novo")


def processar_webhook(db, corpo, query=None, cliente=None, momento=None):
    """Webhook do Mercado Pago: extrai o id, CONFERE na API e baixa.

    Nunca confia no corpo: só baixa se a API disser paga
    (processed/accredited) e a
    referência externa apontar para uma fatura nossa. Retorna True se
    algo foi baixado. Notificação estranha é ignorada em silêncio
    (resposta 200 para o Mercado Pago não repetir à toa).
    """
    momento = momento or dom.agora()
    corpo = corpo if isinstance(corpo, dict) else {}
    dados = corpo.get("data") if isinstance(corpo.get("data"), dict) else {}
    mp_id = str(dados.get("id") or corpo.get("id") or "")
    if not mp_id and query:
        mp_id = str((query.get("data.id") or query.get("id") or [""])[0])
    tipo = corpo.get("type") or corpo.get("topic") or ""
    if query and not tipo:
        tipo = (query.get("type") or query.get("topic") or [""])[0]
    if not mp_id or (tipo and tipo not in ("order", "orders")):
        return False
    cliente = cliente or MercadoPago()
    if not cliente.configurado:
        return False
    try:
        pagamento = cliente.consultar_pagamento(mp_id)
    except Erro:
        return False
    if pagamento["status"] != "approved":
        db.execute(
            "UPDATE cobrancas_pix SET status = ?, atualizado_em = ? "
            "WHERE mp_payment_id = ?",
            (pagamento["status"], dom.fmt_dt(momento), mp_id))
        return False
    m = re.match(r"^layonwork-fatura-(\d+)$",
                 pagamento["external_reference"] or "")
    fatura = buscar_fatura(db, int(m.group(1))) if m else None
    if not fatura:
        cobranca = db.query(
            "SELECT fatura_id FROM cobrancas_pix WHERE mp_payment_id = ?",
            (mp_id,))
        fatura = buscar_fatura(db, cobranca[0]["fatura_id"]) if cobranca \
            else None
    if not fatura:
        return False
    _baixar_pagamento(db, fatura, pagamento, momento)
    return True
