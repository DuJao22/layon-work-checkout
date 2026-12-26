"""Regras de negócio do Layon Work (etapa 1).

Princípios:
- A fase de liberação de uma diária é avaliada no backend, a cada requisição,
  comparando o relógio do servidor (America/Sao_Paulo) com os horários da
  diária. Sem cron: o Render free pode hibernar que nada atrasa.
- EU VOU é interesse, não confirmação. Interessados podem passar do número
  de vagas; o que fecha a diária é o total de confirmados lotar.
- Confirmação usa UPDATE condicional atômico: duas confirmações simultâneas
  nunca passam do limite de vagas.
- Isolamento multiempresa: toda leitura/escrita de empresa filtra por
  empresa_id; freelancer só enxerga o que a fase permite.
"""
import ast
import base64
import hashlib
import hmac
import re
import secrets
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
SESSAO_DIAS = 30


class Erro(Exception):
    """Erro de regra de negócio, com mensagem pronta para o usuário."""


def agora():
    return datetime.now(FUSO).replace(tzinfo=None)


def fmt_dt(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_dt(texto):
    """Aceita 'YYYY-MM-DDTHH:MM' ou com segundos. Retorna datetime naive (SP)."""
    if not texto:
        return None
    texto = texto.strip().replace(" ", "T")
    for formato in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(texto, formato)
        except ValueError:
            continue
    raise Erro(f"data/hora inválida: {texto}")


def normalizar_telefone(tel):
    digitos = re.sub(r"\D", "", tel or "")
    if digitos.startswith("55") and len(digitos) >= 12:
        digitos = digitos[2:]
    return digitos


def telefone_valido(tel):
    return 10 <= len(normalizar_telefone(tel)) <= 11


def normalizar_cpf(cpf):
    """Só os dígitos: aceita com ou sem máscara (000.000.000-00)."""
    return re.sub(r"\D", "", cpf or "")


def cpf_valido(cpf):
    """Validação matemática dos dois dígitos verificadores (fórmula oficial).

    Prova apenas que o número é bem formado — não prova que o CPF existe na
    Receita nem que pertence a quem cadastrou (isso exigiria consulta paga
    ao Serpro, fora do escopo gratuito).
    """
    digitos = normalizar_cpf(cpf)
    if len(digitos) != 11 or len(set(digitos)) == 1:
        return False
    numeros = [int(c) for c in digitos]
    for pos in (9, 10):
        soma = sum(numeros[i] * (pos + 1 - i) for i in range(pos))
        resto = (soma * 10) % 11
        if (0 if resto == 10 else resto) != numeros[pos]:
            return False
    return True


def mascarar_cpf(cpf):
    """Exibição segura: 123.***.***-45. Nunca mostrar o CPF completo."""
    digitos = normalizar_cpf(cpf)
    if len(digitos) != 11:
        return "não informado"
    return f"{digitos[:3]}.***.***-{digitos[9:]}"


# --------------------------------------------------------- chave Pix
# O freelancer cadastra a chave Pix dele para a empresa pagar a diária
# direto na conta dele. Regra do João: a conta que recebe tem que ser
# do mesmo CPF do cadastro — o freelancer declara isso ao salvar e,
# se a chave for do tipo CPF, ela precisa ser o próprio CPF cadastrado.
# Tipos aceitos: CPF, e-mail, telefone e aleatória (UUID). O tipo é
# escolhido no formulário porque CPF e telefone têm o mesmo tamanho
# (11 dígitos) e só quem cadastra sabe qual é qual.

TIPOS_CHAVE_PIX = ("cpf", "email", "telefone", "aleatoria")
ROTULOS_CHAVE_PIX = {"cpf": "CPF", "email": "e-mail",
                     "telefone": "telefone", "aleatoria": "aleatória"}
_RE_EMAIL_PIX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
_RE_UUID_PIX = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _detectar_tipo_chave_pix(texto):
    """Tipo provável quando o formulário não informa (uso interno/teste)."""
    if "@" in texto:
        return "email"
    if _RE_UUID_PIX.match(texto):
        return "aleatoria"
    if texto.startswith("+"):
        return "telefone"
    digitos = re.sub(r"\D", "", texto)
    if len(digitos) == 11 and cpf_valido(digitos):
        return "cpf"
    if len(digitos) in (10, 11, 12, 13):
        return "telefone"
    return None


def validar_chave_pix(chave, cpf_cadastro, tipo=None):
    """Valida e normaliza a chave Pix. Retorna (chave_normalizada, tipo).

    - CPF: precisa ser CPF válido E igual ao CPF do cadastro.
    - E-mail: formato de e-mail, guardado em minúsculas.
    - Telefone: DDD + número (com ou sem +55), guardado como
      +55DDDnumero, que é o formato que o banco aceita ao colar.
    - Aleatória: UUID, guardado em minúsculas.
    """
    texto = (chave or "").strip()
    if not texto:
        raise Erro("informe sua chave Pix — é nela que a empresa deposita "
                   "o pagamento da diária")
    tipo = (tipo or "").strip().lower() or _detectar_tipo_chave_pix(texto)
    if tipo not in TIPOS_CHAVE_PIX:
        raise Erro("chave Pix inválida — use CPF, e-mail, telefone ou "
                   "chave aleatória")
    if tipo == "cpf":
        digitos = normalizar_cpf(texto)
        if not cpf_valido(digitos):
            raise Erro("chave Pix CPF inválida — confira os números")
        if not normalizar_cpf(cpf_cadastro):
            raise Erro("sua conta antiga não tem CPF cadastrado — use "
                       "chave Pix de e-mail, telefone ou aleatória")
        if digitos != normalizar_cpf(cpf_cadastro):
            raise Erro("a chave Pix CPF precisa ser o mesmo CPF do seu "
                       "cadastro — a conta que recebe a diária tem que "
                       "estar no seu CPF")
        return digitos, "cpf"
    if tipo == "email":
        email = texto.lower()
        if len(email) > 77 or not _RE_EMAIL_PIX.match(email):
            raise Erro("chave Pix e-mail inválida — confira o e-mail")
        return email, "email"
    if tipo == "aleatoria":
        if not _RE_UUID_PIX.match(texto):
            raise Erro("chave Pix aleatória inválida — ela tem o formato "
                       "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx")
        return texto.lower(), "aleatoria"
    # telefone
    digitos = re.sub(r"\D", "", texto)
    if digitos.startswith("55") and len(digitos) in (12, 13):
        digitos = digitos[2:]
    if len(digitos) not in (10, 11) or len(set(digitos)) == 1:
        raise Erro("chave Pix telefone inválida — use DDD + número")
    ddd = int(digitos[:2])
    if ddd < 11 or digitos[2] == "0":
        raise Erro("chave Pix telefone inválida — confira o DDD e o número")
    if len(digitos) == 11 and digitos[2] != "9":
        raise Erro("chave Pix telefone inválida — celular tem 9 depois "
                   "do DDD")
    if len(digitos) == 10 and digitos[2] not in "2345":
        raise Erro("chave Pix telefone inválida — confira o número")
    return "+55" + digitos, "telefone"


def _declaracao_pix_ok(declaracao):
    return declaracao in (1, True, "1", "on", "sim", "true")


def _exigir_chave_pix(chave, tipo, declaracao, cpf_cadastro):
    """Chave + declaração obrigatórias. Retorna (chave, tipo) validados."""
    normalizada, tipo_ok = validar_chave_pix(chave, cpf_cadastro, tipo)
    if not _declaracao_pix_ok(declaracao):
        raise Erro("confirme a declaração: a conta da chave Pix precisa "
                   "estar no mesmo CPF do seu cadastro")
    return normalizada, tipo_ok


def atualizar_chave_pix(db, freelancer, chave, tipo=None, declaracao=False):
    """Freelancer cadastra/troca a própria chave Pix (perfil).

    Declaração obrigatória a cada salvamento. Auditoria registra só o
    tipo da chave — nunca o valor (chave CPF é o próprio CPF)."""
    if not freelancer or freelancer.get("tipo") != "freelancer":
        raise Erro("só freelancer cadastra chave Pix")
    normalizada, tipo_ok = _exigir_chave_pix(
        chave, tipo, declaracao, freelancer.get("cpf"))
    db.execute(
        "UPDATE usuarios SET chave_pix = ?, chave_pix_tipo = ?, "
        "chave_pix_declaracao_em = ? WHERE id = ?",
        (normalizada, tipo_ok, fmt_dt(agora()), freelancer["id"]))
    auditar(db, freelancer["id"], "chave_pix_atualizada", tipo_ok)
    return buscar_usuario(db, freelancer["id"])


def hash_senha(senha):
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, 200_000)
    return f"pbkdf2$200000${sal.hex()}${dk.hex()}"


def conferir_senha(senha, guardado):
    try:
        _, iteracoes, sal_hex, dk_hex = guardado.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", senha.encode(),
                                  bytes.fromhex(sal_hex), int(iteracoes))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, AttributeError):
        return False


def auditar(db, ator, acao, detalhe=""):
    db.execute("INSERT INTO auditoria (ator, acao, detalhe, criado_em) VALUES (?,?,?,?)",
               (str(ator), acao, detalhe, fmt_dt(agora())))


def notificar(db, usuario_id, tipo, titulo, mensagem="", diaria_id=None, chave=None):
    afetadas, _ = db.execute(
        "INSERT OR IGNORE INTO notificacoes "
        "(usuario_id, tipo, titulo, mensagem, diaria_id, chave, criado_em) "
        "VALUES (?,?,?,?,?,?,?)",
        (usuario_id, tipo, titulo, mensagem, diaria_id, chave, fmt_dt(agora())))
    return bool(afetadas)


# ---------------------------------------------------------------- usuários

def cadastrar(db, tipo, nome, telefone, cpf, cidade, senha, consentimento,
              chave_pix=None, chave_pix_tipo=None, declaracao_pix=False):
    if tipo not in ("empresa", "freelancer"):
        raise Erro("tipo de conta inválido")
    nome = (nome or "").strip()
    if len(nome) < 2:
        raise Erro("informe o nome")
    if not telefone_valido(telefone):
        raise Erro("telefone inválido — use DDD + número")
    if not cpf_valido(cpf):
        raise Erro("CPF inválido — confira os números")
    if len(senha or "") < 6:
        raise Erro("a senha precisa de pelo menos 6 caracteres")
    if not consentimento:
        raise Erro("é preciso aceitar o uso dos dados (LGPD) para cadastrar")
    tel = normalizar_telefone(telefone)
    cpf_digitos = normalizar_cpf(cpf)
    # Freelancer novo cadastra a chave Pix junto (obrigatório): é nela
    # que a empresa deposita a diária, e a conta tem que ser do mesmo
    # CPF do cadastro (declaração + trava na chave tipo CPF). Empresa
    # não cadastra chave — quem recebe a diária é o freelancer.
    pix, pix_tipo = None, None
    if tipo == "freelancer":
        pix, pix_tipo = _exigir_chave_pix(
            chave_pix, chave_pix_tipo, declaracao_pix, cpf_digitos)
    if db.query("SELECT id FROM usuarios WHERE telefone = ?", (tel,)):
        raise Erro("já existe conta com esse telefone — faça login")
    if db.query("SELECT id FROM usuarios WHERE cpf = ?", (cpf_digitos,)):
        # Não revela de quem é nem o perfil da conta existente.
        raise Erro("Este CPF já está cadastrado")
    try:
        _, uid = db.execute(
            "INSERT INTO usuarios (tipo, nome, telefone, cpf, chave_pix, "
            "chave_pix_tipo, chave_pix_declaracao_em, cidade, senha_hash, "
            "consentimento_lgpd, criado_em) VALUES (?,?,?,?,?,?,?,?,?,1,?)",
            (tipo, nome, tel, cpf_digitos, pix, pix_tipo,
             fmt_dt(agora()) if pix else None, (cidade or "").strip(),
             hash_senha(senha), fmt_dt(agora())))
    except Exception as e:
        # Corrida de cadastros simultâneos: o UNIQUE do banco é a última
        # linha. Descobre qual campo colidiu sem revelar a outra conta.
        if "UNIQUE" not in str(e).upper():
            raise
        if db.query("SELECT id FROM usuarios WHERE cpf = ?", (cpf_digitos,)):
            raise Erro("Este CPF já está cadastrado")
        raise Erro("já existe conta com esse telefone — faça login")
    if tipo == "freelancer":
        # Prioritários pendentes (adicionados pelo telefone antes do cadastro)
        # vinculam automaticamente agora.
        db.execute(
            "UPDATE prioritarios SET freelancer_id = ?, "
            "nome = CASE WHEN nome = '' THEN ? ELSE nome END "
            "WHERE telefone = ? AND freelancer_id IS NULL",
            (uid, nome, tel))
    auditar(db, uid, "cadastro", tipo)
    return buscar_usuario(db, uid)


# Reputação (média/qtd. de avaliações visíveis) como subconsultas na mesma
# query — sem roundtrip extra ao Turso. {alias} = alias da tabela usuarios.
_REPUTACAO = (
    "(SELECT AVG(estrelas) FROM avaliacoes "
    " WHERE avaliado_id = {alias}.id AND oculta = 0) AS reputacao_media, "
    "(SELECT COUNT(*) FROM avaliacoes "
    " WHERE avaliado_id = {alias}.id AND oculta = 0) AS reputacao_qtd")


def buscar_usuario(db, uid):
    linhas = db.query(
        "SELECT u.*, (i.usuario_id IS NOT NULL) AS tem_imagem, "
        "i.atualizado_em AS imagem_em, " + _REPUTACAO.format(alias="u") +
        " FROM usuarios u "
        "LEFT JOIN imagens_perfil i ON i.usuario_id = u.id WHERE u.id = ?",
        (uid,))
    return linhas[0] if linhas else None


# ------------------------------------------------------- logo / foto perfil

IMAGEM_MAX_BYTES = 512 * 1024


def validar_imagem(dados):
    """Valida a imagem pela assinatura (magic bytes), nunca pela extensão
    ou pelo Content-Type declarado. Retorna o MIME real. SVG é rejeitado
    de propósito (pode carregar script)."""
    if not dados:
        raise Erro("escolha uma imagem para enviar")
    if len(dados) > IMAGEM_MAX_BYTES:
        raise Erro("imagem muito grande — o limite de envio é 512 KB e "
                   "essa foto não foi reduzida antes de chegar. Escolha a "
                   "foto de novo pelo app (ele reduz sozinho) ou envie uma "
                   "imagem menor")
    if dados[:3] == b"\xff\xd8\xff" and dados[-2:] == b"\xff\xd9":
        return "image/jpeg"
    if (dados[:8] == b"\x89PNG\r\n\x1a\n" and len(dados) >= 24
            and dados[12:16] == b"IHDR"):
        return "image/png"
    if len(dados) >= 16 and dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    inicio = dados[:256].lstrip().lower()
    if inicio.startswith(b"<svg") or (inicio.startswith(b"<?xml")
                                      and b"<svg" in inicio):
        raise Erro("SVG não é aceito — envie a imagem em JPG, PNG ou WebP")
    raise Erro("arquivo não é uma imagem válida — envie JPG, PNG ou WebP")


def salvar_imagem(db, usuario, dados):
    """Grava (ou troca) a logo/foto do próprio usuário. Só o dono: a rota
    usa sempre o id da sessão, nunca um id vindo do formulário."""
    mime = validar_imagem(dados)
    db.execute(
        "INSERT INTO imagens_perfil (usuario_id, mime, dados, atualizado_em) "
        "VALUES (?,?,?,?) ON CONFLICT(usuario_id) DO UPDATE SET "
        "mime = excluded.mime, dados = excluded.dados, "
        "atualizado_em = excluded.atualizado_em",
        (usuario["id"], mime, bytes(dados), fmt_dt(agora())))
    # Auditoria registra só o evento — nunca a imagem nem metadados dela.
    auditar(db, usuario["id"],
            "logo_atualizada" if usuario["tipo"] == "empresa" else "foto_atualizada")
    return mime


def remover_imagem(db, usuario):
    afetadas, _ = db.execute(
        "DELETE FROM imagens_perfil WHERE usuario_id = ?", (usuario["id"],))
    if afetadas:
        auditar(db, usuario["id"],
                "logo_removida" if usuario["tipo"] == "empresa" else "foto_removida")
    return bool(afetadas)


def _mime_por_assinatura(dados):
    if dados[:3] == b"\xff\xd8\xff" and dados[-2:] == b"\xff\xd9":
        return "image/jpeg"
    if (dados[:8] == b"\x89PNG\r\n\x1a\n" and len(dados) >= 24
            and dados[12:16] == b"IHDR"):
        return "image/png"
    if len(dados) >= 16 and dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    return None


def _normalizar_dados_imagem(dados):
    """Bytes reais da imagem ou None.

    Foto antiga pode ter sido gravada como TEXT (base64 ou repr de
    bytes) em vez de BLOB: servir esse texto com Content-Type de
    imagem quebra o avatar no navegador. Aqui a gente recupera o
    formato antigo quando dá e devolve None quando não é imagem —
    a rota responde 404 limpo e a interface cai para as iniciais,
    nunca um 200 com corpo inválido/vazio.
    """
    candidatos = []
    if isinstance(dados, (bytes, bytearray, memoryview)):
        candidatos.append(bytes(dados))
    elif isinstance(dados, str):
        texto = dados.strip()
        if texto.startswith("data:") and "," in texto:
            texto = texto.split(",", 1)[1].strip()
        if texto.startswith(("b'", 'b"')):
            try:
                valor = ast.literal_eval(texto)
            except Exception:
                valor = None
            if isinstance(valor, bytes):
                candidatos.append(valor)
        compacto = "".join(texto.split())
        try:
            candidatos.append(base64.b64decode(
                compacto + "=" * (-len(compacto) % 4), validate=True))
        except Exception:
            pass
        candidatos.append(texto.encode("latin-1", "ignore"))
    for candidato in candidatos:
        mime = _mime_por_assinatura(candidato or b"")
        if mime:
            return mime, candidato
    return None


def buscar_imagem(db, usuario_id):
    linhas = db.query(
        "SELECT mime, dados, atualizado_em FROM imagens_perfil "
        "WHERE usuario_id = ?", (usuario_id,))
    if not linhas:
        return None
    linha = linhas[0]
    normalizada = _normalizar_dados_imagem(linha["dados"])
    if not normalizada:
        return None
    mime, dados = normalizada
    return mime, dados, linha["atualizado_em"]


