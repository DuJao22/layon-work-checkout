"""Web Push do Layon Work — zero dependências.

VAPID (RFC 8292) com assinatura ES256 implementada em Python puro sobre a
curva P-256 (a biblioteca padrão não tem ECDSA). O push vai **sem payload**
(só o "acorda" para o aparelho): o service worker busca o aviso mais
recente na API autenticada do próprio sistema e mostra a notificação.
Assim não precisamos de criptografia de payload (aes128gcm) nem de
biblioteca externa, e nenhum dado pessoal trafega pelo push service.

Configuração automática: se VAPID_PUBLIC_KEY/VAPID_PRIVATE_KEY não
estiverem nas variáveis de ambiente, o próprio sistema gera o par na
primeira necessidade e persiste no banco (tabela configuracao_sistema),
reutilizando o mesmo par para sempre — regenerar invalidaria as
assinaturas push existentes. O admin não precisa gerar nem colar chave
nenhuma. Variáveis de ambiente, quando presentes e válidas, têm
prioridade sobre o banco (para quem quiser chave própria):
  VAPID_PUBLIC_KEY   chave pública, base64url do ponto não comprimido (65 B)
  VAPID_PRIVATE_KEY  chave privada, base64url do escalar de 32 bytes
  VAPID_SUBJECT      contato, ex.: mailto:voce@exemplo.com (opcional:
                     sem ele, usa o padrão interno)
A chave privada nunca vai para log, health, página ou auditoria; só a
pública chega ao navegador. Endpoint/chaves de assinatura nunca são
logados.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import domain as dom

# Parâmetros da curva P-256 (secp256r1).
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
      0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551


def _b64url(dados):
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode("ascii")


def _b64url_decode(texto):
    texto = (texto or "").strip()
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _somar(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % _P == 0:
        return None
    if p1 == p2:
        m = (3 * x1 * x1 + _A) * pow(2 * y1, -1, _P) % _P
    else:
        m = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (m * m - x1 - x2) % _P
    return x3, (m * (x1 - x3) - y1) % _P


def _multiplicar(k, ponto=_G):
    resultado = None
    atual = ponto
    while k:
        if k & 1:
            resultado = _somar(resultado, atual)
        atual = _somar(atual, atual)
        k >>= 1
    return resultado


def gerar_par_vapid():
    """Gera (publica_b64url, privada_b64url) novas. Uso interno: o par é
    gerado uma única vez e persistido no banco — nunca commitar valores."""
    privada = secrets.randbelow(_N - 1) + 1
    x, y = _multiplicar(privada)
    publica = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
    return _b64url(publica), _b64url(privada.to_bytes(32, "big"))


def _assinar_es256(privada_bytes, mensagem):
    """Assinatura ECDSA P-256/SHA-256 no formato JOSE (r||s, 64 bytes)."""
    d = int.from_bytes(privada_bytes, "big")
    if not (1 <= d < _N):
        raise ValueError("chave privada VAPID inválida")
    z = int.from_bytes(hashlib.sha256(mensagem).digest(), "big")
    while True:
        k = secrets.randbelow(_N - 1) + 1
        x, _ = _multiplicar(k)
        r = x % _N
        if r == 0:
            continue
        s = (pow(k, -1, _N) * (z + r * d)) % _N
        if s == 0:
            continue
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verificar_es256(publica_bytes, mensagem, assinatura):
    """Verificação (usada nos testes e para conferir o par de chaves)."""
    if len(publica_bytes) != 65 or publica_bytes[0] != 4 or len(assinatura) != 64:
        return False
    q = (int.from_bytes(publica_bytes[1:33], "big"),
         int.from_bytes(publica_bytes[33:], "big"))
    r = int.from_bytes(assinatura[:32], "big")
    s = int.from_bytes(assinatura[32:], "big")
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    z = int.from_bytes(hashlib.sha256(mensagem).digest(), "big")
    w = pow(s, -1, _N)
    ponto = _somar(_multiplicar(z * w % _N), _multiplicar(r * w % _N, q))
    return ponto is not None and ponto[0] % _N == r


# Subject padrão quando VAPID_SUBJECT não está no ambiente: URI https do
# próprio sistema (formato aceito pela RFC 8292, sem inventar e-mail).
SUBJECT_PADRAO = "https://layon-work.onrender.com"

_CHAVE_CONFIG = "vapid_par"
_cache = {}
_cache_lock = threading.Lock()


def _limpar_cache():
    """Só para testes: simula uma nova subida do processo."""
    with _cache_lock:
        _cache.clear()


def _montar_cfg(publica, privada, subject):
    """Valida o par (formato + assinatura de prova) e monta a config.
    Qualquer problema retorna None, sem ecoar valor nenhum."""
    try:
        pub_bytes = _b64url_decode(publica)
        priv_bytes = _b64url_decode(privada)
    except Exception:
        return None
    if len(pub_bytes) != 65 or pub_bytes[0] != 4 or len(priv_bytes) != 32:
        return None
    try:
        prova = _assinar_es256(priv_bytes, b"layon-work-vapid")
    except Exception:
        return None
    if not verificar_es256(pub_bytes, b"layon-work-vapid", prova):
        return None
    return {"publica": publica, "privada_bytes": priv_bytes,
            "subject": subject or SUBJECT_PADRAO}


def _cfg_do_ambiente(env):
    publica = (env.get("VAPID_PUBLIC_KEY") or "").strip()
    privada = (env.get("VAPID_PRIVATE_KEY") or "").strip()
    if not (publica and privada):
        return None
    subject = (env.get("VAPID_SUBJECT") or "").strip()
    return _montar_cfg(publica, privada, subject)


def _par_persistido(db):
    """Lê o par guardado no banco; None se ainda não existe ou é inválido.
    A chave privada nunca sai daqui para log/página/auditoria."""
    try:
        linhas = db.query(
            "SELECT valor FROM configuracao_sistema WHERE chave = ?",
            (_CHAVE_CONFIG,))
    except Exception:
        return None
    if not linhas:
        return None
    try:
        dados = json.loads(linhas[0]["valor"])
        return dados["publica"], dados["privada"]
    except Exception:
        return None


def _cfg_do_banco(db, subject):
    """Par do banco, gerando e persistindo na primeira necessidade.

    O par inteiro vive numa única linha (JSON): o INSERT OR IGNORE é
    atômico, então duas instâncias gerando ao mesmo tempo nunca deixam
    pares diferentes — quem perde relê e usa o par vencedor. Uma vez
    persistido, o par nunca é regenerado (regenerar invalidaria as
    assinaturas push existentes nos aparelhos).
    """
    par = _par_persistido(db)
    if par:
        cfg = _montar_cfg(par[0], par[1], subject)
        if cfg:
            return cfg
        # Valor persistido inválido/corrompido: não regenera por cima em
        # silêncio (assinaturas existentes quebrariam sem aviso).
        return None
    publica, privada = gerar_par_vapid()
    from datetime import datetime, timezone
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS configuracao_sistema ("
            "chave TEXT PRIMARY KEY, valor TEXT NOT NULL, "
            "atualizado_em TEXT NOT NULL)")
        db.execute(
            "INSERT OR IGNORE INTO configuracao_sistema "
            "(chave, valor, atualizado_em) VALUES (?, ?, ?)",
            (_CHAVE_CONFIG,
             json.dumps({"publica": publica, "privada": privada}), agora))
    except Exception:
        return None
    vencedor = _par_persistido(db)
    if not vencedor:
        return None
    return _montar_cfg(vencedor[0], vencedor[1], subject)


def configuracao(env=None, db=None):
    """Config VAPID efetiva: ambiente (prioridade) ou banco (gerado e
    persistido automaticamente). Sem ambiente e sem banco, None."""
    env = os.environ if env is None else env
    cfg = _cfg_do_ambiente(env)
    if cfg:
        return cfg
    if db is None:
        return None
    subject = (env.get("VAPID_SUBJECT") or "").strip()
    chave_cache = (id(db), subject)
    with _cache_lock:
        if chave_cache in _cache:
            return _cache[chave_cache]
    cfg = _cfg_do_banco(db, subject)
    if cfg:
        with _cache_lock:
            _cache[chave_cache] = cfg
    return cfg


def configurado(env=None, db=None):
    return configuracao(env, db=db) is not None


def chave_publica(env=None, db=None):
    cfg = configuracao(env, db=db)
    return cfg["publica"] if cfg else ""


def _jwt_vapid(cfg, endpoint, agora_ts=None):
    origem = urlparse(endpoint)
    aud = f"{origem.scheme}://{origem.netloc}"
    cabecalho = _b64url(json.dumps({"typ": "JWT", "alg": "ES256"},
                                   separators=(",", ":")).encode())
    corpo = _b64url(json.dumps(
        {"aud": aud, "exp": int(agora_ts or time.time()) + 12 * 3600,
         "sub": cfg["subject"]}, separators=(",", ":")).encode())
    mensagem = f"{cabecalho}.{corpo}".encode("ascii")
    return f"{cabecalho}.{corpo}." + _b64url(
        _assinar_es256(cfg["privada_bytes"], mensagem))


def _enviar_http(endpoint, headers):
    req = urllib.request.Request(endpoint, data=b"", method="POST",
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def enviar_para_usuario(db, usuario_id, env=None, enviar_http=None):
    """Acorda os aparelhos do usuário (push sem payload).

    Retorna quantos envios foram aceitos. Sem chaves no ambiente, o par
    é gerado e persistido no banco automaticamente. Assinatura morta
    (404/410) é apagada do banco. Nunca loga endpoint nem chaves.
    """
    cfg = configuracao(env, db=db)
    if not cfg:
        return 0
    enviar_http = enviar_http or _enviar_http
    aceitos = 0
    for assinatura in dom.assinaturas_push(db, usuario_id):
        endpoint = assinatura["endpoint"]
        headers = {
            "Authorization": f"vapid t={_jwt_vapid(cfg, endpoint)}, "
                             f"k={cfg['publica']}",
            "TTL": "86400",
            "Urgency": "high",
            "Content-Length": "0",
        }
        try:
            status = enviar_http(endpoint, headers)
        except Exception:
            continue  # rede do push service: tenta no próximo aviso
        if status in (200, 201, 202):
            aceitos += 1
        elif status in (404, 410):
            dom.remover_assinatura_morta(db, endpoint)
    return aceitos


def enviar_async(db, usuario_id):
    """Dispara em thread: a resposta da página nunca espera o push."""
    if not configurado(db=db):
        return
    threading.Thread(target=_enviar_seguro, args=(db, usuario_id),
                     daemon=True).start()


def _enviar_seguro(db, usuario_id):
    try:
        enviar_para_usuario(db, usuario_id)
    except Exception as e:  # nunca derruba nem vaza detalhe em log
        print(f"push falhou: {type(e).__name__}", flush=True)
