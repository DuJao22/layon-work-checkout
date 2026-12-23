"""Camada de banco do Layon Work.

Dois motores, mesma interface e mesmo SQL (SQLite):
- Turso (libSQL) via API HTTP, quando TURSO_URL + TURSO_TOKEN estão definidos.
- SQLite local (arquivo), para desenvolvimento e testes.

Nenhum segredo vive no código: tudo vem de variáveis de ambiente.
"""
import base64
import http.client
import json
import os
import queue
import sqlite3
import threading
import time
from urllib.parse import urlparse


class DBError(Exception):
    pass


# Mensagens genéricas de configuração: NUNCA ecoam o valor recebido.
# (No primeiro deploy real, TURSO_URL e TURSO_TOKEN foram colados trocados
# e a exceção do urllib imprimiu o token nos logs. Nunca mais.)
_ERRO_URL = ("TURSO_URL inválida — confira as variáveis de ambiente "
             "(TURSO_URL é o endereço libsql://... do banco; "
             "TURSO_TOKEN é o token — não trocar os dois)")
_ERRO_TOKEN = ("TURSO_TOKEN inválido — confira as variáveis de ambiente "
               "(TURSO_TOKEN é o token do banco; "
               "TURSO_URL é o endereço libsql://... — não trocar os dois)")
_ERRO_CONFIG = ("configuração do Turso incompleta — confira as variáveis "
                "de ambiente (TURSO_URL e TURSO_TOKEN andam juntas)")


def validar_turso_url(url):
    """Valida o formato da TURSO_URL e devolve a base https normalizada.

    Aceita somente libsql://host ou https://host, sem credenciais embutidas,
    sem espaços e sem caminho. Qualquer outra coisa (inclusive um token
    colado no lugar da URL) levanta DBError genérico, sem ecoar o valor.
    """
    texto = (url or "").strip()
    if not texto or any(c.isspace() for c in texto):
        raise DBError(_ERRO_URL)
    if texto.startswith("libsql://"):
        texto = "https://" + texto[len("libsql://"):]
    partes = urlparse(texto)
    if (partes.scheme != "https" or not partes.hostname
            or partes.username or partes.password
            or partes.path not in ("", "/")
            or partes.query or partes.fragment):
        raise DBError(_ERRO_URL)
    return texto.rstrip("/")


def _validar_turso_token(token):
    """Token presente, sem espaços e sem cara de URL. Erro sem ecoar valor."""
    texto = (token or "").strip()
    if (not texto or any(c.isspace() for c in texto)
            or "://" in texto):
        raise DBError(_ERRO_TOKEN)
    return texto