def buscar_imagem_meta(db, usuario_id):
    """Dono + metadados da imagem em UMA consulta, sem baixar o BLOB.

    Serve ao /midia: validar tipo do dono e responder 304 (ETag) sem
    trazer a foto inteira do Turso a cada revalidação do navegador.
    Retorna dict ou None (usuário inexistente); imagem_mime None =
    usuário sem imagem.
    """
    linhas = db.query(
        "SELECT u.tipo AS dono_tipo, i.mime AS imagem_mime, "
        "i.atualizado_em AS imagem_em, length(i.dados) AS imagem_bytes "
        "FROM usuarios u LEFT JOIN imagens_perfil i "
        "ON i.usuario_id = u.id WHERE u.id = ?", (usuario_id,))
    return linhas[0] if linhas else None


def pode_ver_foto(db, quem, freelancer_id):
    """Foto do freelancer: ele mesmo, o admin, ou a empresa dona de uma
    diária em que ele demonstrou interesse (mesma regra do telefone)."""
    if quem == "admin":
        return True
    if not quem:
        return False
    if quem["id"] == freelancer_id:
        return True
    if quem["tipo"] != "empresa":
        return False
    return bool(db.query(
        "SELECT 1 FROM interesses i JOIN diarias d ON d.id = i.diaria_id "
        "WHERE i.freelancer_id = ? AND d.empresa_id = ? "
        "AND i.status IN ('interessado','confirmado') LIMIT 1",
        (freelancer_id, quem["id"])))


def autenticar(db, telefone, senha):
    tel = normalizar_telefone(telefone)
    linhas = db.query("SELECT * FROM usuarios WHERE telefone = ?", (tel,))
    if not linhas or not conferir_senha(senha or "", linhas[0]["senha_hash"]):
        raise Erro("telefone ou senha incorretos")
    if linhas[0]["bloqueado"]:
        raise Erro("conta bloqueada — fale com a administração")
    return linhas[0]


def criar_sessao(db, usuario_id, papel):
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessoes (token, usuario_id, papel, criado_em, "
               "expira_em, ultima_atividade_em) VALUES (?,?,?,?,?,?)",
               (token, usuario_id, papel, fmt_dt(agora()),
                fmt_dt(agora() + timedelta(days=SESSAO_DIAS)),
                fmt_dt(agora())))
    return token


# Presença na dashboard do admin: "online agora" = sessão válida com
# atividade nos últimos 15 minutos. A atividade é carimbada no máximo
# 1x/minuto por sessão (não vira escrita a cada requisição).
JANELA_ONLINE_MIN = 15
_ATIVIDADE_THROTTLE_SEG = 60


def sessao_usuario(db, token, registrar_atividade=True):
    """Retorna (usuario|None, papel) ou (None, None).

    Uma consulta só (antes eram 2–3): sessão + usuário + imagem +
    reputação + contador de avisos não lidos, tudo com JOIN/subconsulta.
    O usuário devolvido traz `avisos_nao_lidos` para o sino da interface.
    `registrar_atividade=False` (HEAD) nunca escreve: presença só conta
    requisição de verdade.
    """
    if not token:
        return None, None
    linhas = db.query(
        "SELECT s.papel AS sessao_papel, s.expira_em, "
        "s.ultima_atividade_em AS sessao_atividade, u.*, "
        "(i.usuario_id IS NOT NULL) AS tem_imagem, "
        "i.atualizado_em AS imagem_em, " + _REPUTACAO.format(alias="u") + ", "
        "(SELECT COUNT(*) FROM notificacoes n "
        " WHERE n.usuario_id = u.id AND n.lida = 0) AS avisos_nao_lidos "
        "FROM sessoes s LEFT JOIN usuarios u ON u.id = s.usuario_id "
        "LEFT JOIN imagens_perfil i ON i.usuario_id = u.id "
        "WHERE s.token = ?", (token,))
    if not linhas:
        return None, None
    s = linhas[0]
    if parse_dt(s["expira_em"]) < agora():
        db.execute("DELETE FROM sessoes WHERE token = ?", (token,))
        return None, None
    if registrar_atividade:
        ultima = parse_dt(s.get("sessao_atividade"))
        if ultima is None or (agora() - ultima).total_seconds() \
                >= _ATIVIDADE_THROTTLE_SEG:
            db.execute("UPDATE sessoes SET ultima_atividade_em = ? "
                       "WHERE token = ?", (fmt_dt(agora()), token))
    if s["sessao_papel"] == "admin":
        return None, "admin"
    if not s["id"] or s["bloqueado"]:
        return None, None
    usuario = {k: v for k, v in s.items()
               if k not in ("sessao_papel", "expira_em", "sessao_atividade")}
    return usuario, usuario["tipo"]


def encerrar_sessao(db, token):
    if token:
        db.execute("DELETE FROM sessoes WHERE token = ?", (token,))


# ----------------------------------------------------------------- diárias

PRAZOS_PAGAMENTO = (0, 1, 3, 7, 15, 30)
PRAZO_PAGAMENTO_MAX_DIAS = 90


def rotulo_prazo_pagamento(dias):
    dias = int(dias or 0)
    if dias == 0:
        return "no mesmo dia"
    if dias == 1:
        return "em até 1 dia"
    return f"em até {dias} dias"


def _validar_prazo_pagamento(dados):
    """Prazo obrigatório: opção pronta ou dias personalizados (0–90)."""
    bruto = dados.get("prazo_pagamento_personalizado")
    if bruto is None or str(bruto).strip() == "":
        bruto = dados.get("prazo_pagamento_dias")
    if bruto is None or str(bruto).strip() == "":
        raise Erro("informe em quanto tempo o pagamento é efetuado")
    try:
        dias = int(str(bruto).strip())
    except (TypeError, ValueError):
        raise Erro("prazo de pagamento inválido — escolha uma opção ou "
                   "informe os dias")
    if dias < 0 or dias > PRAZO_PAGAMENTO_MAX_DIAS:
        raise Erro("prazo de pagamento precisa ficar entre o mesmo dia "
                   f"e {PRAZO_PAGAMENTO_MAX_DIAS} dias")
    return dias


def vencimento_pagamento(diaria):
    """Data prevista do pagamento: data da diária + prazo definido."""
    base = date.fromisoformat(diaria["data"])
    return base + timedelta(days=int(diaria.get("prazo_pagamento_dias") or 0))


def status_pagamento(diaria, meu_status=None, presenca_status=None,
                     lista_status=None, pago_em=None,
                     recebimento_confirmado_em=None, momento=None):
    """Status do tempo até receber, calculado sem cron a cada leitura.

    Estados: aguardando_diaria, aguardando_presenca, a_receber,
    vence_hoje, atrasado, pago, recebido, ausente.
    """
    momento = momento or agora()
    prazo = int(diaria.get("prazo_pagamento_dias") or 0)
    vencimento = vencimento_pagamento(diaria)
    dias = (vencimento - momento.date()).days
    base = {"prazo_dias": prazo, "rotulo_prazo": rotulo_prazo_pagamento(prazo),
            "vencimento": vencimento.isoformat(), "dias_restantes": dias}
    if recebimento_confirmado_em:
        return {**base, "estado": "recebido",
                "texto": f"recebido ✓ em {_data_curta(recebimento_confirmado_em)}"}
    if pago_em:
        return {**base, "estado": "pago",
                "texto": f"empresa marcou pago em {_data_curta(pago_em)}"}
    if lista_status == "fechada" and presenca_status == "ausente":
        return {**base, "estado": "ausente",
                "texto": "ausente — sem pagamento nesta diária"}
    if lista_status == "fechada" and presenca_status == "presente":
        if dias < 0:
            atraso = -dias
            return {**base, "estado": "atrasado", "dias_atraso": atraso,
                    "texto": f"atrasado há {atraso} dia(s) — venceu em "
                             f"{_data_curta(vencimento.isoformat())}"}
        if dias == 0:
            return {**base, "estado": "vence_hoje",
                    "texto": "vence hoje — pagamento previsto para hoje"}
        return {**base, "estado": "a_receber",
                "texto": f"a receber em {dias} dia(s) "
                         f"({_data_curta(vencimento.isoformat())})"}
    if meu_status == "confirmado" and momento >= parse_dt(diaria["inicio"]):
        return {**base, "estado": "aguardando_presenca",
                "texto": "aguardando a lista de presença — pagamento "
                         f"{rotulo_prazo_pagamento(prazo)} "
                         f"(previsão {_data_curta(vencimento.isoformat())})"}
    return {**base, "estado": "aguardando_diaria",
            "texto": "aguardando a diária — pagamento "
                     f"{rotulo_prazo_pagamento(prazo)} "
                     f"(previsão {_data_curta(vencimento.isoformat())})"}


def validar_diaria(dados, momento=None):
    momento = momento or agora()
    funcao = (dados.get("funcao") or "").strip()
    if len(funcao) < 2:
        raise Erro("informe a função/serviço")
    data = (dados.get("data") or "").strip()
    try:
        datetime.strptime(data, "%Y-%m-%d")
    except ValueError:
        raise Erro("data da diária inválida")
    inicio = parse_dt(f"{data}T{(dados.get('inicio') or '').strip()}")
    termino = parse_dt(f"{data}T{(dados.get('termino') or '').strip()}")
    if termino == inicio:
        raise Erro("o término precisa ser depois do início")
    if termino < inicio:
        termino += timedelta(days=1)  # evento que vira a meia-noite (ex.: 18h-2h)
    try:
        vagas = int(dados.get("vagas") or 0)
    except (TypeError, ValueError):
        vagas = 0
    if vagas < 1:
        raise Erro("a diária precisa de pelo menos 1 vaga")
    valor_txt = str(dados.get("valor") or "0").replace(".", "").replace(",", ".")
    try:
        valor_centavos = int(round(float(valor_txt) * 100))
    except ValueError:
        raise Erro("valor inválido")
    if valor_centavos < 0:
        raise Erro("valor inválido")
    libera_pri = parse_dt(dados.get("libera_prioritarios_em"))
    if not libera_pri:
        raise Erro("informe o horário de liberação para prioritários")
    libera_geral = parse_dt(dados.get("libera_geral_em")) \
        if (dados.get("libera_geral_em") or "").strip() else None
    if libera_pri >= inicio:
        raise Erro("a liberação para prioritários precisa ser antes do início da diária")
    if libera_geral is not None:
        if libera_geral <= libera_pri:
            raise Erro("a liberação geral precisa ser depois da liberação para prioritários")
        if libera_geral >= inicio:
            raise Erro("a liberação geral precisa ser antes do início da diária")
    return {
        "funcao": funcao,
        "categoria": (dados.get("categoria") or "").strip(),
        "data": data,
        "inicio": fmt_dt(inicio),
        "termino": fmt_dt(termino),
        "valor_centavos": valor_centavos,
        "prazo_pagamento_dias": _validar_prazo_pagamento(dados),
        "vagas": vagas,
        "cidade": (dados.get("cidade") or "").strip(),
        "local": (dados.get("local") or "").strip(),
        "descricao": (dados.get("descricao") or "").strip(),
        "libera_prioritarios_em": fmt_dt(libera_pri),
        "libera_geral_em": fmt_dt(libera_geral) if libera_geral else None,
    }


def publicar_diaria(db, empresa_id, dados):
    d = validar_diaria(dados)
    # Versão com checkout: fatura semanal vencida além da carência
    # pausa a publicação de novas diárias até quitar (admin libera).
    from . import cobranca
    cobranca.garantir_empresa_pode_publicar(db, empresa_id)
    agora_txt = fmt_dt(agora())
    _, did = db.execute(
        "INSERT INTO diarias (empresa_id, funcao, categoria, data, inicio, termino, "
        "valor_centavos, prazo_pagamento_dias, vagas, cidade, local, descricao, "
        "libera_prioritarios_em, libera_geral_em, status, criado_em, atualizado_em) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'ativa',?,?)",
        (empresa_id, d["funcao"], d["categoria"], d["data"], d["inicio"], d["termino"],
         d["valor_centavos"], d["prazo_pagamento_dias"], d["vagas"], d["cidade"],
         d["local"], d["descricao"],
         d["libera_prioritarios_em"], d["libera_geral_em"], agora_txt, agora_txt))
    auditar(db, empresa_id, "publicar_diaria", str(did))
    return buscar_diaria(db, did)


def buscar_diaria(db, diaria_id):
    linhas = db.query(
        "SELECT d.*, u.nome AS empresa_nome, "
        "(i.usuario_id IS NOT NULL) AS empresa_tem_logo, "
        "i.atualizado_em AS empresa_logo_em, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "empresa_reputacao_media").replace(
            "reputacao_qtd", "empresa_reputacao_qtd")
        + " FROM diarias d "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "LEFT JOIN imagens_perfil i ON i.usuario_id = u.id "
        "WHERE d.id = ?", (diaria_id,))
    return linhas[0] if linhas else None


def diaria_da_empresa(db, empresa_id, diaria_id):
    diaria = buscar_diaria(db, diaria_id)
    if not diaria or diaria["empresa_id"] != empresa_id:
        raise Erro("diária não encontrada")
    return diaria


def contagens(db, diaria_id):
    linhas = db.query(
        "SELECT status, COUNT(*) AS n FROM interesses WHERE diaria_id = ? "
        "GROUP BY status", (diaria_id,))
    c = {l["status"]: l["n"] for l in linhas}
    return {
        "interessados": c.get("interessado", 0),
        "confirmados": c.get("confirmado", 0),
        "nao_confirmados": c.get("nao_confirmado", 0),
        "desistiram": c.get("desistiu", 0),
    }


def fase(diaria, confirmados, momento=None):
    """Fase de liberação agora: oculta | prioritarios | geral | lotada |
    pausada | cancelada | encerrada."""
    momento = momento or agora()
    if diaria["status"] == "cancelada":
        return "cancelada"
    if diaria["status"] == "pausada":
        return "pausada"
    if momento >= parse_dt(diaria["inicio"]):
        return "encerrada"
    if confirmados >= diaria["vagas"]:
        return "lotada"
    if momento < parse_dt(diaria["libera_prioritarios_em"]):
        return "oculta"
    geral = diaria.get("libera_geral_em")
    if geral and momento >= parse_dt(geral):
        return "geral"
    return "prioritarios"


def eh_prioritario(db, empresa_id, freelancer_id):
    return bool(db.query(
        "SELECT id FROM prioritarios WHERE empresa_id = ? AND freelancer_id = ?",
        (empresa_id, freelancer_id)))


def visivel_para(db, diaria, freelancer_id, momento=None):
    c = contagens(db, diaria["id"])
    f = fase(diaria, c["confirmados"], momento)
    if f == "geral":
        return True, f, c
    if f == "prioritarios" and eh_prioritario(db, diaria["empresa_id"], freelancer_id):
        return True, f, c
    return False, f, c


def editar_diaria(db, empresa_id, diaria_id, dados):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não pode ser editada")
    d = validar_diaria(dados)
    c = contagens(db, diaria_id)
    if d["vagas"] < c["confirmados"]:
        raise Erro(f"já há {c['confirmados']} confirmados — vagas não podem ficar abaixo disso")
    prazo_atual = int(diaria.get("prazo_pagamento_dias") or 0)
    prazo_novo = d["prazo_pagamento_dias"]
    # Quem já foi confirmado aceitou o prazo anunciado: aumentar depois
    # piora o combinado e é barrado. Diminuir pode — e todos os
    # interessados/confirmados são avisados, com auditoria.
    if c["confirmados"] and prazo_novo > prazo_atual:
        raise Erro(
            "já há freelancer confirmado com pagamento "
            f"{rotulo_prazo_pagamento(prazo_atual)} — o prazo não pode "
            "aumentar depois da confirmação (só diminuir)")
    db.execute(
        "UPDATE diarias SET funcao=?, categoria=?, data=?, inicio=?, termino=?, "
        "valor_centavos=?, prazo_pagamento_dias=?, vagas=?, cidade=?, local=?, "
        "descricao=?, libera_prioritarios_em=?, libera_geral_em=?, "
        "atualizado_em=? WHERE id=?",
        (d["funcao"], d["categoria"], d["data"], d["inicio"], d["termino"],
         d["valor_centavos"], prazo_novo, d["vagas"], d["cidade"], d["local"],
         d["descricao"], d["libera_prioritarios_em"], d["libera_geral_em"],
         fmt_dt(agora()), diaria_id))
    auditar(db, empresa_id, "editar_diaria",
            f"{diaria_id} prazo_pagamento {prazo_atual}->{prazo_novo}d")
    if prazo_novo != prazo_atual:
        afetados = db.query(
            "SELECT freelancer_id FROM interesses WHERE diaria_id = ? "
            "AND status IN ('interessado','confirmado')", (diaria_id,))
        for a in afetados:
            notificar(db, a["freelancer_id"], "prazo_pagamento_alterado",
                      f"Prazo de pagamento atualizado: {d['funcao']}",
                      f"{diaria['empresa_nome']} mudou o pagamento para "
                      f"{rotulo_prazo_pagamento(prazo_novo)} "
                      f"(antes: {rotulo_prazo_pagamento(prazo_atual)}).",
                      diaria_id)
    return buscar_diaria(db, diaria_id)


def duplicar_diaria(db, empresa_id, diaria_id, nova_data=None):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    dados = {
        "funcao": diaria["funcao"], "categoria": diaria["categoria"],
        "data": nova_data or diaria["data"],
        "inicio": diaria["inicio"][11:16], "termino": diaria["termino"][11:16],
        "valor": f"{diaria['valor_centavos'] / 100:.2f}".replace(".", ","),
        "prazo_pagamento_dias": int(diaria.get("prazo_pagamento_dias") or 0),
        "vagas": diaria["vagas"], "cidade": diaria["cidade"],
        "local": diaria["local"], "descricao": diaria["descricao"],
        "libera_prioritarios_em": diaria["libera_prioritarios_em"][:16],
        "libera_geral_em": (diaria["libera_geral_em"] or "")[:16],
    }
    if nova_data:
        # Mantém o mesmo intervalo entre liberação e início, na nova data.
        delta_pri = parse_dt(diaria["inicio"]) - parse_dt(diaria["libera_prioritarios_em"])
        novo_inicio = parse_dt(f"{nova_data}T{dados['inicio']}")
        dados["libera_prioritarios_em"] = fmt_dt(novo_inicio - delta_pri)[:16]
        if diaria["libera_geral_em"]:
            delta_geral = parse_dt(diaria["inicio"]) - parse_dt(diaria["libera_geral_em"])
            dados["libera_geral_em"] = fmt_dt(novo_inicio - delta_geral)[:16]
    nova = publicar_diaria(db, empresa_id, dados)
    auditar(db, empresa_id, "duplicar_diaria", f"{diaria_id}->{nova['id']}")
    return nova


def pausar_diaria(db, empresa_id, diaria_id, pausar=True):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não pode ser pausada/retomada")
    db.execute("UPDATE diarias SET status = ?, atualizado_em = ? WHERE id = ?",
               ("pausada" if pausar else "ativa", fmt_dt(agora()), diaria_id))
    auditar(db, empresa_id, "pausar_diaria" if pausar else "retomar_diaria", str(diaria_id))


def cancelar_diaria(db, empresa_id, diaria_id):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária já cancelada")
    db.execute("UPDATE diarias SET status = 'cancelada', atualizado_em = ? WHERE id = ?",
               (fmt_dt(agora()), diaria_id))
    afetados = db.query(
        "SELECT freelancer_id, status FROM interesses WHERE diaria_id = ? "
        "AND status IN ('interessado','confirmado')", (diaria_id,))
    db.execute(
        "UPDATE interesses SET status = 'cancelado', atualizado_em = ? "
        "WHERE diaria_id = ? AND status IN ('interessado','confirmado')",
        (fmt_dt(agora()), diaria_id))
    for a in afetados:
        notificar(db, a["freelancer_id"], "cancelamento",
                  f"Diária cancelada: {diaria['funcao']}",
                  f"A empresa {diaria['empresa_nome']} cancelou a diária de "
                  f"{diaria['data'][8:10]}/{diaria['data'][5:7]}.",
                  diaria_id)
    auditar(db, empresa_id, "cancelar_diaria", str(diaria_id))


# ------------------------------------------------------------- prioritários

def adicionar_prioritario(db, empresa_id, telefone, nome=""):
    if not telefone_valido(telefone):
        raise Erro("telefone inválido — use DDD + número")
    tel = normalizar_telefone(telefone)
    empresa = buscar_usuario(db, empresa_id)
    if empresa and empresa["telefone"] == tel:
        raise Erro("esse é o telefone da própria empresa")
    if db.query("SELECT id FROM prioritarios WHERE empresa_id = ? AND telefone = ?",
                (empresa_id, tel)):
        raise Erro("esse telefone já está na sua lista de prioritários")
    conta = db.query(
        "SELECT id, nome FROM usuarios WHERE telefone = ? AND tipo = 'freelancer'",
        (tel,))
    freelancer_id = conta[0]["id"] if conta else None
    nome_final = (nome or "").strip() or (conta[0]["nome"] if conta else "")
    _, pid = db.execute(
        "INSERT INTO prioritarios (empresa_id, telefone, nome, freelancer_id, criado_em) "
        "VALUES (?,?,?,?,?)",
        (empresa_id, tel, nome_final, freelancer_id, fmt_dt(agora())))
    auditar(db, empresa_id, "adicionar_prioritario", tel)
    return pid


def remover_prioritario(db, empresa_id, prioritario_id):
    afetadas, _ = db.execute(
        "DELETE FROM prioritarios WHERE id = ? AND empresa_id = ?",
        (prioritario_id, empresa_id))
    if not afetadas:
        raise Erro("prioritário não encontrado")
    auditar(db, empresa_id, "remover_prioritario", str(prioritario_id))


def listar_prioritarios(db, empresa_id):
    return db.query(
        "SELECT p.*, u.cidade AS freelancer_cidade FROM prioritarios p "
        "LEFT JOIN usuarios u ON u.id = p.freelancer_id "
        "WHERE p.empresa_id = ? ORDER BY p.nome, p.telefone", (empresa_id,))


# ------------------------------------------- presença, pagamento, faltas
# Regras (pedido de João): a empresa marca presente/ausente de TODOS os
# confirmados e só fecha a lista completa; fechar gera a contabilidade
# (presente = valor da diária, ausente = R$ 0). Três ausências em listas
# fechadas bloqueiam o freelancer em TODAS as empresas, progressivo:
# 1º ciclo 7 dias, 2º 14, 3º 30, 4º 60, 5º em diante 90. Desistência
# avisada antes do início nunca é falta (só confirmado em lista fechada
# conta). Falta que já gerou bloqueio fica ligada a ele (bloqueio_id) e
# não gera outro sozinha; a contagem recomeça após cumprir o bloqueio,
# com o histórico total sempre visível.

FALTAS_PARA_BLOQUEIO = 3
DURACOES_BLOQUEIO_DIAS = (7, 14, 30, 60, 90)


def duracao_bloqueio(ciclo):
    return DURACOES_BLOQUEIO_DIAS[min(max(ciclo, 1),
                                      len(DURACOES_BLOQUEIO_DIAS)) - 1]


def bloqueio_vigente(db, freelancer_id, momento=None):
    """Bloqueio por faltas valendo agora (ou None)."""
    momento = momento or agora()
    linhas = db.query(
        "SELECT * FROM bloqueios_falta WHERE freelancer_id = ? "
        "AND desbloqueado_em IS NULL AND inicio_em <= ? AND fim_em > ? "
        "ORDER BY fim_em DESC LIMIT 1",
        (freelancer_id, fmt_dt(momento), fmt_dt(momento)))
    return linhas[0] if linhas else None


def _data_curta(iso):
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso else ""


def garantir_sem_bloqueio_falta(db, freelancer_id, momento=None):
    bloqueio = bloqueio_vigente(db, freelancer_id, momento)
    if bloqueio:
        raise Erro(
            "você está bloqueado por faltas até "
            f"{_data_curta(bloqueio['fim_em'])} às {bloqueio['fim_em'][11:16]} "
            f"({bloqueio['dias']} dias, ciclo {bloqueio['ciclo']}) — "
            "nesse período não dá para clicar EU VOU nem ser confirmado "
            "em nenhuma empresa")
    return None


def resumo_faltas(db, freelancer_id, momento=None):
    """Histórico de presença do freelancer em listas fechadas."""
    momento = momento or agora()
    # Contadores + bloqueio vigente são independentes: um roundtrip só
    # (consultas em lote) em vez de dois sequenciais ao Turso.
    contadores, bloqueios = db.consultas([
        ("SELECT "
         "(SELECT COUNT(*) FROM presencas p "
         "  JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
         "  WHERE p.freelancer_id = ? AND l.status = 'fechada' "
         "    AND p.status = 'presente') AS presencas, "
         "(SELECT COUNT(*) FROM presencas p "
         "  JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
         "  WHERE p.freelancer_id = ? AND l.status = 'fechada' "
         "    AND p.status = 'ausente') AS faltas_total, "
         "(SELECT COUNT(*) FROM presencas p "
         "  JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
         "  WHERE p.freelancer_id = ? AND l.status = 'fechada' "
         "    AND p.status = 'ausente' AND p.bloqueio_id IS NULL) "
         "  AS faltas_ciclo, "
         "(SELECT COUNT(*) FROM bloqueios_falta WHERE freelancer_id = ?) "
         "  AS bloqueios_total",
         (freelancer_id, freelancer_id, freelancer_id, freelancer_id)),
        ("SELECT * FROM bloqueios_falta WHERE freelancer_id = ? "
         "AND desbloqueado_em IS NULL AND inicio_em <= ? AND fim_em > ? "
         "ORDER BY fim_em DESC LIMIT 1",
         (freelancer_id, fmt_dt(momento), fmt_dt(momento))),
    ])
    linha = contadores[0]
    bloqueio = bloqueios[0] if bloqueios else None
    proximo_ciclo = linha["bloqueios_total"] + 1
    total_marcado = linha["presencas"] + linha["faltas_total"]
    return {
        "presencas": linha["presencas"],
        "faltas_total": linha["faltas_total"],
        "faltas_ciclo": linha["faltas_ciclo"],
        "faltas_para_bloqueio": FALTAS_PARA_BLOQUEIO,
        "bloqueios_total": linha["bloqueios_total"],
        "bloqueio_atual": bloqueio,
        "proximo_ciclo": proximo_ciclo,
        "proxima_duracao_dias": duracao_bloqueio(proximo_ciclo),
        "taxa_comparecimento": (round(100.0 * linha["presencas"]
                                       / total_marcado, 1)
                                 if total_marcado else None),
    }


def _avaliar_bloqueio_faltas(db, freelancer_id, momento=None):
    """Gera bloqueio(s) se houver 3+ faltas ainda não contabilizadas.

    Cada bloqueio consome as 3 faltas mais antigas (liga bloqueio_id).
    Se já houver bloqueio vigente/futuro, o novo começa quando o atual
    termina (empilha, nunca sobrepõe nem encurta). Retorna os bloqueios
    criados (para notificação/push de quem chamou)."""
    momento = momento or agora()
    criados = []
    while True:
        faltas = db.query(
            "SELECT p.id FROM presencas p "
            "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
            "WHERE p.freelancer_id = ? AND l.status = 'fechada' "
            "AND p.status = 'ausente' AND p.bloqueio_id IS NULL "
            "ORDER BY p.id LIMIT ?",
            (freelancer_id, FALTAS_PARA_BLOQUEIO))
        if len(faltas) < FALTAS_PARA_BLOQUEIO:
            return criados
        ciclo = db.query(
            "SELECT COUNT(*) AS n FROM bloqueios_falta "
            "WHERE freelancer_id = ?", (freelancer_id,))[0]["n"] + 1
        dias = duracao_bloqueio(ciclo)
        ultimo_fim = db.query(
            "SELECT MAX(fim_em) AS fim FROM bloqueios_falta "
            "WHERE freelancer_id = ? AND desbloqueado_em IS NULL "
            "AND fim_em > ?", (freelancer_id, fmt_dt(momento)))[0]["fim"]
        inicio = max(momento, parse_dt(ultimo_fim)) if ultimo_fim else momento
        fim = inicio + timedelta(days=dias)
        _, bloqueio_id = db.execute(
            "INSERT INTO bloqueios_falta (freelancer_id, ciclo, dias, faltas, "
            "inicio_em, fim_em, criado_em) VALUES (?,?,?,?,?,?,?)",
            (freelancer_id, ciclo, dias, FALTAS_PARA_BLOQUEIO,
             fmt_dt(inicio), fmt_dt(fim), fmt_dt(momento)))
        for falta in faltas:
            db.execute("UPDATE presencas SET bloqueio_id = ? WHERE id = ?",
                       (bloqueio_id, falta["id"]))
        notificar(
            db, freelancer_id, "bloqueio_faltas",
            f"Bloqueado por faltas por {dias} dias",
            f"Você faltou {FALTAS_PARA_BLOQUEIO} vezes em diárias "
            f"confirmadas (ciclo {ciclo}). Até {_data_curta(fmt_dt(fim))} "
            f"às {fmt_dt(fim)[11:16]} não dá para clicar EU VOU nem ser "
            "confirmado em nenhuma empresa. Reincidência aumenta o prazo: "
            "7 → 14 → 30 → 60 → 90 dias.")
        auditar(db, "sistema", "bloqueio_faltas",
                f"freelancer={freelancer_id} ciclo={ciclo} dias={dias}")
        criados.append({"id": bloqueio_id, "ciclo": ciclo, "dias": dias,
                        "inicio_em": fmt_dt(inicio), "fim_em": fmt_dt(fim)})


def desbloquear_falta_admin(db, bloqueio_id, momento=None):
    momento = momento or agora()
    linhas = db.query("SELECT * FROM bloqueios_falta WHERE id = ?",
                      (bloqueio_id,))
    if not linhas:
        raise Erro("bloqueio não encontrado")
    bloqueio = linhas[0]
    if bloqueio["desbloqueado_em"]:
        raise Erro("esse bloqueio já foi desbloqueado")
    db.execute(
        "UPDATE bloqueios_falta SET desbloqueado_em = ?, "
        "desbloqueado_por = 'admin' WHERE id = ?",
        (fmt_dt(momento), bloqueio_id))
    # As faltas daquele ciclo continuam no histórico total, mas não
    # voltam a contar: bloqueio_id permanece ligado.
    auditar(db, "admin", "desbloquear_faltas",
            f"bloqueio={bloqueio_id} freelancer={bloqueio['freelancer_id']}")
    notificar(db, bloqueio["freelancer_id"], "desbloqueio_faltas",
              "Bloqueio por faltas removido",
              "A administração liberou sua conta: você já pode clicar "
              "EU VOU e ser confirmado de novo. Cuidado com novas faltas — "
              "o próximo bloqueio é mais longo.")
    return bloqueio


def _garantir_lista(db, diaria_id, momento):
    db.execute(
        "INSERT OR IGNORE INTO listas_presenca (diaria_id, status, "
        "criado_em, atualizado_em) VALUES (?, 'aberta', ?, ?)",
        (diaria_id, fmt_dt(momento), fmt_dt(momento)))
    return db.query("SELECT * FROM listas_presenca WHERE diaria_id = ?",
                    (diaria_id,))[0]


def _confirmados_com_presenca(db, diaria_id):
    return db.query(
        "SELECT i.id AS interesse_id, i.freelancer_id, "
        "u.nome AS freelancer_nome, u.telefone AS freelancer_telefone, "
        "u.cidade AS freelancer_cidade, "
        "u.chave_pix AS freelancer_chave_pix, "
        "u.chave_pix_tipo AS freelancer_chave_pix_tipo, "
        "(im.usuario_id IS NOT NULL) AS freelancer_tem_foto, "
        "im.atualizado_em AS freelancer_foto_em, "
        "p.id AS presenca_id, p.status AS presenca_status, "
        "p.valor_centavos AS presenca_valor_centavos, p.pago_em, "
        "p.recebimento_confirmado_em, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "freelancer_reputacao_media").replace(
            "reputacao_qtd", "freelancer_reputacao_qtd") + " "
        "FROM interesses i JOIN usuarios u ON u.id = i.freelancer_id "
        "LEFT JOIN imagens_perfil im ON im.usuario_id = u.id "
        "LEFT JOIN presencas p ON p.diaria_id = i.diaria_id "
        "  AND p.freelancer_id = i.freelancer_id "
        "WHERE i.diaria_id = ? AND i.status = 'confirmado' "
        "ORDER BY u.nome", (diaria_id,))


def lista_presenca(db, empresa_id, diaria_id, momento=None):
    """Estado da lista: diária, confirmados com marcação e o que falta."""
    momento = momento or agora()
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    lista = db.query("SELECT * FROM listas_presenca WHERE diaria_id = ?",
                     (diaria_id,))
    confirmados = _confirmados_com_presenca(db, diaria_id)
    for c in confirmados:
        c["pagamento"] = status_pagamento(
            diaria, meu_status="confirmado",
            presenca_status=c["presenca_status"],
            lista_status=lista[0]["status"] if lista else None,
            pago_em=c["pago_em"],
            recebimento_confirmado_em=c["recebimento_confirmado_em"],
            momento=momento)
    marcados = sum(1 for c in confirmados if c["presenca_status"])
    return {
        "diaria": diaria,
        "lista": lista[0] if lista else None,
        "fechada": bool(lista and lista[0]["status"] == "fechada"),
        "confirmados": confirmados,
        "total_confirmados": len(confirmados),
        "marcados": marcados,
        "faltam_marcar": len(confirmados) - marcados,
        "presentes": sum(1 for c in confirmados
                         if c["presenca_status"] == "presente"),
        "ausentes": sum(1 for c in confirmados
                        if c["presenca_status"] == "ausente"),
        "abriu": momento >= parse_dt(diaria["inicio"]),
        "total_centavos": (lista[0]["total_centavos"] if lista else
                           sum(diaria["valor_centavos"] for c in confirmados
                               if c["presenca_status"] == "presente")),
    }


def marcar_presenca(db, empresa_id, diaria_id, freelancer_id, status,
                    momento=None):
    momento = momento or agora()
    if status not in ("presente", "ausente"):
        raise Erro("marque presente ou ausente")
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não tem lista de presença")
    if momento < parse_dt(diaria["inicio"]):
        raise Erro("a lista de presença abre no início da diária "
                   f"({diaria['data'][8:10]}/{diaria['data'][5:7]} "
                   f"às {diaria['inicio'][11:16]})")
    lista = _garantir_lista(db, diaria_id, momento)
    if lista["status"] == "fechada":
        raise Erro("lista de presença já fechada — só a administração "
                   "corrige marcação depois do fechamento")
    confirmado = db.query(
        "SELECT id FROM interesses WHERE diaria_id = ? AND freelancer_id = ? "
        "AND status = 'confirmado'", (diaria_id, freelancer_id))
    if not confirmado:
        raise Erro("só dá para marcar presença de freelancer confirmado")
    valor = diaria["valor_centavos"] if status == "presente" else 0
    db.execute(
        "INSERT INTO presencas (diaria_id, freelancer_id, status, "
        "valor_centavos, marcado_em, marcado_por, criado_em, atualizado_em) "
        "VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT(diaria_id, freelancer_id) DO UPDATE SET "
        "status = excluded.status, valor_centavos = excluded.valor_centavos, "
        "marcado_em = excluded.marcado_em, marcado_por = excluded.marcado_por, "
        "atualizado_em = excluded.atualizado_em",
        (diaria_id, freelancer_id, status, valor, fmt_dt(momento),
         empresa_id, fmt_dt(momento), fmt_dt(momento)))
    auditar(db, empresa_id, "marcar_presenca",
            f"diaria={diaria_id} freelancer={freelancer_id} {status}")
    return lista_presenca(db, empresa_id, diaria_id, momento)