def _turso_arg(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        # BLOB (logo/foto) via Hrana: base64, nunca texto.
        return {"type": "blob",
                "base64": base64.b64encode(bytes(value)).decode("ascii")}
    return {"type": "text", "value": str(value)}


def _turso_value(cell):
    if cell is None:
        return None
    t = cell.get("type")
    if t == "null":
        return None
    if t == "integer":
        return int(cell["value"])
    if t == "float":
        return float(cell["value"])
    if t == "blob":
        # Hrana usa "base64"; aceitar também "value" e padding ausente
        # para uma célula fora do formato nunca virar foto vazia (200
        # com corpo vazio = imagem quebrada no navegador).
        bruto = cell.get("base64") or cell.get("value") or ""
        if isinstance(bruto, (bytes, bytearray)):
            return bytes(bruto)
        bruto = str(bruto).strip()
        bruto += "=" * (-len(bruto) % 4)
        try:
            return base64.b64decode(bruto)
        except Exception:
            return b""
    return cell.get("value")


class TursoDB:
    """Cliente mínimo da API HTTP do Turso/libSQL (pipeline Hrana v2).

    Pool GLOBAL de conexões HTTPS keep-alive, compartilhado entre
    threads: o servidor é ThreadingHTTPServer (uma thread nova por
    requisição), então guardar a conexão em threading.local() — como
    na primeira tentativa — nunca reaproveitava entre cliques e cada
    requisição pagava TCP+TLS novo (health ~1,0–1,5s em produção).
    Aqui cada consulta faz checkout de uma conexão do pool e devolve
    no fim; até _MAX_CONEXOES vivas, conexão ociosa há mais de
    _OCIOSO_MAX_SEG é reciclada antes do uso (o servidor/LB fecha
    keep-alive parado) e conexão que falha é descartada. Se uma
    conexão reaproveitada cair, leitura (SELECT/PRAGMA) tenta 1 vez em
    conexão nova; escrita NÃO repete — repetir poderia duplicar um
    INSERT que o servidor já processou.
    """

    nome = "turso"
    _OCIOSO_MAX_SEG = 25
    _MAX_CONEXOES = 4
    # Espera máxima por uma conexão livre antes de abrir uma temporária
    # fora do pool (rajada acima do teto não trava o clique; a
    # temporária fecha ao devolver, o pool continua com até 4).
    _ESPERA_POOL_SEG = 10

    def __init__(self, url, token):
        # Validação de formato antes de qualquer uso: valor trocado/inválido
        # falha aqui, com mensagem genérica que não contém o valor recebido.
        self.base = validar_turso_url(url)
        self.token = _validar_turso_token(token)
        self._host = urlparse(self.base).hostname
        self._livres = queue.LifoQueue()  # (conexao, ultimo_uso)
        self._pool_lock = threading.Lock()
        self._pool_total = 0  # conexões do pool vivas (livres + em uso)

    def _nova_conexao(self):
        return http.client.HTTPSConnection(self._host, timeout=20)

    @staticmethod
    def _fechar(conn):
        try:
            conn.close()
        except Exception:
            pass

    def _checkout(self):
        """Retorna (conexao, reaproveitada, do_pool)."""
        while True:
            try:
                conn, ultimo_uso = self._livres.get_nowait()
            except queue.Empty:
                break
            if time.monotonic() - ultimo_uso <= self._OCIOSO_MAX_SEG:
                return conn, True, True
            # Ociosa demais: o outro lado provavelmente já fechou.
            self._fechar(conn)
            with self._pool_lock:
                self._pool_total -= 1
        with self._pool_lock:
            if self._pool_total < self._MAX_CONEXOES:
                self._pool_total += 1
                return self._nova_conexao(), False, True
        try:
            conn, ultimo_uso = self._livres.get(
                timeout=self._ESPERA_POOL_SEG)
        except queue.Empty:
            return self._nova_conexao(), False, False
        if time.monotonic() - ultimo_uso > self._OCIOSO_MAX_SEG:
            self._fechar(conn)
            with self._pool_lock:
                self._pool_total -= 1
            return self._checkout()
        return conn, True, True

    def _checkin(self, conn, do_pool, reutilizavel):
        if reutilizavel and do_pool:
            self._livres.put((conn, time.monotonic()))
            return
        self._fechar(conn)
        if do_pool:
            with self._pool_lock:
                self._pool_total -= 1

    def _purgar_ociosas(self):
        """Fecha as conexões paradas no pool.

        Quando uma reaproveitada cai, as outras paradas provavelmente
        caíram junto (mesmo fechamento do servidor/LB); purgar garante
        que o retry de leitura use conexão nova de verdade, não outra
        morta do pool.
        """
        while True:
            try:
                conn, _ = self._livres.get_nowait()
            except queue.Empty:
                return
            self._fechar(conn)
            with self._pool_lock:
                self._pool_total -= 1

    def _post_pipeline(self, body):
        """POST /v2/pipeline numa conexão do pool. Retorna (status, bytes)."""
        conn, reaproveitada, do_pool = self._checkout()
        try:
            conn.request("POST", "/v2/pipeline", body=body, headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "Connection": "keep-alive"})
            resp = conn.getresponse()
            dados = resp.read()
        except Exception:
            self._checkin(conn, do_pool, reutilizavel=False)
            if reaproveitada:
                self._purgar_ociosas()
            raise
        self._checkin(conn, do_pool, reutilizavel=not resp.will_close)
        return resp.status, dados

    @staticmethod
    def _somente_leitura(statements):
        return all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA"))
                   for sql, _ in statements)

    def _pipeline(self, statements):
        reqs = [
            {"type": "execute",
             "stmt": {"sql": sql, "args": [_turso_arg(p) for p in params]}}
            for sql, params in statements
        ]
        reqs.append({"type": "close"})
        body = json.dumps({"requests": reqs}).encode()
        try:
            status, bruto = self._post_pipeline(body)
        except Exception:
            # Conexão reaproveitada que o servidor já tinha fechado:
            # leitura pode repetir em conexão nova sem risco. Escrita
            # nunca repete (poderia duplicar o que já foi processado).
            if not self._somente_leitura(statements):
                raise DBError(
                    "falha ao falar com o Turso — confira as variáveis "
                    "de ambiente e tente de novo") from None
            try:
                status, bruto = self._post_pipeline(body)
            except Exception:
                raise DBError(
                    "falha ao falar com o Turso — confira as variáveis "
                    "de ambiente e tente de novo") from None
        if status >= 400:
            # Só o código HTTP, nunca URL/token (from None corta a cadeia).
            raise DBError(
                f"falha ao falar com o Turso (HTTP {status}) — "
                "confira as variáveis de ambiente") from None
        try:
            data = json.loads(bruto.decode())
        except Exception:
            raise DBError(
                "falha ao falar com o Turso — confira as variáveis "
                "de ambiente e tente de novo") from None
        results = []
        for item in data.get("results", []):
            if item.get("type") == "error":
                # Não ecoar o erro do servidor: pode conter dados da
                # requisição. Mensagem genérica sempre.
                raise DBError("erro do Turso ao executar a operação")
            if item.get("type") == "ok" and item.get("response", {}).get("type") == "execute":
                results.append(item["response"]["result"])
        return results

    @staticmethod
    def _linhas(result):
        cols = [c["name"] for c in result.get("cols", [])]
        return [dict(zip(cols, [_turso_value(c) for c in row]))
                for row in result.get("rows", [])]

    def query(self, sql, params=()):
        return self._linhas(self._pipeline([(sql, params)])[0])

    def consultas(self, statements):
        """Várias leituras independentes numa requisição só ao Turso.

        O pipeline Hrana executa a lista em ordem e devolve um
        resultado por statement: N consultas viram 1 roundtrip em vez
        de N sequenciais. Só para leituras independentes entre si
        (o retry único de leitura continua valendo para o lote todo).
        Retorna lista de listas de linhas, na ordem pedida.
        """
        if not statements:
            return []
        return [self._linhas(r) for r in self._pipeline(list(statements))]

    def execute(self, sql, params=()):
        """Retorna (linhas_afetadas, ultimo_id)."""
        result = self._pipeline([(sql, params)])[0]
        last = result.get("last_insert_rowid")
        return int(result.get("affected_row_count") or 0), (int(last) if last else None)

    def executescript(self, statements):
        self._pipeline([(s, ()) for s in statements])