def fechar_lista_presenca(db, empresa_id, diaria_id, momento=None):
    """Fecha a lista completa e gera a contabilidade do pagamento.

    Regra central: se faltar alguém sem marcação, NÃO fecha.
    Retorna totais + ids para push (presentes, ausentes, bloqueados).
    """
    momento = momento or agora()
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não tem lista de presença")
    if momento < parse_dt(diaria["inicio"]):
        raise Erro("a lista de presença abre no início da diária")
    estado = lista_presenca(db, empresa_id, diaria_id, momento)
    if estado["fechada"]:
        raise Erro("lista de presença já está fechada")
    if estado["total_confirmados"] == 0:
        raise Erro("nenhum freelancer confirmado nesta diária — "
                   "não há lista para fechar")
    if estado["faltam_marcar"]:
        nomes = ", ".join(c["freelancer_nome"].split()[0]
                          for c in estado["confirmados"]
                          if not c["presenca_status"])
        raise Erro(
            f"faltam marcar {estado['faltam_marcar']} de "
            f"{estado['total_confirmados']} confirmado(s) ({nomes}) — "
            "todos precisam estar pontuados (presente ou ausente) "
            "para fechar a lista")
    _garantir_lista(db, diaria_id, momento)
    # Snapshot do valor no fechamento: presente = valor da diária, ausente 0.
    db.execute(
        "UPDATE presencas SET valor_centavos = CASE WHEN status='presente' "
        "THEN ? ELSE 0 END, atualizado_em = ? WHERE diaria_id = ?",
        (diaria["valor_centavos"], fmt_dt(momento), diaria_id))
    total = estado["presentes"] * diaria["valor_centavos"]
    afetadas, _ = db.execute(
        "UPDATE listas_presenca SET status = 'fechada', "
        "total_centavos = ?, fechada_em = ?, fechada_por = ?, "
        "atualizado_em = ? WHERE diaria_id = ? AND status = 'aberta'",
        (total, fmt_dt(momento), empresa_id, fmt_dt(momento), diaria_id))
    if not afetadas:
        raise Erro("lista de presença já está fechada")
    auditar(db, empresa_id, "fechar_lista_presenca",
            f"diaria={diaria_id} presentes={estado['presentes']} "
            f"ausentes={estado['ausentes']} total_centavos={total}")
    presentes, ausentes, bloqueados = [], [], []
    for c in estado["confirmados"]:
        if c["presenca_status"] == "presente":
            presentes.append(c["freelancer_id"])
            notificar(
                db, c["freelancer_id"], "presenca_confirmada",
                f"Presença confirmada: {diaria['funcao']}",
                f"{diaria['empresa_nome']} fechou a lista e registrou "
                "sua presença. Valor a receber: R$ "
                + f"{diaria['valor_centavos'] / 100:.2f}".replace(".", ",")
                + f", pagamento "
                f"{rotulo_prazo_pagamento(diaria.get('prazo_pagamento_dias'))} "
                f"(previsão {_data_curta(vencimento_pagamento(diaria).isoformat())}).",
                diaria_id)
        else:
            ausentes.append(c["freelancer_id"])
            resumo = resumo_faltas(db, c["freelancer_id"], momento)
            notificar(
                db, c["freelancer_id"], "ausencia_registrada",
                f"Ausência registrada: {diaria['funcao']}",
                f"{diaria['empresa_nome']} fechou a lista e você foi "
                f"marcado como ausente. Faltas neste ciclo: "
                f"{resumo['faltas_ciclo']}/{FALTAS_PARA_BLOQUEIO} — "
                f"{FALTAS_PARA_BLOQUEIO} faltas bloqueiam por "
                f"{resumo['proxima_duracao_dias']} dias em todas as empresas.",
                diaria_id)
    for freelancer_id in ausentes:
        if _avaliar_bloqueio_faltas(db, freelancer_id, momento):
            bloqueados.append(freelancer_id)
    # Versão com checkout: quem trabalhou entra na fatura semanal da
    # empresa (R$ 10 por confirmação trabalhada, idempotente).
    from . import cobranca
    cobranca.sincronizar_diaria(db, diaria_id, momento)
    return {"total_centavos": total, "presentes": presentes,
            "ausentes": ausentes, "bloqueados": bloqueados,
            "estado": lista_presenca(db, empresa_id, diaria_id, momento)}


def corrigir_presenca_admin(db, presenca_id, novo_status, momento=None):
    """Correção pós-fechamento, só admin, com auditoria e recálculo."""
    momento = momento or agora()
    if novo_status not in ("presente", "ausente"):
        raise Erro("marque presente ou ausente")
    linhas = db.query(
        "SELECT p.*, d.empresa_id, d.funcao, d.valor_centavos AS valor_diaria, "
        "u.nome AS empresa_nome FROM presencas p "
        "JOIN diarias d ON d.id = p.diaria_id "
        "JOIN usuarios u ON u.id = d.empresa_id WHERE p.id = ?",
        (presenca_id,))
    if not linhas:
        raise Erro("presença não encontrada")
    presenca = linhas[0]
    if presenca["status"] == novo_status:
        raise Erro("a marcação já está assim")
    valor = presenca["valor_diaria"] if novo_status == "presente" else 0
    db.execute(
        "UPDATE presencas SET status = ?, valor_centavos = ?, "
        "marcado_em = ?, marcado_por = NULL, pago_em = NULL, "
        "recebimento_confirmado_em = NULL, bloqueio_id = NULL, "
        "atualizado_em = ? WHERE id = ?",
        (novo_status, valor, fmt_dt(momento), fmt_dt(momento), presenca_id))
    # Recalcula o total da lista fechada a partir das presenças.
    db.execute(
        "UPDATE listas_presenca SET total_centavos = ("
        "  SELECT COALESCE(SUM(valor_centavos),0) FROM presencas "
        "  WHERE diaria_id = ?), atualizado_em = ? WHERE diaria_id = ?",
        (presenca["diaria_id"], fmt_dt(momento), presenca["diaria_id"]))
    auditar(db, "admin", "corrigir_presenca",
            f"presenca={presenca_id} diaria={presenca['diaria_id']} "
            f"freelancer={presenca['freelancer_id']} "
            f"{presenca['status']}->{novo_status}")
    notificar(db, presenca["freelancer_id"], "presenca_corrigida",
              f"Presença corrigida: {presenca['funcao']}",
              "A administração corrigiu sua marcação para "
              + ("presente" if novo_status == "presente" else "ausente")
              + f" na diária da {presenca['empresa_nome']}.",
              presenca["diaria_id"])
    # Virar ausente pode completar 3 faltas e gerar bloqueio; virar
    # presente não desfaz bloqueio já gerado (admin desbloqueia se for
    # o caso) — a falta corrigida sai da contagem futura.
    bloqueios = (_avaliar_bloqueio_faltas(db, presenca["freelancer_id"],
                                          momento)
                 if novo_status == "ausente" else [])
    # Versão com checkout: a correção ajusta a fatura (item sai da
    # fatura aberta; em fatura paga vira crédito registrado).
    from . import cobranca
    cobranca.sincronizar_presenca(db, presenca_id, momento)
    return {"presenca": presenca, "bloqueios_criados": bloqueios}


def marcar_pago(db, empresa_id, diaria_id, freelancer_id=None, momento=None):
    """Empresa registra que pagou (informativo). Sem freelancer_id,
    marca todos os presentes ainda não pagos da diária."""
    momento = momento or agora()
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    estado = lista_presenca(db, empresa_id, diaria_id, momento)
    if not estado["fechada"]:
        raise Erro("feche a lista de presença antes de marcar pagamento")
    alvos = [c for c in estado["confirmados"]
             if c["presenca_status"] == "presente" and not c["pago_em"]
             and (freelancer_id is None
                  or c["freelancer_id"] == freelancer_id)]
    if not alvos:
        raise Erro("nenhum presente aguardando marcação de pagamento")
    for c in alvos:
        db.execute("UPDATE presencas SET pago_em = ?, atualizado_em = ? "
                   "WHERE id = ?",
                   (fmt_dt(momento), fmt_dt(momento), c["presenca_id"]))
        notificar(db, c["freelancer_id"], "pagamento_marcado",
                  f"Pagamento marcado: {diaria['funcao']}",
                  f"{diaria['empresa_nome']} marcou como pago o valor de "
                  f"R$ {diaria['valor_centavos'] / 100:.2f}. "
                  "Confirme o recebimento no app.".replace(".", ","),
                  diaria_id)
    auditar(db, empresa_id, "marcar_pago",
            f"diaria={diaria_id} freelancers={len(alvos)}")
    return [c["freelancer_id"] for c in alvos]


def confirmar_recebimento(db, freelancer_id, diaria_id, momento=None):
    momento = momento or agora()
    afetadas, _ = db.execute(
        "UPDATE presencas SET recebimento_confirmado_em = ?, "
        "atualizado_em = ? WHERE diaria_id = ? AND freelancer_id = ? "
        "AND status = 'presente' AND pago_em IS NOT NULL "
        "AND recebimento_confirmado_em IS NULL",
        (fmt_dt(momento), fmt_dt(momento), diaria_id, freelancer_id))
    if not afetadas:
        raise Erro("nenhum pagamento aguardando sua confirmação "
                   "nesta diária")
    diaria = buscar_diaria(db, diaria_id)
    if diaria:
        freelancer = buscar_usuario(db, freelancer_id)
        notificar(db, diaria["empresa_id"], "recebimento_confirmado",
                  f"Recebimento confirmado: {diaria['funcao']}",
                  f"{freelancer['nome']} confirmou que recebeu o "
                  "pagamento da diária.", diaria_id)
    auditar(db, freelancer_id, "confirmar_recebimento", str(diaria_id))
    return True



_VENCIMENTO_SQL = "date(d.data, '+' || d.prazo_pagamento_dias || ' days')"


def financeiro_empresa(db, empresa_id, momento=None):
    """Contabilidade da empresa com prazo: a pagar, vencendo, atrasado."""
    momento = momento or agora()
    hoje = momento.date().isoformat()
    base = ("FROM presencas p JOIN diarias d ON d.id = p.diaria_id "
            "JOIN listas_presenca l ON l.diaria_id = d.id "
            "WHERE d.empresa_id = ? AND l.status = 'fechada' "
            "AND p.status = 'presente' ")
    totais = db.query(
        "SELECT "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        "  AND p.pago_em IS NULL) AS a_pagar_centavos, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        "  AND p.pago_em IS NOT NULL) AS pago_centavos, "
        f"(SELECT COUNT(*) {base}) AS presencas, "
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN diarias d ON d.id = p.diaria_id "
        "  JOIN listas_presenca l ON l.diaria_id = d.id "
        "  WHERE d.empresa_id = ? AND l.status = 'fechada' "
        "    AND p.status = 'ausente') AS ausencias, "
        f"(SELECT COUNT(*) {base} AND p.pago_em IS NULL "
        f"  AND {_VENCIMENTO_SQL} = ?) AS vencendo_hoje_qtd, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        f"  AND p.pago_em IS NULL AND {_VENCIMENTO_SQL} = ?) "
        "  AS vencendo_hoje_centavos, "
        f"(SELECT COUNT(*) {base} AND p.pago_em IS NULL "
        f"  AND {_VENCIMENTO_SQL} < ?) AS atrasados_qtd, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        f"  AND p.pago_em IS NULL AND {_VENCIMENTO_SQL} < ?) "
        "  AS atrasados_centavos",
        (empresa_id, empresa_id, empresa_id, empresa_id,
         empresa_id, hoje, empresa_id, hoje,
         empresa_id, hoje, empresa_id, hoje))[0]
    diarias = db.query(
        "SELECT d.id, d.funcao, d.data, d.inicio, d.termino, "
        "d.valor_centavos, d.prazo_pagamento_dias, "
        "l.total_centavos, l.fechada_em, "
        "(SELECT COUNT(*) FROM presencas p WHERE p.diaria_id = d.id "
        "  AND p.status = 'presente') AS presentes, "
        "(SELECT COUNT(*) FROM presencas p WHERE p.diaria_id = d.id "
        "  AND p.status = 'ausente') AS ausentes, "
        "(SELECT COALESCE(SUM(p.valor_centavos),0) FROM presencas p "
        "  WHERE p.diaria_id = d.id AND p.status = 'presente' "
        "    AND p.pago_em IS NULL) AS a_pagar_centavos, "
        "(SELECT COALESCE(SUM(p.valor_centavos),0) FROM presencas p "
        "  WHERE p.diaria_id = d.id AND p.status = 'presente' "
        "    AND p.pago_em IS NOT NULL) AS pago_centavos "
        "FROM diarias d JOIN listas_presenca l ON l.diaria_id = d.id "
        "WHERE d.empresa_id = ? AND l.status = 'fechada' "
        "ORDER BY d.data DESC, d.id DESC LIMIT 50", (empresa_id,))
    for d in diarias:
        st = status_pagamento(d, presenca_status="presente",
                              lista_status="fechada", momento=momento)
        if not d["a_pagar_centavos"]:
            st = {**st, "estado": "pago", "texto": "tudo pago ✓"}
        d["pagamento"] = st
    pendentes = db.query(
        "SELECT p.id AS presenca_id, p.freelancer_id, "
        "u.nome AS freelancer_nome, u.chave_pix AS freelancer_chave_pix, "
        "u.chave_pix_tipo AS freelancer_chave_pix_tipo, "
        "p.valor_centavos, "
        "d.id AS diaria_id, d.funcao, d.data, d.inicio, d.termino, "
        "d.prazo_pagamento_dias "
        "FROM presencas p JOIN diarias d ON d.id = p.diaria_id "
        "JOIN listas_presenca l ON l.diaria_id = d.id "
        "JOIN usuarios u ON u.id = p.freelancer_id "
        "WHERE d.empresa_id = ? AND l.status = 'fechada' "
        "AND p.status = 'presente' AND p.pago_em IS NULL "
        f"ORDER BY {_VENCIMENTO_SQL}, d.data LIMIT 100", (empresa_id,))
    for p in pendentes:
        p["pagamento"] = status_pagamento(
            p, presenca_status="presente", lista_status="fechada",
            momento=momento)
    return {"totais": totais, "diarias": diarias, "pendentes": pendentes}


def financeiro_freelancer(db, freelancer_id, momento=None):
    """A receber com contagem: vencendo hoje, atrasado, próximo vencimento."""
    momento = momento or agora()
    hoje = momento.date().isoformat()
    base = ("FROM presencas p JOIN diarias d ON d.id = p.diaria_id "
            "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
            "WHERE p.freelancer_id = ? AND l.status = 'fechada' "
            "AND p.status = 'presente' ")
    totais = db.query(
        "SELECT "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        "  AND p.pago_em IS NULL) AS a_receber_centavos, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        "  AND p.pago_em IS NOT NULL) AS recebido_centavos, "
        f"(SELECT COUNT(*) {base} AND p.pago_em IS NOT NULL "
        "  AND p.recebimento_confirmado_em IS NULL) "
        "  AS aguardando_confirmacao, "
        f"(SELECT COUNT(*) {base} AND p.pago_em IS NULL "
        f"  AND {_VENCIMENTO_SQL} = ?) AS vencendo_hoje_qtd, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        f"  AND p.pago_em IS NULL AND {_VENCIMENTO_SQL} = ?) "
        "  AS vencendo_hoje_centavos, "
        f"(SELECT COUNT(*) {base} AND p.pago_em IS NULL "
        f"  AND {_VENCIMENTO_SQL} < ?) AS atrasados_qtd, "
        f"(SELECT COALESCE(SUM(p.valor_centavos),0) {base}"
        f"  AND p.pago_em IS NULL AND {_VENCIMENTO_SQL} < ?) "
        "  AS atrasados_centavos, "
        f"(SELECT MIN({_VENCIMENTO_SQL}) {base}"
        "  AND p.pago_em IS NULL) AS proximo_vencimento",
        (freelancer_id, freelancer_id, freelancer_id,
         freelancer_id, hoje, freelancer_id, hoje,
         freelancer_id, hoje, freelancer_id, hoje,
         freelancer_id))[0]
    return totais


def _pagamentos_pendentes(db, *, freelancer_id=None, empresa_id=None):
    """Presenças fechadas e não pagas, com diária/empresa/freelancer."""
    filtro = ("p.freelancer_id = ?" if freelancer_id is not None
              else "d.empresa_id = ?")
    return db.query(
        "SELECT p.id AS presenca_id, p.freelancer_id, p.valor_centavos, "
        "d.id AS diaria_id, d.funcao, d.data, d.inicio, d.termino, "
        "d.prazo_pagamento_dias, d.empresa_id, "
        "u.nome AS empresa_nome, f.nome AS freelancer_nome "
        "FROM presencas p JOIN diarias d ON d.id = p.diaria_id "
        "JOIN listas_presenca l ON l.diaria_id = d.id "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "JOIN usuarios f ON f.id = p.freelancer_id "
        f"WHERE {filtro} AND l.status = 'fechada' "
        "AND p.status = 'presente' AND p.pago_em IS NULL "
        f"ORDER BY {_VENCIMENTO_SQL}",
        (freelancer_id if freelancer_id is not None else empresa_id,))


def avisos_pagamento_freelancer(db, freelancer_id, momento=None,
                                gerar_aviso=True):
    """Avisa vencimento hoje/atraso ao abrir o painel (sem cron).

    Chave única por presença+estado+dia evita repetir no mesmo dia;
    retorna True se criou aviso novo (para disparar push)."""
    momento = momento or agora()
    pendentes = _pagamentos_pendentes(db, freelancer_id=freelancer_id)
    criou = False
    for p in pendentes:
        st = status_pagamento(p, presenca_status="presente",
                              lista_status="fechada", momento=momento)
        p["pagamento"] = st
        if not gerar_aviso or st["estado"] not in ("vence_hoje", "atrasado"):
            continue
        valor = f"{p['valor_centavos'] / 100:.2f}".replace(".", ",")
        if st["estado"] == "vence_hoje":
            titulo = f"Pagamento vence hoje: {p['funcao']}"
            mensagem = (f"{p['empresa_nome']} deve pagar R$ {valor} hoje "
                        f"(prazo {st['rotulo_prazo']}).")
        else:
            titulo = f"Pagamento atrasado: {p['funcao']}"
            mensagem = (f"{p['empresa_nome']} está há "
                        f"{st['dias_atraso']} dia(s) atrasada no pagamento "
                        f"de R$ {valor} (venceu em "
                        f"{_data_curta(st['vencimento'])}).")
        criou = notificar(
            db, freelancer_id, f"pagamento_{st['estado']}", titulo,
            mensagem, p["diaria_id"],
            chave=f"pagamento-{st['estado']}:{p['presenca_id']}:"
                  f"{momento.strftime('%Y-%m-%d')}") or criou
    return {"pendentes": pendentes, "criou_aviso": criou}


def avisos_pagamento_empresa(db, empresa_id, momento=None,
                             gerar_aviso=True):
    """Lembra a empresa de pagamentos vencendo hoje/atrasados (sem cron)."""
    momento = momento or agora()
    pendentes = _pagamentos_pendentes(db, empresa_id=empresa_id)
    criou = False
    for p in pendentes:
        st = status_pagamento(p, presenca_status="presente",
                              lista_status="fechada", momento=momento)
        p["pagamento"] = st
        if not gerar_aviso or st["estado"] not in ("vence_hoje", "atrasado"):
            continue
        valor = f"{p['valor_centavos'] / 100:.2f}".replace(".", ",")
        if st["estado"] == "vence_hoje":
            titulo = f"Pagamento vence hoje: {p['funcao']}"
            mensagem = (f"Pague R$ {valor} para {p['freelancer_nome']} "
                        "hoje para cumprir o prazo anunciado.")
        else:
            titulo = f"Pagamento atrasado: {p['funcao']}"
            mensagem = (f"R$ {valor} para {p['freelancer_nome']} venceu "
                        f"em {_data_curta(st['vencimento'])} — "
                        f"{st['dias_atraso']} dia(s) de atraso.")
        criou = notificar(
            db, empresa_id, f"pagamento_{st['estado']}_empresa", titulo,
            mensagem, p["diaria_id"],
            chave=f"pagamento-empresa-{st['estado']}:{p['presenca_id']}:"
                  f"{momento.strftime('%Y-%m-%d')}") or criou
    return {"pendentes": pendentes, "criou_aviso": criou}


def presencas_pendentes_empresa(db, empresa_id, momento=None,
                                gerar_aviso=True):
    """Diárias já iniciadas, com confirmado, cuja lista não fechou.

    Gera lembrete interno uma vez por dia/diária (chave única) quando a
    empresa abre o painel — sem cron, como o resto do sistema."""
    momento = momento or agora()
    pendentes = db.query(
        "SELECT d.id, d.funcao, d.data, d.inicio, "
        "(SELECT COUNT(*) FROM interesses i WHERE i.diaria_id = d.id "
        "  AND i.status = 'confirmado') AS confirmados, "
        "(SELECT COUNT(*) FROM presencas p WHERE p.diaria_id = d.id) "
        "  AS marcados "
        "FROM diarias d "
        "LEFT JOIN listas_presenca l ON l.diaria_id = d.id "
        "WHERE d.empresa_id = ? AND d.status <> 'cancelada' "
        "AND d.inicio <= ? "
        "AND (l.status IS NULL OR l.status = 'aberta') "
        "AND EXISTS (SELECT 1 FROM interesses i WHERE i.diaria_id = d.id "
        "            AND i.status = 'confirmado') "
        "ORDER BY d.inicio", (empresa_id, fmt_dt(momento)))
    if gerar_aviso:
        for p in pendentes:
            notificar(
                db, empresa_id, "presenca_pendente",
                f"Lista de presença pendente: {p['funcao']}",
                f"Marque presente/ausente de todos os "
                f"{p['confirmados']} confirmado(s) e feche a lista "
                "para gerar o pagamento.",
                p["id"],
                chave=f"presenca-pendente:{p['id']}:"
                      f"{momento.strftime('%Y-%m-%d')}")
    return pendentes


# ------------------------------------------------------------------ EU VOU

def eu_vou(db, freelancer_id, diaria_id, momento=None):
    momento = momento or agora()
    diaria = buscar_diaria(db, diaria_id)
    if not diaria:
        raise Erro("diária não encontrada")
    garantir_sem_bloqueio_falta(db, freelancer_id, momento)
    visivel, f, _ = visivel_para(db, diaria, freelancer_id, momento)
    if not visivel:
        mensagens = {
            "oculta": "essa diária ainda não abriu",
            "prioritarios": "essa diária está só para os prioritários da empresa por enquanto",
            "lotada": "as vagas dessa diária já foram confirmadas",
            "pausada": "essa diária está pausada",
            "cancelada": "essa diária foi cancelada",
            "encerrada": "essa diária já começou",
        }
        raise Erro(mensagens.get(f, "diária indisponível"))
    existente = db.query(
        "SELECT * FROM interesses WHERE diaria_id = ? AND freelancer_id = ?",
        (diaria_id, freelancer_id))
    agora_txt = fmt_dt(momento)
    if existente:
        if existente[0]["status"] in ("interessado", "confirmado"):
            raise Erro("você já demonstrou interesse nessa diária")
        if existente[0]["status"] == "nao_confirmado":
            raise Erro("a empresa não confirmou seu interesse nessa diária")
        # desistiu/cancelado: pode manifestar de novo, respeitando a fase atual
        afetadas, _ = db.execute(
            "UPDATE interesses SET status = 'interessado', atualizado_em = ? "
            "WHERE id = ? AND status IN ('desistiu','cancelado') "
            "AND (SELECT COUNT(*) FROM interesses i2 WHERE i2.diaria_id = ? "
            "     AND i2.status = 'confirmado') < "
            "    (SELECT vagas FROM diarias WHERE id = ?) "
            "AND (SELECT status FROM diarias WHERE id = ?) = 'ativa'",
            (agora_txt, existente[0]["id"], diaria_id, diaria_id, diaria_id))
        if not afetadas:
            raise Erro("as vagas dessa diária já foram confirmadas")
    else:
        # INSERT condicional atômico: revalida lotação/status no próprio SQL,
        # e o UNIQUE(diaria, freelancer) barra duplicidade em corrida.
        try:
            afetadas, _ = db.execute(
                "INSERT INTO interesses (diaria_id, freelancer_id, status, criado_em, atualizado_em) "
                "SELECT ?, ?, 'interessado', ?, ? "
                "WHERE (SELECT status FROM diarias WHERE id = ?) = 'ativa' "
                "AND (SELECT COUNT(*) FROM interesses WHERE diaria_id = ? "
                "     AND status = 'confirmado') < "
                "    (SELECT vagas FROM diarias WHERE id = ?)",
                (diaria_id, freelancer_id, agora_txt, agora_txt,
                 diaria_id, diaria_id, diaria_id))
        except Exception as e:
            if "UNIQUE" in str(e).upper() or "unique" in str(e):
                raise Erro("você já demonstrou interesse nessa diária")
            raise
        if not afetadas:
            raise Erro("as vagas dessa diária já foram confirmadas")
    freelancer = buscar_usuario(db, freelancer_id)
    notificar(db, diaria["empresa_id"], "novo_interesse",
              f"Novo interesse: {diaria['funcao']}",
              f"{freelancer['nome']} clicou EU VOU na diária de "
              f"{diaria['data'][8:10]}/{diaria['data'][5:7]}.",
              diaria_id)
    auditar(db, freelancer_id, "eu_vou", str(diaria_id))



def confirmar(db, empresa_id, diaria_id, interesse_id):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    alvo = db.query(
        "SELECT freelancer_id, status FROM interesses "
        "WHERE id = ? AND diaria_id = ?", (interesse_id, diaria_id))
    if alvo and alvo[0]["status"] == "interessado":
        bloqueio = bloqueio_vigente(db, alvo[0]["freelancer_id"])
        if bloqueio:
            raise Erro(
                "esse freelancer está bloqueado por faltas até "
                f"{_data_curta(bloqueio['fim_em'])} — não dá para "
                "confirmar durante o bloqueio")
    # UPDATE atômico com o limite de vagas dentro da condição: mesmo com
    # cliques simultâneos, confirmados nunca passam das vagas.
    afetadas, _ = db.execute(
        "UPDATE interesses SET status = 'confirmado', atualizado_em = ? "
        "WHERE id = ? AND diaria_id = ? AND status = 'interessado' "
        "AND (SELECT COUNT(*) FROM interesses i2 WHERE i2.diaria_id = ? "
        "     AND i2.status = 'confirmado') < "
        "    (SELECT vagas FROM diarias WHERE id = ?) "
        "AND (SELECT status FROM diarias WHERE id = ?) = 'ativa'",
        (fmt_dt(agora()), interesse_id, diaria_id, diaria_id, diaria_id, diaria_id))
    if not afetadas:
        c = contagens(db, diaria_id)
        if c["confirmados"] >= diaria["vagas"]:
            raise Erro("todas as vagas já estão confirmadas")
        raise Erro("interesse não está aguardando confirmação")
    interesse = db.query("SELECT * FROM interesses WHERE id = ?", (interesse_id,))[0]
    notificar(db, interesse["freelancer_id"], "confirmacao",
              f"Você foi confirmado: {diaria['funcao']}",
              f"{diaria['empresa_nome']} confirmou você para "
              f"{diaria['data'][8:10]}/{diaria['data'][5:7]} às {diaria['inicio'][11:16]}.",
              diaria_id)
    auditar(db, empresa_id, "confirmar", f"diaria={diaria_id} interesse={interesse_id}")


def cancelar_confirmacao(db, empresa_id, diaria_id, interesse_id,
                         momento=None):
    """Empresa cancela a confirmação de um freelancer (antes do início
    da diária): a vaga reabre e o freelancer é avisado. Na página da
    portaria ele some da lista automaticamente."""
    momento = momento or agora()
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    if momento >= parse_dt(diaria["inicio"]):
        raise Erro("a diária já começou — use a lista de presença")
    afetadas, _ = db.execute(
        "UPDATE interesses SET status = 'cancelado', atualizado_em = ? "
        "WHERE id = ? AND diaria_id = ? AND status = 'confirmado'",
        (fmt_dt(momento), interesse_id, diaria_id))
    if not afetadas:
        raise Erro("esse freelancer não está confirmado nessa diária")
    interesse = db.query("SELECT * FROM interesses WHERE id = ?",
                         (interesse_id,))[0]
    notificar(db, interesse["freelancer_id"], "cancelamento_confirmacao",
              f"Confirmação cancelada: {diaria['funcao']}",
              f"{diaria['empresa_nome']} cancelou sua confirmação para "
              f"{diaria['data'][8:10]}/{diaria['data'][5:7]} às "
              f"{diaria['inicio'][11:16]}. A vaga reabriu.",
              diaria_id)
    auditar(db, empresa_id, "cancelar_confirmacao",
            f"diaria={diaria_id} interesse={interesse_id}")

def nao_confirmar(db, empresa_id, diaria_id, interesse_id):
    diaria = diaria_da_empresa(db, empresa_id, diaria_id)
    afetadas, _ = db.execute(
        "UPDATE interesses SET status = 'nao_confirmado', atualizado_em = ? "
        "WHERE id = ? AND diaria_id = ? AND status = 'interessado'",
        (fmt_dt(agora()), interesse_id, diaria_id))
    if not afetadas:
        raise Erro("interesse não está aguardando confirmação")
    interesse = db.query("SELECT * FROM interesses WHERE id = ?", (interesse_id,))[0]
    notificar(db, interesse["freelancer_id"], "nao_confirmacao",
              f"Não confirmado: {diaria['funcao']}",
              f"{diaria['empresa_nome']} não confirmou seu interesse dessa vez.",
              diaria_id)
    auditar(db, empresa_id, "nao_confirmar", f"diaria={diaria_id} interesse={interesse_id}")


def desistir(db, freelancer_id, diaria_id, momento=None):
    momento = momento or agora()
    diaria = buscar_diaria(db, diaria_id)
    if not diaria:
        raise Erro("diária não encontrada")
    if momento >= parse_dt(diaria["inicio"]):
        raise Erro("não dá para desistir depois do início da diária")
    afetadas, _ = db.execute(
        "UPDATE interesses SET status = 'desistiu', atualizado_em = ? "
        "WHERE diaria_id = ? AND freelancer_id = ? "
        "AND status IN ('interessado','confirmado')",
        (fmt_dt(momento), diaria_id, freelancer_id))
    if not afetadas:
        raise Erro("você não tem interesse ativo nessa diária")
    freelancer = buscar_usuario(db, freelancer_id)
    notificar(db, diaria["empresa_id"], "desistencia",
              f"Desistência: {diaria['funcao']}",
              f"{freelancer['nome']} desistiu da diária de "
              f"{diaria['data'][8:10]}/{diaria['data'][5:7]}. A vaga reabriu.",
              diaria_id)
    auditar(db, freelancer_id, "desistir", str(diaria_id))


def interessados_da_diaria(db, empresa_id, diaria_id):
    """Telefone só aparece aqui: para a empresa dona, de quem clicou EU VOU."""
    diaria_da_empresa(db, empresa_id, diaria_id)
    return db.query(
        "SELECT i.*, u.nome AS freelancer_nome, u.telefone AS freelancer_telefone, "
        "u.cidade AS freelancer_cidade, "
        "CASE WHEN i.status = 'confirmado' THEN u.chave_pix END "
        "AS freelancer_chave_pix, "
        "CASE WHEN i.status = 'confirmado' THEN u.chave_pix_tipo END "
        "AS freelancer_chave_pix_tipo, "
        "(im.usuario_id IS NOT NULL) AS freelancer_tem_foto, "
        "im.atualizado_em AS freelancer_foto_em, "
        "EXISTS (SELECT 1 FROM prioritarios p WHERE p.empresa_id = ? "
        "        AND p.freelancer_id = i.freelancer_id) AS prioritario, "
        "pr.status AS presenca_status, pr.pago_em, "
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "  WHERE p.freelancer_id = i.freelancer_id "
        "    AND l.status = 'fechada' AND p.status = 'presente') "
        "  AS freelancer_presencas, "
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "  WHERE p.freelancer_id = i.freelancer_id "
        "    AND l.status = 'fechada' AND p.status = 'ausente') "
        "  AS freelancer_faltas, "
        "(SELECT MAX(b.fim_em) FROM bloqueios_falta b "
        "  WHERE b.freelancer_id = i.freelancer_id "
        "    AND b.desbloqueado_em IS NULL AND b.inicio_em <= ? "
        "    AND b.fim_em > ?) AS freelancer_bloqueio_ate, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "freelancer_reputacao_media").replace(
            "reputacao_qtd", "freelancer_reputacao_qtd") + " "
        "FROM interesses i JOIN usuarios u ON u.id = i.freelancer_id "
        "LEFT JOIN imagens_perfil im ON im.usuario_id = u.id "
        "LEFT JOIN presencas pr ON pr.diaria_id = i.diaria_id "
        "  AND pr.freelancer_id = i.freelancer_id "
        "WHERE i.diaria_id = ? ORDER BY i.criado_em",
        (empresa_id, fmt_dt(agora()), fmt_dt(agora()), diaria_id))


def quem_vai_empresa(db, empresa_id, momento=None):
    """Visão do dia da empresa: diárias ativas de hoje e amanhã com quem
    já confirmou (vai trabalhar) e quem pediu pra ir (EU VOU aguardando).

    Uma consulta só. Telefone/foto só de quem clicou EU VOU numa diária
    desta empresa (filtro por empresa_id) — isolamento de sempre.
    Retorna lista de dias: [{data, rotulo, diarias: [{..., confirmados:
    [...], pedidos: [...]}]}] só com dias que têm diária ativa.
    """
    momento = momento or agora()
    hoje = momento.date()
    dias = [(hoje, "Hoje"), (hoje + timedelta(days=1), "Amanhã")]
    linhas = db.query(
        "SELECT d.id AS diaria_id, d.funcao, d.data, d.inicio, d.termino, "
        "d.vagas, d.cidade, i.id AS interesse_id, i.status, "
        "i.criado_em, i.atualizado_em, i.freelancer_id, "
        "u.nome AS freelancer_nome, u.telefone AS freelancer_telefone, "
        "CASE WHEN i.status = 'confirmado' THEN u.chave_pix END "
        "AS freelancer_chave_pix, "
        "CASE WHEN i.status = 'confirmado' THEN u.chave_pix_tipo END "
        "AS freelancer_chave_pix_tipo, "
        "(im.usuario_id IS NOT NULL) AS freelancer_tem_foto, "
        "im.atualizado_em AS freelancer_foto_em, "
        "(SELECT MAX(b.fim_em) FROM bloqueios_falta b "
        "  WHERE b.freelancer_id = i.freelancer_id "
        "    AND b.desbloqueado_em IS NULL AND b.inicio_em <= ? "
        "    AND b.fim_em > ?) AS freelancer_bloqueio_ate, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "freelancer_reputacao_media").replace(
            "reputacao_qtd", "freelancer_reputacao_qtd") + " "
        "FROM diarias d "
        "LEFT JOIN interesses i ON i.diaria_id = d.id "
        "  AND i.status IN ('confirmado', 'interessado') "
        "LEFT JOIN usuarios u ON u.id = i.freelancer_id "
        "LEFT JOIN imagens_perfil im ON im.usuario_id = u.id "
        "WHERE d.empresa_id = ? AND d.status = 'ativa' "
        "  AND d.data IN (?, ?) "
        "ORDER BY d.data, d.inicio, i.status DESC, i.criado_em",
        (fmt_dt(momento), fmt_dt(momento), empresa_id,
         dias[0][0].isoformat(), dias[1][0].isoformat()))
    por_dia = {d.isoformat(): {"data": d.isoformat(), "rotulo": rotulo,
                               "diarias": {}} for d, rotulo in dias}
    for l in linhas:
        dia = por_dia[l["data"]]
        diaria = dia["diarias"].setdefault(l["diaria_id"], {
            "id": l["diaria_id"], "funcao": l["funcao"], "data": l["data"],
            "inicio": l["inicio"], "termino": l["termino"],
            "vagas": l["vagas"], "cidade": l["cidade"],
            "confirmados": [], "pedidos": []})
        if l["interesse_id"] is None:
            continue
        pessoa = {k: l[k] for k in (
            "interesse_id", "status", "criado_em", "atualizado_em",
            "freelancer_id", "freelancer_nome", "freelancer_telefone",
            "freelancer_chave_pix", "freelancer_chave_pix_tipo",
            "freelancer_tem_foto", "freelancer_foto_em",
            "freelancer_bloqueio_ate", "freelancer_reputacao_media",
            "freelancer_reputacao_qtd")}
        chave = "confirmados" if l["status"] == "confirmado" else "pedidos"
        diaria[chave].append(pessoa)
    resultado = []
    for d, _rotulo in dias:
        dia = por_dia[d.isoformat()]
        if dia["diarias"]:
            dia["diarias"] = list(dia["diarias"].values())
            resultado.append(dia)
    return resultado


# ------------------------------------------------------- listagens / telas

def diarias_da_empresa(db, empresa_id):
    """Uma consulta só: contagens por subconsulta (antes era 1 + N)."""
    diarias = db.query(
        "SELECT d.*, u.nome AS empresa_nome, "
        "(i.usuario_id IS NOT NULL) AS empresa_tem_logo, "
        "i.atualizado_em AS empresa_logo_em, "
        "(SELECT COUNT(*) FROM interesses x WHERE x.diaria_id = d.id "
        " AND x.status = 'interessado') AS n_interessados, "
        "(SELECT COUNT(*) FROM interesses x WHERE x.diaria_id = d.id "
        " AND x.status = 'confirmado') AS n_confirmados "
        "FROM diarias d "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "LEFT JOIN imagens_perfil i ON i.usuario_id = u.id "
        "WHERE d.empresa_id = ? ORDER BY d.data, d.inicio", (empresa_id,))
    for d in diarias:
        d["contagens"] = {"interessados": d.pop("n_interessados"),
                          "confirmados": d.pop("n_confirmados"),
                          "nao_confirmados": 0, "desistiram": 0}
        d["fase"] = fase(d, d["contagens"]["confirmados"])
    return diarias