class LocalDB:
    nome = "sqlite3-local"

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")

    def query(self, sql, params=()):
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def consultas(self, statements):
        """Mesma interface do TursoDB (lote de leituras independentes)."""
        with self._lock:
            return [[dict(r) for r in
                     self._conn.execute(sql, tuple(params)).fetchall()]
                    for sql, params in statements]

    def execute(self, sql, params=()):
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur.rowcount, cur.lastrowid

    def executescript(self, statements):
        with self._lock:
            for s in statements:
                self._conn.execute(s)
            self._conn.commit()


def abrir_banco():
    """Turso se configurado; senão SQLite local. Retorna (db, configurado).

    Se qualquer variável do Turso estiver presente, as duas são obrigatórias
    e validadas: configuração pela metade ou inválida falha de forma clara
    (DBError genérico, sem ecoar valores) em vez de cair em silêncio para o
    banco local fingindo estar configurado.
    """
    turso_url = os.environ.get("TURSO_URL", "").strip()
    turso_token = os.environ.get("TURSO_TOKEN", "").strip()
    admin_ok = bool(os.environ.get("ADMIN_USUARIO", "").strip()
                    and os.environ.get("ADMIN_SENHA", ""))
    if turso_url or turso_token:
        if not (turso_url and turso_token):
            raise DBError(_ERRO_CONFIG)
        return TursoDB(turso_url, turso_token), bool(admin_ok)
    path = os.environ.get("LAYONWORK_DB", "").strip() or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "layonwork-local.db")
    return LocalDB(path), False


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS usuarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tipo TEXT NOT NULL CHECK (tipo IN ('empresa','freelancer')),
        nome TEXT NOT NULL,
        telefone TEXT NOT NULL UNIQUE,
        cpf TEXT,
        chave_pix TEXT,
        chave_pix_tipo TEXT,
        chave_pix_declaracao_em TEXT,
        isenta_cobranca INTEGER NOT NULL DEFAULT 0,
        isenta_cobranca_em TEXT,
        cidade TEXT NOT NULL DEFAULT '',
        senha_hash TEXT NOT NULL,
        bloqueado INTEGER NOT NULL DEFAULT 0,
        consentimento_lgpd INTEGER NOT NULL DEFAULT 0,
        criado_em TEXT NOT NULL
    )""",
    # Logo da empresa / foto do freelancer: BLOB no banco (o disco do
    # Render free é efêmero). Uma imagem por usuário; o tipo (logo x foto)
    # vem do perfil do dono. Migração idempotente via IF NOT EXISTS.
    """CREATE TABLE IF NOT EXISTS imagens_perfil (
        usuario_id INTEGER PRIMARY KEY REFERENCES usuarios(id),
        mime TEXT NOT NULL,
        dados BLOB NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS sessoes (
        token TEXT PRIMARY KEY,
        usuario_id INTEGER,
        papel TEXT NOT NULL,
        criado_em TEXT NOT NULL,
        expira_em TEXT NOT NULL,
        ultima_atividade_em TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS categorias (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nome TEXT NOT NULL UNIQUE,
        ativa INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS diarias (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        empresa_id INTEGER NOT NULL REFERENCES usuarios(id),
        funcao TEXT NOT NULL,
        categoria TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL,
        inicio TEXT NOT NULL,
        termino TEXT NOT NULL,
        valor_centavos INTEGER NOT NULL DEFAULT 0,
        prazo_pagamento_dias INTEGER NOT NULL DEFAULT 0,
        vagas INTEGER NOT NULL DEFAULT 1,
        cidade TEXT NOT NULL DEFAULT '',
        local TEXT NOT NULL DEFAULT '',
        descricao TEXT NOT NULL DEFAULT '',
        libera_prioritarios_em TEXT NOT NULL,
        libera_geral_em TEXT,
        status TEXT NOT NULL DEFAULT 'ativa'
            CHECK (status IN ('ativa','pausada','cancelada')),
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS prioritarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        empresa_id INTEGER NOT NULL REFERENCES usuarios(id),
        telefone TEXT NOT NULL,
        nome TEXT NOT NULL DEFAULT '',
        freelancer_id INTEGER REFERENCES usuarios(id),
        criado_em TEXT NOT NULL,
        UNIQUE (empresa_id, telefone)
    )""",
    """CREATE TABLE IF NOT EXISTS interesses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        diaria_id INTEGER NOT NULL REFERENCES diarias(id),
        freelancer_id INTEGER NOT NULL REFERENCES usuarios(id),
        status TEXT NOT NULL DEFAULT 'interessado'
            CHECK (status IN ('interessado','confirmado','nao_confirmado',
                              'desistiu','cancelado')),
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL,
        UNIQUE (diaria_id, freelancer_id)
    )""",
    """CREATE TABLE IF NOT EXISTS notificacoes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
        tipo TEXT NOT NULL,
        titulo TEXT NOT NULL,
        mensagem TEXT NOT NULL DEFAULT '',
        diaria_id INTEGER,
        chave TEXT UNIQUE,
        lida INTEGER NOT NULL DEFAULT 0,
        criado_em TEXT NOT NULL
    )""",
    # Avaliações dos dois lados (empresa <-> freelancer), uma por diária
    # por lado, só de quem foi confirmado e após o término. Oculta pelo
    # admin sai das médias/listagens mas fica registrada (moderação).
    """CREATE TABLE IF NOT EXISTS avaliacoes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        diaria_id INTEGER NOT NULL REFERENCES diarias(id),
        avaliador_id INTEGER NOT NULL REFERENCES usuarios(id),
        avaliado_id INTEGER NOT NULL REFERENCES usuarios(id),
        estrelas INTEGER NOT NULL CHECK (estrelas BETWEEN 1 AND 5),
        comentario TEXT NOT NULL DEFAULT '',
        oculta INTEGER NOT NULL DEFAULT 0,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL,
        UNIQUE (diaria_id, avaliador_id)
    )""",
    # Assinaturas de Web Push (PWA) por usuário/dispositivo. Endpoint e
    # chaves são dados do aparelho: nunca vão para log, página ou auditoria.
    """CREATE TABLE IF NOT EXISTS push_assinaturas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
        endpoint TEXT NOT NULL UNIQUE,
        p256dh TEXT NOT NULL DEFAULT '',
        auth TEXT NOT NULL DEFAULT '',
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    # Configuração interna do sistema (ex.: par de chaves VAPID do push,
    # gerado pelo próprio sistema e persistido aqui — o admin não precisa
    # gerar nem colar chave nenhuma). Valor pode conter segredo: nunca
    # expor em página, health, log ou auditoria.
    """CREATE TABLE IF NOT EXISTS configuracao_sistema (
        chave TEXT PRIMARY KEY,
        valor TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS auditoria (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ator TEXT NOT NULL,
        acao TEXT NOT NULL,
        detalhe TEXT NOT NULL DEFAULT '',
        criado_em TEXT NOT NULL
    )""",
    # Lista de presença por diária: a empresa marca presente/ausente de
    # TODOS os confirmados e só então fecha a lista — fechar gera a
    # contabilidade do pagamento. Uma lista por diária.
    """CREATE TABLE IF NOT EXISTS listas_presenca (
        diaria_id INTEGER PRIMARY KEY REFERENCES diarias(id),
        status TEXT NOT NULL DEFAULT 'aberta'
            CHECK (status IN ('aberta','fechada')),
        total_centavos INTEGER NOT NULL DEFAULT 0,
        fechada_em TEXT,
        fechada_por INTEGER,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    # Presença de cada confirmado + contabilidade: presente = valor da
    # diária a pagar; ausente = R$ 0. pago_em = empresa marcou que pagou
    # (registro informativo, sem processar pagamento);
    # recebimento_confirmado_em = freelancer confirmou que recebeu.
    # bloqueio_id liga a ausência ao bloqueio por faltas que ela gerou
    # (falta já contabilizada não gera outro bloqueio sozinha).
    """CREATE TABLE IF NOT EXISTS presencas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        diaria_id INTEGER NOT NULL REFERENCES diarias(id),
        freelancer_id INTEGER NOT NULL REFERENCES usuarios(id),
        status TEXT NOT NULL CHECK (status IN ('presente','ausente')),
        valor_centavos INTEGER NOT NULL DEFAULT 0,
        marcado_em TEXT NOT NULL,
        marcado_por INTEGER,
        pago_em TEXT,
        recebimento_confirmado_em TEXT,
        bloqueio_id INTEGER,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL,
        UNIQUE (diaria_id, freelancer_id)
    )""",
    # Bloqueio por faltas: 3 ausências em listas fechadas = bloqueio em
    # TODAS as empresas, progressivo (7, 14, 30, 60, 90 dias). Vigente
    # enquanto agora < fim_em e não desbloqueado pelo admin.
    """CREATE TABLE IF NOT EXISTS bloqueios_falta (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        freelancer_id INTEGER NOT NULL REFERENCES usuarios(id),
        ciclo INTEGER NOT NULL DEFAULT 1,
        dias INTEGER NOT NULL DEFAULT 7,
        faltas INTEGER NOT NULL DEFAULT 3,
        inicio_em TEXT NOT NULL,
        fim_em TEXT NOT NULL,
        desbloqueado_em TEXT,
        desbloqueado_por TEXT,
        criado_em TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_diarias_empresa ON diarias(empresa_id)",
    "CREATE INDEX IF NOT EXISTS idx_interesses_diaria ON interesses(diaria_id)",
    "CREATE INDEX IF NOT EXISTS idx_interesses_freelancer ON interesses(freelancer_id)",
    "CREATE INDEX IF NOT EXISTS idx_notificacoes_usuario ON notificacoes(usuario_id, lida)",
    "CREATE INDEX IF NOT EXISTS idx_prioritarios_freelancer ON prioritarios(freelancer_id)",
    "CREATE INDEX IF NOT EXISTS idx_diarias_status_inicio ON diarias(status, inicio)",
    "CREATE INDEX IF NOT EXISTS idx_interesses_diaria_status ON interesses(diaria_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_notificacoes_nao_lidas ON notificacoes(usuario_id, lida, id)",
    "CREATE INDEX IF NOT EXISTS idx_avaliacoes_avaliado ON avaliacoes(avaliado_id, oculta)",
    "CREATE INDEX IF NOT EXISTS idx_avaliacoes_diaria ON avaliacoes(diaria_id)",
    "CREATE INDEX IF NOT EXISTS idx_push_usuario ON push_assinaturas(usuario_id)",
    # Dashboard do admin: séries por dia, presença e recortes sem varrer
    # tabela inteira a cada polling.
    "CREATE INDEX IF NOT EXISTS idx_usuarios_tipo_criado ON usuarios(tipo, criado_em)",
    "CREATE INDEX IF NOT EXISTS idx_diarias_criado ON diarias(criado_em)",
    "CREATE INDEX IF NOT EXISTS idx_diarias_categoria ON diarias(categoria)",
    "CREATE INDEX IF NOT EXISTS idx_diarias_cidade ON diarias(cidade)",
    "CREATE INDEX IF NOT EXISTS idx_interesses_criado ON interesses(criado_em)",
    "CREATE INDEX IF NOT EXISTS idx_interesses_status_atualizado "
    "ON interesses(status, atualizado_em)",
    "CREATE INDEX IF NOT EXISTS idx_avaliacoes_criado ON avaliacoes(criado_em)",
    # idx_sessoes_atividade fica fora do SCHEMA: em banco antigo a coluna
    # só nasce na migração abaixo, e índice antes dela quebraria a subida.
    "CREATE INDEX IF NOT EXISTS idx_notificacoes_criado ON notificacoes(criado_em)",
    "CREATE INDEX IF NOT EXISTS idx_auditoria_criado ON auditoria(criado_em)",
    # Presença/contabilidade/bloqueio: consultas por diária, por
    # freelancer e agregações da dashboard sem varrer tabela.
    "CREATE INDEX IF NOT EXISTS idx_presencas_diaria ON presencas(diaria_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_presencas_freelancer "
    "ON presencas(freelancer_id, status, bloqueio_id)",
    "CREATE INDEX IF NOT EXISTS idx_listas_presenca_status "
    "ON listas_presenca(status, fechada_em)",
    "CREATE INDEX IF NOT EXISTS idx_bloqueios_falta_freelancer "
    "ON bloqueios_falta(freelancer_id, fim_em)",
    # Prazo de pagamento: filtro do freelancer e vencimentos/atrasos.
    "CREATE INDEX IF NOT EXISTS idx_presencas_pagamento "
    "ON presencas(status, pago_em, diaria_id)",
    # Cobrança da plataforma (versão com checkout Mercado Pago): as
    # primeiras 10 confirmações trabalhadas de cada empresa são
    # gratuitas (teste); da 11ª em diante, fatura semanal = R$ 10 por
    # freelancer confirmado que trabalhou (presença em lista fechada).
    # Saldo = total - pago;
    # vencida além da carência pausa a publicação de novas diárias.
    """CREATE TABLE IF NOT EXISTS faturas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        empresa_id INTEGER NOT NULL REFERENCES usuarios(id),
        semana_inicio TEXT NOT NULL,
        semana_fim TEXT NOT NULL,
        vencimento TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'aberta'
            CHECK (status IN ('aberta','paga','cancelada')),
        total_centavos INTEGER NOT NULL DEFAULT 0,
        valor_pago_centavos INTEGER NOT NULL DEFAULT 0,
        qtd_itens INTEGER NOT NULL DEFAULT 0,
        forma_pagamento TEXT,
        paga_em TEXT,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    # Item da fatura: confirmação trabalhada ou ajuste (crédito/débito
    # de correção de presença, excedente). Chave única = idempotência:
    # a mesma presença nunca é cobrada duas vezes.
    """CREATE TABLE IF NOT EXISTS itens_fatura (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fatura_id INTEGER NOT NULL REFERENCES faturas(id),
        presenca_id INTEGER,
        diaria_id INTEGER,
        freelancer_id INTEGER,
        data TEXT NOT NULL,
        descricao TEXT NOT NULL DEFAULT '',
        valor_centavos INTEGER NOT NULL,
        preco_centavos INTEGER NOT NULL DEFAULT 0,
        gratuito INTEGER NOT NULL DEFAULT 0,
        isento INTEGER NOT NULL DEFAULT 0,
        tipo TEXT NOT NULL DEFAULT 'confirmacao'
            CHECK (tipo IN ('confirmacao','ajuste_credito',
                            'ajuste_debito')),
        chave TEXT UNIQUE,
        criado_em TEXT NOT NULL
    )""",
    # Cobrança Pix gerada no Mercado Pago para o saldo exato da fatura.
    # qr_code é o copia-e-cola; qr_code_base64 é a imagem do QR.
    """CREATE TABLE IF NOT EXISTS cobrancas_pix (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fatura_id INTEGER NOT NULL REFERENCES faturas(id),
        mp_payment_id TEXT NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'pending',
        qr_code TEXT NOT NULL DEFAULT '',
        qr_code_base64 TEXT NOT NULL DEFAULT '',
        valor_centavos INTEGER NOT NULL,
        expira_em TEXT NOT NULL,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
    # Liberação manual do admin: empresa publica apesar da fatura
    # vencida liberada; fatura nova vencida pausa de novo.
    """CREATE TABLE IF NOT EXISTS cobranca_liberacoes (
        empresa_id INTEGER NOT NULL REFERENCES usuarios(id),
        fatura_id INTEGER NOT NULL REFERENCES faturas(id),
        liberado_em TEXT NOT NULL,
        liberado_por TEXT NOT NULL DEFAULT 'admin',
        UNIQUE (empresa_id, fatura_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_faturas_empresa "
    "ON faturas(empresa_id, status, vencimento)",
    "CREATE INDEX IF NOT EXISTS idx_faturas_semana "
    "ON faturas(semana_inicio, status)",
    "CREATE INDEX IF NOT EXISTS idx_itens_fatura_fatura "
    "ON itens_fatura(fatura_id, data)",
    "CREATE INDEX IF NOT EXISTS idx_cobrancas_pix_fatura "
    "ON cobrancas_pix(fatura_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_itens_fatura_gratuito "
    "ON itens_fatura(gratuito, presenca_id)",
    # Portaria da empresa: página exclusiva por link (token longo,
    # revogável/regenerável) com os confirmados de hoje/próximas horas
    # para liberar a entrada. Uma portaria por empresa; o admin da
    # empresa copia o sublink e envia à portaria (sem e-mail — coluna
    # `email` é legado, sem uso). Token nunca vai para log/auditoria.
    """CREATE TABLE IF NOT EXISTS portarias (
        empresa_id INTEGER PRIMARY KEY REFERENCES usuarios(id),
        nome TEXT NOT NULL DEFAULT 'Portaria',
        email TEXT,
        token TEXT UNIQUE,
        ativo INTEGER NOT NULL DEFAULT 1,
        criado_em TEXT NOT NULL,
        atualizado_em TEXT NOT NULL
    )""",
]

CATEGORIAS_INICIAIS = [
    "Garçom", "Churrasqueiro", "Logística / Estoque", "Serviços gerais",
    "Cozinha", "Limpeza", "Entregador", "Vendedor", "Outros",
]


def inicializar(db):
    db.executescript(SCHEMA)
    # Migração idempotente: banco criado antes do CPF obrigatório ganha a
    # coluna sem apagar dados. Contas antigas ficam com cpf NULL (login não
    # quebra); o índice único ignora NULLs, então várias contas antigas
    # coexistem, mas nenhum CPF novo pode repetir.
    colunas = [l["name"] for l in db.query("PRAGMA table_info(usuarios)")]
    if "cpf" not in colunas:
        db.execute("ALTER TABLE usuarios ADD COLUMN cpf TEXT")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_usuarios_cpf "
               "ON usuarios(cpf)")
    # Migração idempotente: presença ("online agora" na dashboard do
    # admin) precisa da última atividade de cada sessão. Sessões antigas
    # ficam NULL = não contam como online até a próxima requisição.
    colunas_sessao = [l["name"] for l in db.query("PRAGMA table_info(sessoes)")]
    if "ultima_atividade_em" not in colunas_sessao:
        db.execute("ALTER TABLE sessoes ADD COLUMN ultima_atividade_em TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_sessoes_atividade "
               "ON sessoes(ultima_atividade_em)")
    # Migração idempotente: diária antiga ganha prazo de pagamento com o
    # padrão "no mesmo dia" (0), sem apagar nem alterar mais nada.
    colunas_diaria = [l["name"] for l in db.query("PRAGMA table_info(diarias)")]
    if "prazo_pagamento_dias" not in colunas_diaria:
        db.execute("ALTER TABLE diarias ADD COLUMN "
                   "prazo_pagamento_dias INTEGER NOT NULL DEFAULT 0")
    db.execute("CREATE INDEX IF NOT EXISTS idx_diarias_prazo_pagamento "
               "ON diarias(prazo_pagamento_dias)")
    # Migração idempotente (versão com checkout): e-mail de cobrança da
    # empresa, pedido pelo Mercado Pago ao gerar o Pix. Opcional e
    # preenchido na própria página da fatura.
    if "email_cobranca" not in colunas:
        db.execute("ALTER TABLE usuarios ADD COLUMN email_cobranca TEXT")
    # Migração idempotente (chave Pix do freelancer): freelancer novo
    # cadastra a chave (conta no mesmo CPF do cadastro, com declaração);
    # conta antiga fica NULL e vê aviso no painel — login não quebra e
    # nenhum dado existente é tocado. A chave só é exibida à empresa
    # dona da diária após a confirmação (regra no domínio/templates).
    for coluna_pix in ("chave_pix", "chave_pix_tipo",
                       "chave_pix_declaracao_em"):
        if coluna_pix not in colunas:
            db.execute(f"ALTER TABLE usuarios ADD COLUMN {coluna_pix} TEXT")
    # Migração idempotente (limite gratuito de teste): item de fatura
    # ganha o preço da época e a marca de gratuito (cota de teste).
    # Item antigo: gratuito = 0 e preço = valor já faturado.
    colunas_item = [l["name"] for l in
                    db.query("PRAGMA table_info(itens_fatura)")]
    if "preco_centavos" not in colunas_item:
        db.execute("ALTER TABLE itens_fatura ADD COLUMN "
                   "preco_centavos INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE itens_fatura SET preco_centavos = "
                   "valor_centavos WHERE tipo = 'confirmacao'")
    if "gratuito" not in colunas_item:
        db.execute("ALTER TABLE itens_fatura ADD COLUMN "
                   "gratuito INTEGER NOT NULL DEFAULT 0")
    db.execute("CREATE INDEX IF NOT EXISTS idx_itens_fatura_gratuito "
               "ON itens_fatura(gratuito, presenca_id)")
    # Migração idempotente (isenção da taxa, decisão do admin geral):
    # empresa marcada isenta não gera cobrança (item a R$ 0 "isento",
    # sem consumir a cota de teste). Conta existente nasce NÃO isenta;
    # item antigo nasce não isento. Nada disso aparece em página
    # pública/de vendas — só admin e a própria empresa no extrato.
    if "isenta_cobranca" not in colunas:
        db.execute("ALTER TABLE usuarios ADD COLUMN isenta_cobranca "
                   "INTEGER NOT NULL DEFAULT 0")
    if "isenta_cobranca_em" not in colunas:
        db.execute("ALTER TABLE usuarios ADD COLUMN isenta_cobranca_em "
                   "TEXT")
    if "isento" not in colunas_item:
        db.execute("ALTER TABLE itens_fatura ADD COLUMN isento "
                   "INTEGER NOT NULL DEFAULT 0")
    # Um INSERT só (antes eram 9 roundtrips ao Turso a cada subida).
    valores = ",".join("(?) " for _ in CATEGORIAS_INICIAIS).replace(" ", "")
    db.execute(f"INSERT OR IGNORE INTO categorias (nome) VALUES {valores}",
               tuple(CATEGORIAS_INICIAIS))