def diarias_disponiveis(db, freelancer_id, filtros=None, momento=None,
                        gerar_avisos=True):
    """Diárias visíveis para o freelancer agora + gera notificações de
    liberação (prioritária/geral) uma única vez por usuário/diária/fase.
    gerar_avisos=False (HEAD) só lê, sem gravar notificação.

    Uma consulta só traz contagens, prioritário, meu status e reputação
    da empresa (antes eram 1 + 3 por diária — o gargalo no Turso).
    """
    momento = momento or agora()
    filtros = filtros or {}
    diarias = db.query(
        "SELECT d.*, u.nome AS empresa_nome, "
        "(i.usuario_id IS NOT NULL) AS empresa_tem_logo, "
        "i.atualizado_em AS empresa_logo_em, "
        "(SELECT COUNT(*) FROM interesses x WHERE x.diaria_id = d.id "
        " AND x.status = 'interessado') AS n_interessados, "
        "(SELECT COUNT(*) FROM interesses x WHERE x.diaria_id = d.id "
        " AND x.status = 'confirmado') AS n_confirmados, "
        "EXISTS (SELECT 1 FROM prioritarios p WHERE p.empresa_id = d.empresa_id "
        "        AND p.freelancer_id = ?) AS prioritario, "
        "(SELECT status FROM interesses x WHERE x.diaria_id = d.id "
        " AND x.freelancer_id = ?) AS meu_status, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "empresa_reputacao_media").replace(
            "reputacao_qtd", "empresa_reputacao_qtd")
        + " FROM diarias d "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "LEFT JOIN imagens_perfil i ON i.usuario_id = u.id "
        "WHERE d.status = 'ativa' AND d.inicio > ? ORDER BY d.data, d.inicio",
        (freelancer_id, freelancer_id, fmt_dt(momento)))
    resultado = []
    for d in diarias:
        c = {"interessados": d.pop("n_interessados"),
             "confirmados": d.pop("n_confirmados"),
             "nao_confirmados": 0, "desistiram": 0}
        f = fase(d, c["confirmados"], momento)
        prioritario = bool(d["prioritario"])
        if gerar_avisos and f == "prioritarios" and prioritario:
            notificar(db, freelancer_id, "liberacao_prioritaria",
                      f"Abriu pra você primeiro: {d['funcao']}",
                      f"{d['empresa_nome']} liberou a diária de "
                      f"{d['data'][8:10]}/{d['data'][5:7]} para os prioritários.",
                      d["id"], chave=f"lib-pri:{freelancer_id}:{d['id']}")
        elif gerar_avisos and f == "geral":
            notificar(db, freelancer_id, "liberacao_geral",
                      f"Nova diária disponível: {d['funcao']}",
                      f"{d['empresa_nome']} abriu vagas para "
                      f"{d['data'][8:10]}/{d['data'][5:7]}.",
                      d["id"], chave=f"lib-geral:{freelancer_id}:{d['id']}")
        visivel = f == "geral" or (f == "prioritarios" and prioritario)
        if not visivel:
            continue
        if filtros.get("cidade") and filtros["cidade"].lower() not in (d["cidade"] or "").lower():
            continue
        if filtros.get("categoria") and d["categoria"] != filtros["categoria"]:
            continue
        if filtros.get("data") and d["data"] != filtros["data"]:
            continue
        if filtros.get("valor_min") and d["valor_centavos"] < filtros["valor_min"]:
            continue
        if filtros.get("valor_max") and d["valor_centavos"] > filtros["valor_max"]:
            continue
        if filtros.get("prazo_max") is not None and \
                int(d.get("prazo_pagamento_dias") or 0) > filtros["prazo_max"]:
            continue
        d["contagens"] = c
        d["fase"] = f
        d["prioritario"] = prioritario
        d["vagas_restantes"] = max(0, d["vagas"] - c["confirmados"])
        resultado.append(d)
    return resultado


def minhas_diarias(db, freelancer_id, momento=None):
    linhas = db.query(
        "SELECT i.status AS meu_status, i.criado_em AS interesse_em, d.*, "
        "u.nome AS empresa_nome, "
        "(im.usuario_id IS NOT NULL) AS empresa_tem_logo, "
        "im.atualizado_em AS empresa_logo_em, "
        + _REPUTACAO.format(alias="u").replace(
            "reputacao_media", "empresa_reputacao_media").replace(
            "reputacao_qtd", "empresa_reputacao_qtd")
        + ", (SELECT estrelas FROM avaliacoes a WHERE a.diaria_id = d.id "
        "    AND a.avaliador_id = ?) AS minha_avaliacao, "
        "(SELECT comentario FROM avaliacoes a WHERE a.diaria_id = d.id "
        "    AND a.avaliador_id = ?) AS meu_comentario, "
        "pr.status AS presenca_status, "
        "pr.valor_centavos AS presenca_valor_centavos, pr.pago_em, "
        "pr.recebimento_confirmado_em, "
        "l.status AS lista_status "
        "FROM interesses i "
        "JOIN diarias d ON d.id = i.diaria_id "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "LEFT JOIN imagens_perfil im ON im.usuario_id = u.id "
        "LEFT JOIN presencas pr ON pr.diaria_id = d.id "
        "  AND pr.freelancer_id = i.freelancer_id "
        "LEFT JOIN listas_presenca l ON l.diaria_id = d.id "
        "WHERE i.freelancer_id = ? ORDER BY d.data DESC, d.inicio DESC",
        (freelancer_id, freelancer_id, freelancer_id))
    grupos = {"aguardando": [], "confirmadas": [], "encerradas": []}
    for l in linhas:
        l["pagamento"] = status_pagamento(
            l, meu_status=l["meu_status"],
            presenca_status=l.get("presenca_status"),
            lista_status=l.get("lista_status"), pago_em=l.get("pago_em"),
            recebimento_confirmado_em=l.get("recebimento_confirmado_em"),
            momento=momento)
        if l["meu_status"] == "interessado":
            grupos["aguardando"].append(l)
        elif l["meu_status"] == "confirmado":
            grupos["confirmadas"].append(l)
        else:
            grupos["encerradas"].append(l)
    return grupos


def notificacoes_do_usuario(db, usuario_id, limite=50):
    return db.query(
        "SELECT * FROM notificacoes WHERE usuario_id = ? "
        "ORDER BY id DESC LIMIT ?", (usuario_id, limite))


def nao_lidas(db, usuario_id):
    linhas = db.query(
        "SELECT COUNT(*) AS n FROM notificacoes WHERE usuario_id = ? AND lida = 0",
        (usuario_id,))
    return linhas[0]["n"] if linhas else 0


def marcar_notificacoes_lidas(db, usuario_id):
    db.execute("UPDATE notificacoes SET lida = 1 WHERE usuario_id = ?", (usuario_id,))


def categorias_ativas(db):
    return [l["nome"] for l in db.query(
        "SELECT nome FROM categorias WHERE ativa = 1 ORDER BY nome")]


# --------------------------------------------------------------- avaliações

def avaliacao_liberada(diaria, momento=None):
    """Avaliar só depois do término: antes vira retaliação/pressão."""
    return (momento or agora()) >= parse_dt(diaria["termino"])


def avaliar(db, avaliador, diaria_id, estrelas, comentario="", momento=None):
    """Empresa avalia freelancer confirmado e vice-versa, após o término.

    Uma avaliação por diária por lado; reavaliar edita a própria (criação e
    edição registradas). Ninguém apaga/edita avaliação alheia: a linha é
    sempre (diaria, avaliador da sessão). Tudo salvo no banco.
    """
    momento = momento or agora()
    try:
        estrelas = int(estrelas)
    except (TypeError, ValueError):
        estrelas = 0
    if estrelas < 1 or estrelas > 5:
        raise Erro("escolha de 1 a 5 estrelas")
    comentario = (comentario or "").strip()[:500]
    diaria = buscar_diaria(db, diaria_id)
    if not diaria:
        raise Erro("diária não encontrada")
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não recebe avaliação")
    if not avaliacao_liberada(diaria, momento):
        raise Erro("a avaliação libera depois do término da diária "
                   f"({diaria['data'][8:10]}/{diaria['data'][5:7]} "
                   f"às {diaria['termino'][11:16]})")
    if avaliador["tipo"] == "empresa":
        # Empresa avalia um freelancer específico: avaliar_freelancer().
        raise Erro("escolha o freelancer confirmado para avaliar")
    # Freelancer avalia a empresa da diária em que foi confirmado.
    interesse = db.query(
        "SELECT status FROM interesses WHERE diaria_id = ? AND freelancer_id = ?",
        (diaria_id, avaliador["id"]))
    if not interesse or interesse[0]["status"] != "confirmado":
        raise Erro("só quem foi confirmado e trabalhou pode avaliar")
    return _gravar_avaliacao(db, diaria, avaliador["id"],
                             diaria["empresa_id"], estrelas, comentario, momento)


def avaliar_freelancer(db, empresa, diaria_id, freelancer_id, estrelas,
                       comentario="", momento=None):
    momento = momento or agora()
    try:
        estrelas = int(estrelas)
    except (TypeError, ValueError):
        estrelas = 0
    if estrelas < 1 or estrelas > 5:
        raise Erro("escolha de 1 a 5 estrelas")
    diaria = diaria_da_empresa(db, empresa["id"], diaria_id)
    if diaria["status"] == "cancelada":
        raise Erro("diária cancelada não recebe avaliação")
    if not avaliacao_liberada(diaria, momento):
        raise Erro("a avaliação libera depois do término da diária")
    interesse = db.query(
        "SELECT status FROM interesses WHERE diaria_id = ? AND freelancer_id = ?",
        (diaria_id, freelancer_id))
    if not interesse or interesse[0]["status"] != "confirmado":
        raise Erro("só dá para avaliar freelancer confirmado nesta diária")
    return _gravar_avaliacao(db, diaria, empresa["id"], freelancer_id,
                             estrelas, (comentario or "").strip()[:500], momento)


def _gravar_avaliacao(db, diaria, avaliador_id, avaliado_id, estrelas,
                      comentario, momento):
    if avaliador_id == avaliado_id:
        raise Erro("não dá para avaliar a si mesmo")
    agora_txt = fmt_dt(momento)
    existente = db.query(
        "SELECT id, oculta FROM avaliacoes WHERE diaria_id = ? AND avaliador_id = ?",
        (diaria["id"], avaliador_id))
    if existente:
        # Editar a própria: se o admin ocultou, continua oculta.
        db.execute(
            "UPDATE avaliacoes SET estrelas = ?, comentario = ?, "
            "atualizado_em = ? WHERE id = ?",
            (estrelas, comentario, agora_txt, existente[0]["id"]))
        acao = "avaliacao_editada"
    else:
        db.execute(
            "INSERT INTO avaliacoes (diaria_id, avaliador_id, avaliado_id, "
            "estrelas, comentario, criado_em, atualizado_em) "
            "VALUES (?,?,?,?,?,?,?)",
            (diaria["id"], avaliador_id, avaliado_id, estrelas, comentario,
             agora_txt, agora_txt))
        acao = "avaliacao_criada"
    # Auditoria sem o conteúdo: só quem, qual diária, quantas estrelas.
    auditar(db, avaliador_id, acao,
            f"diaria={diaria['id']} avaliado={avaliado_id} estrelas={estrelas}")
    notificar(db, avaliado_id, "avaliacao_recebida",
              f"Você recebeu uma avaliação: {estrelas} estrela(s)",
              f"Referente à diária {diaria['funcao']} de "
              f"{diaria['data'][8:10]}/{diaria['data'][5:7]}.",
              diaria["id"])
    return True


def reputacao(db, usuario_id):
    linhas = db.query(
        "SELECT AVG(estrelas) AS media, COUNT(*) AS qtd FROM avaliacoes "
        "WHERE avaliado_id = ? AND oculta = 0", (usuario_id,))
    linha = linhas[0] if linhas else {"media": None, "qtd": 0}
    return {"media": linha["media"], "qtd": linha["qtd"] or 0}


def avaliacoes_recebidas(db, usuario_id, limite=10):
    """Comentários recentes visíveis (ocultas pelo admin não aparecem)."""
    return db.query(
        "SELECT a.estrelas, a.comentario, a.criado_em, a.atualizado_em, "
        "u.nome AS avaliador_nome, d.funcao FROM avaliacoes a "
        "JOIN usuarios u ON u.id = a.avaliador_id "
        "JOIN diarias d ON d.id = a.diaria_id "
        "WHERE a.avaliado_id = ? AND a.oculta = 0 "
        "ORDER BY a.id DESC LIMIT ?", (usuario_id, limite))


def avaliacoes_da_diaria(db, diaria_id):
    return db.query(
        "SELECT a.*, u.nome AS avaliador_nome, v.nome AS avaliado_nome "
        "FROM avaliacoes a JOIN usuarios u ON u.id = a.avaliador_id "
        "JOIN usuarios v ON v.id = a.avaliado_id "
        "WHERE a.diaria_id = ? ORDER BY a.id", (diaria_id,))


def ocultar_avaliacao(db, avaliacao_id, ocultar=True):
    afetadas, _ = db.execute(
        "UPDATE avaliacoes SET oculta = ? WHERE id = ?",
        (1 if ocultar else 0, avaliacao_id))
    if not afetadas:
        raise Erro("avaliação não encontrada")
    auditar(db, "admin", "avaliacao_ocultada" if ocultar else "avaliacao_reexibida",
            str(avaliacao_id))


# ------------------------------------------------------------ Web Push (PWA)

def salvar_assinatura_push(db, usuario_id, endpoint, p256dh="", auth=""):
    endpoint = (endpoint or "").strip()
    if not endpoint.startswith("https://") or len(endpoint) > 1000:
        raise Erro("assinatura de notificação inválida")
    agora_txt = fmt_dt(agora())
    db.execute(
        "INSERT INTO push_assinaturas (usuario_id, endpoint, p256dh, auth, "
        "criado_em, atualizado_em) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(endpoint) DO UPDATE SET usuario_id = excluded.usuario_id, "
        "p256dh = excluded.p256dh, auth = excluded.auth, "
        "atualizado_em = excluded.atualizado_em",
        (usuario_id, endpoint, (p256dh or "")[:200], (auth or "")[:100],
         agora_txt, agora_txt))
    # Auditoria sem endpoint/chaves — só o evento.
    auditar(db, usuario_id, "push_ativado")
    return True


def remover_assinatura_push(db, usuario_id, endpoint):
    afetadas, _ = db.execute(
        "DELETE FROM push_assinaturas WHERE usuario_id = ? AND endpoint = ?",
        (usuario_id, (endpoint or "").strip()))
    if afetadas:
        auditar(db, usuario_id, "push_desativado")
    return bool(afetadas)


def assinaturas_push(db, usuario_id):
    return db.query(
        "SELECT endpoint, p256dh, auth FROM push_assinaturas "
        "WHERE usuario_id = ?", (usuario_id,))


def remover_assinatura_morta(db, endpoint):
    """Push service respondeu 404/410: assinatura morreu, apaga."""
    db.execute("DELETE FROM push_assinaturas WHERE endpoint = ?", (endpoint,))


# ------------------------------------------------------------- históricos
# Histórico para todos, sempre do banco e com limite sensato:
# - empresa: quem trabalhou em cada dia (presenças em lista fechada),
#   faltas no dia, diárias publicadas, totais e filtro período/busca;
# - freelancer: tudo o que ele fez/pediu, com empresa, pagamento e
#   avaliações, faltas/bloqueios e totais;
# - empresa x freelancer: só o contexto das diárias daquela empresa
#   (privacidade: nada do histórico dele em outras empresas);
# - admin: consulta o histórico de qualquer usuário.
# Consultas agregadas (totais numa só) + lista limitada: nada de N+1.

LIMITE_HISTORICO = 200


def _desde_periodo(periodo_dias, momento):
    """Data mínima (ISO) do filtro de período; None = tudo."""
    try:
        dias = int(periodo_dias)
    except (TypeError, ValueError):
        dias = 0
    if dias <= 0:
        return None
    return ((momento or agora()).date() - timedelta(days=dias)).isoformat()


def _anotar_pagamento(itens, momento):
    for item in itens:
        item["pagamento"] = status_pagamento(
            item,
            meu_status=item.get("interesse_status") or "confirmado",
            presenca_status=item.get("presenca_status"),
            lista_status=item.get("lista_status"),
            pago_em=item.get("pago_em"),
            recebimento_confirmado_em=item.get("recebido_em"),
            momento=momento)
    return itens


def historico_empresa(db, empresa_id, periodo_dias=0, busca="",
                      limite=LIMITE_HISTORICO, momento=None):
    """Histórico completo da empresa, agrupado por dia.

    `dias`: cada data com quem trabalhou (presente), quem faltou,
    função, valor, prazo/status do pagamento e avaliações dos dois
    lados. `diarias`: publicadas no período com confirmados/presenças.
    `totais`: diárias, mão de obra, presenças, faltas, pago e a pagar.
    """
    momento = momento or agora()
    desde = _desde_periodo(periodo_dias, momento)
    busca = (busca or "").strip()
    cond = ["d.empresa_id = ?", "l.status = 'fechada'"]
    params = [empresa_id]
    if desde:
        cond.append("d.data >= ?")
        params.append(desde)
    if busca:
        cond.append("LOWER(f.nome) LIKE ?")
        params.append("%" + busca.lower() + "%")
    itens = db.query(
        "SELECT p.id AS presenca_id, p.status AS presenca_status, "
        "p.valor_centavos, p.pago_em, p.recebimento_confirmado_em AS recebido_em, p.freelancer_id, "
        "f.nome AS freelancer_nome, f.chave_pix AS freelancer_chave_pix, "
        "f.chave_pix_tipo AS freelancer_chave_pix_tipo, "
        "EXISTS (SELECT 1 FROM imagens_perfil m WHERE m.usuario_id = f.id) "
        "AS freelancer_tem_imagem, "
        "(SELECT m.atualizado_em FROM imagens_perfil m WHERE m.usuario_id = f.id) "
        "AS freelancer_imagem_em, "
        "d.id AS diaria_id, d.funcao, d.categoria, d.data, d.inicio, "
        "d.termino AS fim, d.valor_centavos AS diaria_valor_centavos, "
        "d.prazo_pagamento_dias, d.status AS diaria_status, "
        "l.status AS lista_status, "
        "(SELECT a.estrelas FROM avaliacoes a WHERE a.diaria_id = d.id "
        "AND a.avaliador_id = d.empresa_id AND a.avaliado_id = f.id "
        "AND a.oculta = 0) AS avaliacao_dada, "
        "(SELECT a.estrelas FROM avaliacoes a WHERE a.diaria_id = d.id "
        "AND a.avaliador_id = f.id AND a.avaliado_id = d.empresa_id "
        "AND a.oculta = 0) AS avaliacao_recebida "
        "FROM presencas p "
        "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "JOIN diarias d ON d.id = p.diaria_id "
        "JOIN usuarios f ON f.id = p.freelancer_id "
        "WHERE " + " AND ".join(cond) +
        " ORDER BY d.data DESC, d.inicio DESC, f.nome LIMIT ?",
        tuple(params) + (limite,))
    _anotar_pagamento(itens, momento)
    dias = []
    por_data = {}
    for item in itens:
        grupo = por_data.get(item["data"])
        if grupo is None:
            grupo = {"data": item["data"], "itens": [], "presentes": 0,
                     "ausentes": 0, "total_centavos": 0}
            por_data[item["data"]] = grupo
            dias.append(grupo)
        grupo["itens"].append(item)
        if item["presenca_status"] == "presente":
            grupo["presentes"] += 1
            grupo["total_centavos"] += item["valor_centavos"]
        else:
            grupo["ausentes"] += 1
    cond_d = ["d.empresa_id = ?"]
    params_d = [empresa_id]
    if desde:
        cond_d.append("d.data >= ?")
        params_d.append(desde)
    diarias = db.query(
        "SELECT d.id, d.funcao, d.categoria, d.data, d.inicio, d.termino AS fim, "
        "d.valor_centavos, d.vagas, d.status, d.prazo_pagamento_dias, "
        "(SELECT COUNT(*) FROM interesses i WHERE i.diaria_id = d.id "
        "AND i.status = 'confirmado') AS confirmados, "
        "(SELECT COUNT(*) FROM presencas p WHERE p.diaria_id = d.id "
        "AND p.status = 'presente') AS presentes, "
        "(SELECT COUNT(*) FROM presencas p WHERE p.diaria_id = d.id "
        "AND p.status = 'ausente') AS ausentes "
        "FROM diarias d WHERE " + " AND ".join(cond_d) +
        " ORDER BY d.data DESC, d.inicio DESC LIMIT ?",
        tuple(params_d) + (limite,))
    totais = db.query(
        "SELECT "
        "(SELECT COUNT(*) FROM diarias d WHERE d.empresa_id = ?) "
        "AS diarias_publicadas, "
        "(SELECT COUNT(*) FROM interesses i JOIN diarias d "
        "ON d.id = i.diaria_id WHERE d.empresa_id = ? "
        "AND i.status = 'confirmado') AS mao_de_obra, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' THEN 1 ELSE 0 END), 0) "
        "AS presencas, "
        "COALESCE(SUM(CASE WHEN p.status = 'ausente' THEN 1 ELSE 0 END), 0) "
        "AS faltas, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' "
        "AND p.pago_em IS NOT NULL THEN p.valor_centavos ELSE 0 END), 0) "
        "AS pago_centavos, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' "
        "AND p.pago_em IS NULL THEN p.valor_centavos ELSE 0 END), 0) "
        "AS a_pagar_centavos, "
        "COUNT(DISTINCT CASE WHEN p.status = 'presente' "
        "THEN p.freelancer_id END) AS freelancers_distintos "
        "FROM presencas p "
        "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "JOIN diarias d ON d.id = p.diaria_id "
        "WHERE d.empresa_id = ? AND l.status = 'fechada'",
        (empresa_id, empresa_id, empresa_id))[0]
    return {"dias": dias, "diarias": diarias, "totais": totais,
            "periodo_dias": periodo_dias, "busca": busca}


def historico_freelancer(db, freelancer_id, periodo_dias=0, busca="",
                         limite=LIMITE_HISTORICO, momento=None,
                         empresa_id=None):
    """Histórico completo do freelancer: interesses/confirmações
    passadas e presentes, presenças/faltas, pagamento e prazo,
    avaliações, bloqueios e totais (feitas, recebido, a receber,
    comparecimento)."""
    momento = momento or agora()
    desde = _desde_periodo(periodo_dias, momento)
    busca = (busca or "").strip()
    cond = ["i.freelancer_id = ?"]
    params = [freelancer_id]
    if empresa_id:
        cond.append("d.empresa_id = ?")
        params.append(empresa_id)
    if desde:
        cond.append("d.data >= ?")
        params.append(desde)
    if busca:
        cond.append("LOWER(u.nome) LIKE ?")
        params.append("%" + busca.lower() + "%")
    itens = db.query(
        "SELECT i.id AS interesse_id, i.status AS interesse_status, "
        "i.criado_em AS interesse_em, "
        "d.id AS diaria_id, d.empresa_id, d.funcao, d.categoria, "
        "d.data, d.inicio, d.termino AS fim, d.local, d.cidade, "
        "d.valor_centavos AS diaria_valor_centavos, "
        "d.prazo_pagamento_dias, d.status AS diaria_status, "
        "u.nome AS empresa_nome, "
        "EXISTS (SELECT 1 FROM imagens_perfil m WHERE m.usuario_id = u.id) "
        "AS empresa_tem_imagem, "
        "(SELECT m.atualizado_em FROM imagens_perfil m WHERE m.usuario_id = u.id) "
        "AS empresa_imagem_em, "
        "p.id AS presenca_id, p.status AS presenca_status, "
        "p.valor_centavos, p.pago_em, p.recebimento_confirmado_em AS recebido_em, "
        "l.status AS lista_status, "
        "(SELECT a.estrelas FROM avaliacoes a WHERE a.diaria_id = d.id "
        "AND a.avaliador_id = i.freelancer_id "
        "AND a.avaliado_id = d.empresa_id AND a.oculta = 0) "
        "AS avaliacao_dada, "
        "(SELECT a.estrelas FROM avaliacoes a WHERE a.diaria_id = d.id "
        "AND a.avaliador_id = d.empresa_id "
        "AND a.avaliado_id = i.freelancer_id AND a.oculta = 0) "
        "AS avaliacao_recebida "
        "FROM interesses i "
        "JOIN diarias d ON d.id = i.diaria_id "
        "JOIN usuarios u ON u.id = d.empresa_id "
        "LEFT JOIN presencas p ON p.diaria_id = d.id "
        "AND p.freelancer_id = i.freelancer_id "
        "LEFT JOIN listas_presenca l ON l.diaria_id = d.id "
        "WHERE " + " AND ".join(cond) +
        " ORDER BY d.data DESC, d.inicio DESC LIMIT ?",
        tuple(params) + (limite,))
    for item in itens:
        # status_pagamento espera valor da presença; sem presença usa
        # o valor da diária para a previsão fazer sentido.
        if item.get("valor_centavos") is None:
            item["valor_centavos"] = item["diaria_valor_centavos"]
    _anotar_pagamento(itens, momento)
    totais = db.query(
        "SELECT "
        "(SELECT COUNT(*) FROM interesses i WHERE i.freelancer_id = ?) "
        "AS interesses, "
        "(SELECT COUNT(*) FROM interesses i WHERE i.freelancer_id = ? "
        "AND i.status = 'confirmado') AS confirmacoes, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' THEN 1 ELSE 0 END), 0) "
        "AS presencas, "
        "COALESCE(SUM(CASE WHEN p.status = 'ausente' THEN 1 ELSE 0 END), 0) "
        "AS faltas, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' "
        "AND p.pago_em IS NOT NULL THEN p.valor_centavos ELSE 0 END), 0) "
        "AS recebido_centavos, "
        "COALESCE(SUM(CASE WHEN p.status = 'presente' "
        "AND p.pago_em IS NULL THEN p.valor_centavos ELSE 0 END), 0) "
        "AS a_receber_centavos "
        "FROM presencas p "
        "JOIN listas_presenca l ON l.diaria_id = p.diaria_id "
        "JOIN diarias d ON d.id = p.diaria_id "
        "WHERE p.freelancer_id = ? AND l.status = 'fechada'",
        (freelancer_id, freelancer_id, freelancer_id))[0]
    marcadas = totais["presencas"] + totais["faltas"]
    totais["comparecimento_pct"] = (
        round(100.0 * totais["presencas"] / marcadas) if marcadas else None)
    bloqueios = db.query(
        "SELECT * FROM bloqueios_falta WHERE freelancer_id = ? "
        "ORDER BY id DESC LIMIT 20", (freelancer_id,))
    return {"itens": itens, "totais": totais, "bloqueios": bloqueios,
            "faltas": resumo_faltas(db, freelancer_id, momento),
            "periodo_dias": periodo_dias, "busca": busca}


def historico_freelancer_na_empresa(db, empresa_id, freelancer_id,
                                    momento=None):
    """Histórico do freelancer SÓ nas diárias desta empresa.

    Privacidade: se ele nunca teve interesse/confirmação aqui, é como
    se não existisse para a empresa (Erro) — nada de outras empresas.
    """
    momento = momento or agora()
    relacao = db.query(
        "SELECT COUNT(*) AS n FROM interesses i "
        "JOIN diarias d ON d.id = i.diaria_id "
        "WHERE d.empresa_id = ? AND i.freelancer_id = ?",
        (empresa_id, freelancer_id))[0]["n"]
    if not relacao:
        raise Erro("freelancer sem histórico nesta empresa")
    # Chave Pix só se ele já foi confirmado numa diária desta empresa
    # (mesma trava do Quem vai: pedido aguardando não libera a chave).
    freelancer = db.query(
        "SELECT u.id, u.nome, u.cidade, "
        "CASE WHEN EXISTS (SELECT 1 FROM interesses i "
        "  JOIN diarias d ON d.id = i.diaria_id "
        "  WHERE d.empresa_id = ? AND i.freelancer_id = u.id "
        "  AND i.status = 'confirmado') THEN u.chave_pix END AS chave_pix, "
        "CASE WHEN EXISTS (SELECT 1 FROM interesses i "
        "  JOIN diarias d ON d.id = i.diaria_id "
        "  WHERE d.empresa_id = ? AND i.freelancer_id = u.id "
        "  AND i.status = 'confirmado') THEN u.chave_pix_tipo END "
        "AS chave_pix_tipo, "
        "EXISTS (SELECT 1 FROM imagens_perfil m WHERE m.usuario_id = u.id) "
        "AS tem_imagem, "
        "(SELECT m.atualizado_em FROM imagens_perfil m WHERE m.usuario_id = u.id) "
        "AS imagem_em FROM usuarios u WHERE u.id = ? AND u.tipo = 'freelancer'",
        (empresa_id, empresa_id, freelancer_id))
    if not freelancer:
        raise Erro("freelancer sem histórico nesta empresa")
    completo = historico_freelancer(db, freelancer_id, momento=momento,
                                    empresa_id=empresa_id)
    itens = completo["itens"]
    presentes = [i for i in itens if i["presenca_status"] == "presente"]
    totais = {
        "diarias": len(itens),
        "confirmacoes": sum(1 for i in itens
                             if i["interesse_status"] == "confirmado"),
        "presencas": len(presentes),
        "faltas": sum(1 for i in itens
                      if i["presenca_status"] == "ausente"),
        "pago_centavos": sum(i["valor_centavos"] for i in presentes
                             if i["pago_em"]),
        "a_pagar_centavos": sum(i["valor_centavos"] for i in presentes
                                if not i["pago_em"]),
    }
    return {"freelancer": freelancer[0], "itens": itens,
            "totais": totais,
            "avaliacao": reputacao(db, freelancer_id)}


def historico_admin_usuario(db, usuario_id, momento=None):
    """Admin consulta o histórico de qualquer usuário (empresa ou
    freelancer) — mesma visão completa do dono da conta."""
    usuario = db.query(
        "SELECT id, tipo, nome, cidade, criado_em, bloqueado, "
        "chave_pix, chave_pix_tipo "
        "FROM usuarios WHERE id = ?", (usuario_id,))
    if not usuario:
        raise Erro("usuário não encontrado")
    usuario = usuario[0]
    if usuario["tipo"] == "empresa":
        historico = historico_empresa(db, usuario_id, momento=momento)
    else:
        historico = historico_freelancer(db, usuario_id, momento=momento)
    return {"usuario": usuario, "historico": historico}


# ------------------------------------------------------- dashboard do admin
# Números REAIS do banco, em poucas consultas agregadas (5 no total):
# 1) KPIs + funil + saúde + período anterior, 2) série por dia,
# 3) recortes categoria/cidade, 4) rankings, 5) linha do tempo.
# O polling da dashboard repete só essas 5 — nada de N+1 no Turso.

def _variacao(atual, anterior):
    """Variação % vs período anterior; None quando não há base (anterior
    zero) — a tela mostra 'novo' em vez de inventar percentual."""
    if not anterior:
        return None
    return round(100.0 * (atual - anterior) / anterior, 1)


def dashboard_admin(db, periodo_dias=30, momento=None):
    """Retrato completo da operação para o admin geral.

    Definições (as mesmas exibidas na tela):
    - online agora: sessão válida com atividade nos últimos
      JANELA_ONLINE_MIN minutos (usuário contado 1x, mesmo com 2 aparelhos);
    - diárias abertas: ativas, ainda não começaram e com vaga livre;
    - mão de obra conseguida: interesses confirmados;
    - diárias concluídas: ativas, término já passou e com confirmado;
    - valor: valor da diária × confirmados (o que a mão de obra rendeu
      em diárias confirmadas/concluídas — informativo, sem pagamento).
    """
    momento = momento or agora()
    periodo = 14 if int(periodo_dias or 30) == 14 else 30
    hoje = momento.date()
    inicio_periodo = hoje - timedelta(days=periodo - 1)
    inicio_anterior = inicio_periodo - timedelta(days=periodo)
    amanha = hoje + timedelta(days=1)
    agora_txt = fmt_dt(momento)
    limite_online = fmt_dt(momento - timedelta(minutes=JANELA_ONLINE_MIN))
    p_ini = inicio_periodo.isoformat()
    p_ant = inicio_anterior.isoformat()
    p_fim = amanha.isoformat()

    # -- 1) KPIs + funil + saúde + comparativo de período, numa consulta só
    k = db.query(
        "SELECT "
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='empresa') AS empresas, "
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='freelancer') AS freelancers, "
        "(SELECT COUNT(*) FROM usuarios WHERE bloqueado=1) AS bloqueados, "
        "(SELECT COUNT(DISTINCT CASE WHEN usuario_id IS NOT NULL "
        "  THEN papel || ':' || usuario_id ELSE 'admin:' || token END) "
        " FROM sessoes WHERE expira_em > ? AND ultima_atividade_em >= ?) "
        "  AS online_total, "
        "(SELECT COUNT(DISTINCT usuario_id) FROM sessoes "
        " WHERE papel='empresa' AND expira_em > ? "
        "   AND ultima_atividade_em >= ?) AS online_empresas, "
        "(SELECT COUNT(DISTINCT usuario_id) FROM sessoes "
        " WHERE papel='freelancer' AND expira_em > ? "
        "   AND ultima_atividade_em >= ?) AS online_freelancers, "
        "(SELECT COUNT(*) FROM sessoes WHERE papel='admin' "
        "   AND expira_em > ? AND ultima_atividade_em >= ?) AS online_admin, "
        "(SELECT COUNT(*) FROM sessoes WHERE expira_em > ?) AS sessoes_validas, "
        "(SELECT COUNT(*) FROM diarias) AS diarias_total, "
        "(SELECT COUNT(*) FROM diarias d WHERE d.status='ativa' "
        "   AND d.inicio > ? AND (SELECT COUNT(*) FROM interesses i "
        "     WHERE i.diaria_id=d.id AND i.status='confirmado') < d.vagas) "
        "  AS diarias_abertas, "
        "(SELECT COUNT(*) FROM diarias WHERE data = ? "
        "   AND status <> 'cancelada') AS diarias_hoje, "
        "(SELECT COALESCE(SUM(vagas),0) FROM diarias "
        "  WHERE status <> 'cancelada') AS vagas_ofertadas, "
        "(SELECT COUNT(*) FROM interesses) AS eu_vou_total, "
        "(SELECT COUNT(*) FROM interesses WHERE status='interessado') "
        "  AS aguardando, "
        "(SELECT COUNT(*) FROM interesses WHERE status='confirmado') "
        "  AS confirmados, "
        "(SELECT COUNT(*) FROM interesses WHERE status='nao_confirmado') "
        "  AS nao_confirmados, "
        "(SELECT COUNT(*) FROM interesses WHERE status='desistiu') "
        "  AS desistencias, "
        "(SELECT COUNT(*) FROM diarias d WHERE d.status='ativa' "
        "   AND d.termino <= ? AND EXISTS (SELECT 1 FROM interesses i "
        "     WHERE i.diaria_id=d.id AND i.status='confirmado')) "
        "  AS diarias_concluidas, "
        "(SELECT COUNT(*) FROM diarias d WHERE EXISTS (SELECT 1 "
        "   FROM interesses i WHERE i.diaria_id=d.id "
        "     AND i.status <> 'cancelado')) AS funil_com_interessados, "
        "(SELECT COUNT(*) FROM diarias d WHERE d.status <> 'cancelada' "
        "   AND (SELECT COUNT(*) FROM interesses i WHERE i.diaria_id=d.id "
        "     AND i.status='confirmado') >= d.vagas) AS funil_preenchidas, "
        "(SELECT COALESCE(SUM(d.valor_centavos),0) FROM interesses i "
        "  JOIN diarias d ON d.id=i.diaria_id WHERE i.status='confirmado') "
        "  AS valor_confirmadas_centavos, "
        "(SELECT COALESCE(SUM(d.valor_centavos),0) FROM interesses i "
        "  JOIN diarias d ON d.id=i.diaria_id WHERE i.status='confirmado' "
        "    AND d.status='ativa' AND d.termino <= ?) "
        "  AS valor_concluidas_centavos, "
        "(SELECT AVG(estrelas) FROM avaliacoes WHERE oculta=0) "
        "  AS avaliacao_media, "
        "(SELECT COUNT(*) FROM avaliacoes WHERE oculta=0) AS avaliacoes_qtd, "
        "(SELECT COUNT(*) FROM avaliacoes WHERE oculta=1) "
        "  AS avaliacoes_ocultas, "
        "(SELECT COUNT(*) FROM notificacoes) AS notificacoes_total, "
        "(SELECT COUNT(*) FROM notificacoes WHERE lida=0) "
        "  AS notificacoes_nao_lidas, "
        "(SELECT COUNT(*) FROM push_assinaturas) AS push_assinaturas, "
        "(SELECT COUNT(*) FROM prioritarios) AS prioritarios_total, "
        "(SELECT COUNT(*) FROM prioritarios WHERE freelancer_id IS NOT NULL) "
        "  AS prioritarios_vinculados, "
        "(SELECT COUNT(*) FROM imagens_perfil) AS imagens_total, "
        "(SELECT COUNT(*) FROM categorias WHERE ativa=1) AS categorias_ativas, "
        "(SELECT COUNT(*) FROM auditoria) AS auditoria_total, "
        # período atual x anterior (cadastros, diárias, EU VOU, confirmações)
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='empresa' "
        "   AND criado_em >= ? AND criado_em < ?) AS cad_empresas, "
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='empresa' "
        "   AND criado_em >= ? AND criado_em < ?) AS cad_empresas_ant, "
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='freelancer' "
        "   AND criado_em >= ? AND criado_em < ?) AS cad_freelancers, "
        "(SELECT COUNT(*) FROM usuarios WHERE tipo='freelancer' "
        "   AND criado_em >= ? AND criado_em < ?) AS cad_freelancers_ant, "
        "(SELECT COUNT(*) FROM diarias WHERE criado_em >= ? "
        "   AND criado_em < ?) AS diarias_periodo, "
        "(SELECT COUNT(*) FROM diarias WHERE criado_em >= ? "
        "   AND criado_em < ?) AS diarias_periodo_ant, "
        "(SELECT COUNT(*) FROM interesses WHERE criado_em >= ? "
        "   AND criado_em < ?) AS eu_vou_periodo, "
        "(SELECT COUNT(*) FROM interesses WHERE criado_em >= ? "
        "   AND criado_em < ?) AS eu_vou_periodo_ant, "
        "(SELECT COUNT(*) FROM interesses WHERE status='confirmado' "
        "   AND atualizado_em >= ? AND atualizado_em < ?) "
        "  AS confirmados_periodo, "
        "(SELECT COUNT(*) FROM interesses WHERE status='confirmado' "
        "   AND atualizado_em >= ? AND atualizado_em < ?) "
        "  AS confirmados_periodo_ant, "
        # presença / contabilidade / bloqueio por faltas
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente') AS presencas, "
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='ausente') AS ausencias, "
        "(SELECT COUNT(*) FROM listas_presenca WHERE status='fechada') "
        "  AS listas_fechadas, "
        "(SELECT COUNT(*) FROM diarias d "
        "  LEFT JOIN listas_presenca l ON l.diaria_id=d.id "
        "  WHERE d.status <> 'cancelada' AND d.inicio <= ? "
        "    AND (l.status IS NULL OR l.status='aberta') "
        "    AND EXISTS (SELECT 1 FROM interesses i "
        "      WHERE i.diaria_id=d.id AND i.status='confirmado')) "
        "  AS listas_pendentes, "
        "(SELECT COUNT(DISTINCT freelancer_id) FROM bloqueios_falta "
        "  WHERE desbloqueado_em IS NULL AND inicio_em <= ? "
        "    AND fim_em > ?) AS bloqueados_falta_agora, "
        "(SELECT COUNT(*) FROM bloqueios_falta) AS bloqueios_falta_total, "
        "(SELECT COALESCE(SUM(p.valor_centavos),0) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente' "
        "    AND p.pago_em IS NULL) AS valor_a_pagar_centavos, "
        "(SELECT COALESCE(SUM(p.valor_centavos),0) FROM presencas p "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente' "
        "    AND p.pago_em IS NOT NULL) AS valor_pago_centavos, "
        # prazo de pagamento: atrasados/vencendo hoje + prazo médio
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN diarias d ON d.id=p.diaria_id "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente' "
        "    AND p.pago_em IS NULL "
        "    AND date(d.data, '+' || d.prazo_pagamento_dias || ' days') < ?) "
        "  AS pagamentos_atrasados_qtd, "
        "(SELECT COALESCE(SUM(p.valor_centavos),0) FROM presencas p "
        "  JOIN diarias d ON d.id=p.diaria_id "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente' "
        "    AND p.pago_em IS NULL "
        "    AND date(d.data, '+' || d.prazo_pagamento_dias || ' days') < ?) "
        "  AS pagamentos_atrasados_centavos, "
        "(SELECT COUNT(*) FROM presencas p "
        "  JOIN diarias d ON d.id=p.diaria_id "
        "  JOIN listas_presenca l ON l.diaria_id=p.diaria_id "
        "  WHERE l.status='fechada' AND p.status='presente' "
        "    AND p.pago_em IS NULL "
        "    AND date(d.data, '+' || d.prazo_pagamento_dias || ' days') = ?) "
        "  AS pagamentos_vencendo_hoje_qtd, "
        "(SELECT AVG(prazo_pagamento_dias) FROM diarias "
        "  WHERE status <> 'cancelada') AS prazo_medio_dias",
        (agora_txt, limite_online, agora_txt, limite_online,
         agora_txt, limite_online, agora_txt, limite_online, agora_txt,
         agora_txt, hoje.isoformat(), agora_txt, agora_txt,
         p_ini, p_fim, p_ant, p_ini, p_ini, p_fim, p_ant, p_ini,
         p_ini, p_fim, p_ant, p_ini, p_ini, p_fim, p_ant, p_ini,
         p_ini, p_fim, p_ant, p_ini,
         agora_txt, agora_txt, agora_txt,
         hoje.isoformat(), hoje.isoformat(), hoje.isoformat()))[0]

    # -- 2) série por dia (cadastros, diárias, EU VOU, confirmações)
    serie = db.query(
        "WITH RECURSIVE dias(dia) AS ("
        "  SELECT ? UNION ALL SELECT date(dia, '+1 day') FROM dias "
        "  WHERE dia < ?) "
        "SELECT dia, "
        "(SELECT COUNT(*) FROM usuarios u WHERE u.tipo='empresa' "
        "   AND u.criado_em >= dia AND u.criado_em < date(dia,'+1 day')) "
        "  AS empresas, "
        "(SELECT COUNT(*) FROM usuarios u WHERE u.tipo='freelancer' "
        "   AND u.criado_em >= dia AND u.criado_em < date(dia,'+1 day')) "
        "  AS freelancers, "
        "(SELECT COUNT(*) FROM diarias d WHERE d.criado_em >= dia "
        "   AND d.criado_em < date(dia,'+1 day')) AS diarias, "
        "(SELECT COUNT(*) FROM interesses i WHERE i.criado_em >= dia "
        "   AND i.criado_em < date(dia,'+1 day')) AS eu_vou, "
        "(SELECT COUNT(*) FROM interesses i WHERE i.status='confirmado' "
        "   AND i.atualizado_em >= dia "
        "   AND i.atualizado_em < date(dia,'+1 day')) AS confirmados "
        "FROM dias ORDER BY dia",
        (p_ini, hoje.isoformat()))

    # -- 3) recortes: categoria e cidade (top 8 de cada)
    recortes = db.query(
        "SELECT * FROM (SELECT 'categoria' AS tipo, "
        "  COALESCE(NULLIF(categoria,''),'Sem categoria') AS rotulo, "
        "  COUNT(*) AS diarias, COALESCE(SUM(vagas),0) AS vagas "
        "  FROM diarias WHERE status <> 'cancelada' GROUP BY rotulo "
        "  ORDER BY diarias DESC, rotulo LIMIT 8) "
        "UNION ALL "
        "SELECT * FROM (SELECT 'cidade' AS tipo, "
        "  COALESCE(NULLIF(cidade,''),'Sem cidade') AS rotulo, "
        "  COUNT(*) AS diarias, COALESCE(SUM(vagas),0) AS vagas "
        "  FROM diarias WHERE status <> 'cancelada' GROUP BY rotulo "
        "  ORDER BY diarias DESC, rotulo LIMIT 8)")

    # -- 4) rankings: empresas mais ativas e freelancers mais confirmados
    rankings = db.query(
        "SELECT * FROM (SELECT 'empresa' AS tipo, u.nome AS nome, "
        "  COUNT(DISTINCT d.id) AS diarias, "
        "  (SELECT COUNT(*) FROM interesses i JOIN diarias dd "
        "     ON dd.id=i.diaria_id WHERE dd.empresa_id=u.id "
        "     AND i.status='confirmado') AS confirmados, "
        "  (SELECT COALESCE(SUM(dd.valor_centavos),0) FROM interesses i "
        "     JOIN diarias dd ON dd.id=i.diaria_id "
        "     WHERE dd.empresa_id=u.id AND i.status='confirmado') "
        "    AS valor_centavos, "
        "  (SELECT AVG(a.estrelas) FROM avaliacoes a "
        "     WHERE a.avaliado_id=u.id AND a.oculta=0) AS avaliacao_media "
        "  FROM usuarios u JOIN diarias d ON d.empresa_id=u.id "
        "  WHERE u.tipo='empresa' GROUP BY u.id "
        "  ORDER BY confirmados DESC, diarias DESC, u.nome LIMIT 5) "
        "UNION ALL "
        "SELECT * FROM (SELECT 'freelancer' AS tipo, u.nome AS nome, "
        "  (SELECT COUNT(*) FROM interesses i WHERE i.freelancer_id=u.id) "
        "    AS diarias, "
        "  COUNT(*) AS confirmados, "
        "  COALESCE(SUM(d.valor_centavos),0) AS valor_centavos, "
        "  (SELECT AVG(a.estrelas) FROM avaliacoes a "
        "     WHERE a.avaliado_id=u.id AND a.oculta=0) AS avaliacao_media "
        "  FROM usuarios u JOIN interesses i ON i.freelancer_id=u.id "
        "    AND i.status='confirmado' "
        "  JOIN diarias d ON d.id=i.diaria_id "
        "  WHERE u.tipo='freelancer' GROUP BY u.id "
        "  ORDER BY confirmados DESC, valor_centavos DESC, u.nome LIMIT 5)")

    # -- 5) linha do tempo: últimas atividades (sem telefone/CPF)
    atividades = db.query(
        "SELECT * FROM ("
        "  SELECT 'cadastro' AS tipo, criado_em AS quando, "
        "    nome || ' entrou como ' || tipo AS titulo, cidade AS detalhe "
        "    FROM usuarios ORDER BY id DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'diaria', d.criado_em, u.nome || ' publicou: ' || d.funcao, "
        "    d.cidade || ' · ' || d.vagas || ' vaga(s)' "
        "    FROM diarias d JOIN usuarios u ON u.id=d.empresa_id "
        "    ORDER BY d.id DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'eu_vou', i.criado_em, "
        "    f.nome || ' clicou EU VOU em ' || d.funcao, u.nome "
        "    FROM interesses i JOIN usuarios f ON f.id=i.freelancer_id "
        "    JOIN diarias d ON d.id=i.diaria_id "
        "    JOIN usuarios u ON u.id=d.empresa_id "
        "    ORDER BY i.id DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'confirmacao', i.atualizado_em, "
        "    f.nome || ' confirmado em ' || d.funcao, u.nome "
        "    FROM interesses i JOIN usuarios f ON f.id=i.freelancer_id "
        "    JOIN diarias d ON d.id=i.diaria_id "
        "    JOIN usuarios u ON u.id=d.empresa_id "
        "    WHERE i.status='confirmado' "
        "    ORDER BY i.atualizado_em DESC, i.id DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'avaliacao', a.criado_em, "
        "    u.nome || ' avaliou ' || v.nome || ' com ' || a.estrelas "
        "      || ' estrela(s)', d.funcao "
        "    FROM avaliacoes a JOIN usuarios u ON u.id=a.avaliador_id "
        "    JOIN usuarios v ON v.id=a.avaliado_id "
        "    JOIN diarias d ON d.id=a.diaria_id "
        "    ORDER BY a.id DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'presenca', l.fechada_em, "
        "    u.nome || ' fechou a lista de presença de ' || d.funcao, "
        "    'total R$ ' || printf('%.2f', l.total_centavos / 100.0) "
        "    FROM listas_presenca l JOIN diarias d ON d.id=l.diaria_id "
        "    JOIN usuarios u ON u.id=d.empresa_id "
        "    WHERE l.status='fechada' "
        "    ORDER BY l.fechada_em DESC LIMIT 10) "
        "UNION ALL SELECT * FROM ("
        "  SELECT 'bloqueio', b.criado_em, "
        "    f.nome || ' bloqueado por faltas (' || b.dias || ' dias)', "
        "    'ciclo ' || b.ciclo || ' · até ' || substr(b.fim_em,1,10) "
        "    FROM bloqueios_falta b JOIN usuarios f ON f.id=b.freelancer_id "
        "    ORDER BY b.id DESC LIMIT 10) "
        "ORDER BY quando DESC LIMIT 20")

    publicadas = k["diarias_total"]
    def pct(parte):
        return round(100.0 * parte / publicadas, 1) if publicadas else 0.0

    return {
        "gerado_em": agora_txt,
        "periodo_dias": periodo,
        "janela_online_min": JANELA_ONLINE_MIN,
        "kpis": {
            "empresas": k["empresas"],
            "freelancers": k["freelancers"],
            "bloqueados": k["bloqueados"],
            "online_total": k["online_total"],
            "online_empresas": k["online_empresas"],
            "online_freelancers": k["online_freelancers"],
            "online_admin": k["online_admin"],
            "sessoes_validas": k["sessoes_validas"],
            "diarias_total": publicadas,
            "diarias_abertas": k["diarias_abertas"],
            "diarias_hoje": k["diarias_hoje"],
            "vagas_ofertadas": k["vagas_ofertadas"],
            "eu_vou_total": k["eu_vou_total"],
            "aguardando": k["aguardando"],
            "confirmados": k["confirmados"],
            "nao_confirmados": k["nao_confirmados"],
            "desistencias": k["desistencias"],
            "diarias_concluidas": k["diarias_concluidas"],
            "taxa_preenchimento": (round(100.0 * k["confirmados"]
                                          / k["vagas_ofertadas"], 1)
                                   if k["vagas_ofertadas"] else 0.0),
            "taxa_confirmacao": (round(100.0 * k["confirmados"]
                                        / k["eu_vou_total"], 1)
                                 if k["eu_vou_total"] else 0.0),
            "valor_confirmadas_centavos": k["valor_confirmadas_centavos"],
            "valor_concluidas_centavos": k["valor_concluidas_centavos"],
            "avaliacao_media": (round(k["avaliacao_media"], 2)
                                if k["avaliacao_media"] is not None else None),
            "avaliacoes_qtd": k["avaliacoes_qtd"],
            "avaliacoes_ocultas": k["avaliacoes_ocultas"],
            "presencas": k["presencas"],
            "ausencias": k["ausencias"],
            "taxa_comparecimento": (
                round(100.0 * k["presencas"]
                      / (k["presencas"] + k["ausencias"]), 1)
                if (k["presencas"] + k["ausencias"]) else 0.0),
            "listas_fechadas": k["listas_fechadas"],
            "listas_pendentes": k["listas_pendentes"],
            "bloqueados_falta_agora": k["bloqueados_falta_agora"],
            "bloqueios_falta_total": k["bloqueios_falta_total"],
            "valor_a_pagar_centavos": k["valor_a_pagar_centavos"],
            "valor_pago_centavos": k["valor_pago_centavos"],
            "pagamentos_atrasados_qtd": k["pagamentos_atrasados_qtd"],
            "pagamentos_atrasados_centavos":
                k["pagamentos_atrasados_centavos"],
            "pagamentos_vencendo_hoje_qtd":
                k["pagamentos_vencendo_hoje_qtd"],
            "prazo_medio_dias": (round(k["prazo_medio_dias"], 1)
                                 if k["prazo_medio_dias"] is not None
                                 else None),
        },
        "periodo": {
            "cad_empresas": k["cad_empresas"],
            "cad_freelancers": k["cad_freelancers"],
            "diarias": k["diarias_periodo"],
            "eu_vou": k["eu_vou_periodo"],
            "confirmados": k["confirmados_periodo"],
            "variacoes": {
                "cad_empresas": _variacao(k["cad_empresas"],
                                          k["cad_empresas_ant"]),
                "cad_freelancers": _variacao(k["cad_freelancers"],
                                             k["cad_freelancers_ant"]),
                "diarias": _variacao(k["diarias_periodo"],
                                     k["diarias_periodo_ant"]),
                "eu_vou": _variacao(k["eu_vou_periodo"],
                                    k["eu_vou_periodo_ant"]),
                "confirmados": _variacao(k["confirmados_periodo"],
                                         k["confirmados_periodo_ant"]),
            },
        },
        "funil": [
            {"etapa": "Publicadas", "qtd": publicadas, "pct": pct(publicadas)},
            {"etapa": "Com interessados", "qtd": k["funil_com_interessados"],
             "pct": pct(k["funil_com_interessados"])},
            {"etapa": "Preenchidas", "qtd": k["funil_preenchidas"],
             "pct": pct(k["funil_preenchidas"])},
            {"etapa": "Concluídas", "qtd": k["diarias_concluidas"],
             "pct": pct(k["diarias_concluidas"])},
        ],
        "serie": serie,
        "recortes": {
            "categoria": [r for r in recortes if r["tipo"] == "categoria"],
            "cidade": [r for r in recortes if r["tipo"] == "cidade"],
        },
        "rankings": {
            "empresas": [r for r in rankings if r["tipo"] == "empresa"],
            "freelancers": [r for r in rankings if r["tipo"] == "freelancer"],
        },
        "atividades": atividades,
        "saude": {
            "registros_principais": (
                k["empresas"] + k["freelancers"] + publicadas
                + k["eu_vou_total"] + k["avaliacoes_qtd"]
                + k["avaliacoes_ocultas"] + k["notificacoes_total"]),
            "notificacoes_total": k["notificacoes_total"],
            "notificacoes_nao_lidas": k["notificacoes_nao_lidas"],
            "push_assinaturas": k["push_assinaturas"],
            "prioritarios_total": k["prioritarios_total"],
            "prioritarios_vinculados": k["prioritarios_vinculados"],
            "imagens_total": k["imagens_total"],
            "categorias_ativas": k["categorias_ativas"],
            "auditoria_total": k["auditoria_total"],
        },
    }
