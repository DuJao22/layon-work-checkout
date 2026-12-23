"""Logo da empresa e foto do freelancer: BLOB no banco, validação por
assinatura, limite de tamanho, privacidade da foto e migração."""
import base64
import http.client
import os
import re
import sys
import threading
import unittest
from datetime import timedelta
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.setdefault("ADMIN_USUARIO", "admin-teste")
os.environ.setdefault("ADMIN_SENHA", "senha-teste-admin")

from layonwork import domain as dom  # noqa: E402
from layonwork.db import LocalDB, _turso_arg, _turso_value, inicializar  # noqa: E402
from layonwork.web import App, criar_handler  # noqa: E402

# PNG 1x1 válido; JPEG/WebP mínimos com assinatura correta.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"
WEBP = b"RIFF" + (20).to_bytes(4, "little") + b"WEBPVP8 " + b"\x00" * 8
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def banco_com_usuarios():
    db = LocalDB(":memory:")
    inicializar(db)
    empresa = dom.cadastrar(db, "empresa", "Buffet Sabor", "31999990001",
                            "529.982.247-25", "Contagem", "senha123", True)
    ana = dom.cadastrar(db, "freelancer", "Ana Silva", "31988880001",
                        "11144477735", "Contagem", "senha123", True, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
    bruno = dom.cadastrar(db, "freelancer", "Bruno Lima", "31988880002",
                          "390.533.447-05", "Contagem", "senha123", True, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
    return db, empresa, ana, bruno


class TestValidacaoImagem(unittest.TestCase):
    def test_formatos_aceitos_pela_assinatura(self):
        self.assertEqual(dom.validar_imagem(PNG), "image/png")
        self.assertEqual(dom.validar_imagem(JPEG), "image/jpeg")
        self.assertEqual(dom.validar_imagem(WEBP), "image/webp")

    def test_disfarcado_e_svg_rejeitados(self):
        for dados in (b"MZ executavel disfarcado de png", SVG,
                      b"<?xml version='1.0'?><svg></svg>",
                      b"\x89PNG texto qualquer sem IHDR aqui......",
                      b"", b"GIF89a" + b"\x00" * 20):
            with self.assertRaises(dom.Erro):
                dom.validar_imagem(dados)

    def test_acima_do_limite_rejeitado(self):
        grande = PNG + b"\x00" * dom.IMAGEM_MAX_BYTES
        with self.assertRaises(dom.Erro) as ctx:
            dom.validar_imagem(grande)
        self.assertIn("512 KB", str(ctx.exception))

    def test_turso_blob_roundtrip(self):
        arg = _turso_arg(PNG)
        self.assertEqual(arg["type"], "blob")
        self.assertEqual(_turso_value(arg), PNG)

    def test_turso_blob_value_e_sem_padding(self):
        # Célula fora do formato ("value" em vez de "base64", padding
        # ausente) não pode virar foto vazia servida com 200.
        b64 = base64.b64encode(PNG).decode().rstrip("=")
        self.assertEqual(_turso_value({"type": "blob", "value": b64}), PNG)
        self.assertEqual(_turso_value({"type": "blob", "base64": b64}), PNG)


class TestSalvarRemover(unittest.TestCase):
    def setUp(self):
        self.db, self.empresa, self.ana, self.bruno = banco_com_usuarios()

    def test_salvar_trocar_remover(self):
        dom.salvar_imagem(self.db, self.empresa, PNG)
        mime, dados, _ = dom.buscar_imagem(self.db, self.empresa["id"])
        self.assertEqual((mime, dados), ("image/png", PNG))
        self.assertTrue(dom.buscar_usuario(self.db, self.empresa["id"])["tem_imagem"])
        dom.salvar_imagem(self.db, self.empresa, JPEG)  # troca
        mime, dados, _ = dom.buscar_imagem(self.db, self.empresa["id"])
        self.assertEqual((mime, dados), ("image/jpeg", JPEG))
        self.assertTrue(dom.remover_imagem(self.db, self.empresa))
        self.assertIsNone(dom.buscar_imagem(self.db, self.empresa["id"]))
        self.assertFalse(dom.buscar_usuario(self.db, self.empresa["id"])["tem_imagem"])

    def test_auditoria_so_evento_sem_imagem(self):
        dom.salvar_imagem(self.db, self.ana, PNG)
        dom.remover_imagem(self.db, self.ana)
        linhas = self.db.query(
            "SELECT acao, detalhe FROM auditoria WHERE acao LIKE '%foto%'")
        self.assertEqual([l["acao"] for l in linhas],
                         ["foto_atualizada", "foto_removida"])
        self.assertTrue(all(l["detalhe"] == "" for l in linhas))

    def test_privacidade_da_foto(self):
        dom.salvar_imagem(self.db, self.ana, PNG)
        self.assertTrue(dom.pode_ver_foto(self.db, self.ana, self.ana["id"]))
        self.assertTrue(dom.pode_ver_foto(self.db, "admin", self.ana["id"]))
        self.assertFalse(dom.pode_ver_foto(self.db, self.bruno, self.ana["id"]))
        self.assertFalse(dom.pode_ver_foto(self.db, self.empresa, self.ana["id"]))
        self.assertFalse(dom.pode_ver_foto(self.db, None, self.ana["id"]))
        # depois do EU VOU numa diária dela, a empresa pode ver
        agora = dom.agora()
        diaria = dom.publicar_diaria(self.db, self.empresa["id"], {
            "funcao": "Garçom", "categoria": "Garçom",
            "data": (agora + timedelta(hours=8)).strftime("%Y-%m-%d"),
            "inicio": (agora + timedelta(hours=8)).strftime("%H:%M"),
            "termino": (agora + timedelta(hours=14)).strftime("%H:%M"),
            "valor": "150,00", "prazo_pagamento_dias": 7, "vagas": 1, "cidade": "Contagem",
            "libera_prioritarios_em": dom.fmt_dt(agora - timedelta(hours=2))[:16],
            "libera_geral_em": dom.fmt_dt(agora - timedelta(hours=1))[:16]})
        dom.eu_vou(self.db, self.ana["id"], diaria["id"])
        self.assertTrue(dom.pode_ver_foto(self.db, self.empresa, self.ana["id"]))
        interessados = dom.interessados_da_diaria(
            self.db, self.empresa["id"], diaria["id"])
        self.assertTrue(interessados[0]["freelancer_tem_foto"])
        disponiveis = dom.diarias_disponiveis(self.db, self.bruno["id"])
        self.assertIn("empresa_tem_logo", disponiveis[0])


class TestMigracao(unittest.TestCase):
    def test_banco_antigo_ganha_tabela_sem_apagar(self):
        db = LocalDB(":memory:")
        db.execute(
            "CREATE TABLE usuarios (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "tipo TEXT NOT NULL, nome TEXT NOT NULL, telefone TEXT NOT NULL UNIQUE, "
            "cidade TEXT NOT NULL DEFAULT '', senha_hash TEXT NOT NULL, "
            "bloqueado INTEGER NOT NULL DEFAULT 0, "
            "consentimento_lgpd INTEGER NOT NULL DEFAULT 0, criado_em TEXT NOT NULL)")
        db.execute(
            "INSERT INTO usuarios (tipo, nome, telefone, senha_hash, criado_em) "
            "VALUES ('empresa','Antiga','31999990009','x','2026-12-01T10:00:00')")
        inicializar(db)
        inicializar(db)  # idempotente
        self.assertEqual(db.query("SELECT nome FROM usuarios")[0]["nome"], "Antiga")
        tabelas = [l["name"] for l in db.query(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        self.assertIn("imagens_perfil", tabelas)


class Cliente:
    def __init__(self, porta):
        self.porta, self.cookie = porta, ""

    def pedir(self, metodo, caminho, dados=None, bruto=None, tipo=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        headers = {"Cookie": self.cookie}
        corpo = bruto
        if dados is not None:
            corpo = urlencode(dados).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif tipo:
            headers["Content-Type"] = tipo
        conn.request(metodo, caminho, corpo, headers)
        resp = conn.getresponse()
        conteudo = resp.read()
        for nome, valor in resp.getheaders():
            if nome.lower() == "set-cookie" and valor.startswith("sessao="):
                self.cookie = valor.split(";")[0]
        resultado = (resp.status, resp.getheader("Location") or "",
                     resp.getheader("Content-Type") or "", conteudo)
        conn.close()
        return resultado

    def csrf(self, caminho):
        _, _, _, html = self.pedir("GET", caminho)
        return re.search(r'name="csrf" value="([^"]+)"', html.decode()).group(1)


class TestMidiaHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App(db=LocalDB(":memory:"), configurado=False)
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(cls.app))
        cls.porta = cls.servidor.server_address[1]
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def test_fluxo_logo_e_foto(self):
        empresa, ana, bruno = (Cliente(self.porta) for _ in range(3))
        b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
        # cadastro já com logo/foto (opcional) via base64 do canvas
        status, destino, _, _ = empresa.pedir("POST", "/cadastro", {
            "tipo": "empresa", "nome": "Buffet Sabor", "telefone": "31999990001",
            "cpf": "529.982.247-25", "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1", "imagem_base64": b64(PNG)})
        self.assertEqual((status, destino), (303, "/empresa"))
        status, _, _, _ = ana.pedir("POST", "/cadastro", {
            "tipo": "freelancer", "chave_pix": "freelancer.teste@exemplo.com", "chave_pix_tipo": "email", "declaracao_pix": "1", "nome": "Ana Silva", "telefone": "31988880001",
            "cpf": "11144477735", "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1", "imagem_base64": b64(JPEG)})
        self.assertEqual(status, 303)
        bruno.pedir("POST", "/cadastro", {
            "tipo": "freelancer", "chave_pix": "freelancer.teste@exemplo.com", "chave_pix_tipo": "email", "declaracao_pix": "1", "nome": "Bruno Lima", "telefone": "31988880002",
            "cpf": "390.533.447-05", "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1"})
        ids = {l["telefone"]: l["id"] for l in
               self.app.db.query("SELECT id, telefone FROM usuarios")}
        emp_id, ana_id = ids["31999990001"], ids["31988880001"]

        # rota de mídia: MIME certo, bytes certos; sem imagem = 404 limpo
        status, _, tipo, corpo = ana.pedir("GET", f"/midia/logo/{emp_id}")
        self.assertEqual((status, tipo, corpo), (200, "image/png", PNG))
        status, _, tipo, corpo = ana.pedir("GET", f"/midia/foto/{ana_id}")
        self.assertEqual((status, tipo, corpo), (200, "image/jpeg", JPEG))
        # outro freelancer não vê a foto da Ana; empresa ainda não (sem EU VOU)
        self.assertEqual(bruno.pedir("GET", f"/midia/foto/{ana_id}")[0], 404)
        self.assertEqual(empresa.pedir("GET", f"/midia/foto/{ana_id}")[0], 404)
        self.assertEqual(ana.pedir("GET", "/midia/logo/9999")[0], 404)
        self.assertEqual(ana.pedir("GET", f"/midia/foto/{emp_id}")[0], 404)

        # publica diária aberta; logo aparece no card do freelancer
        agora = dom.agora()
        csrf = empresa.csrf("/empresa/diarias/nova")
        status, destino, _, _ = empresa.pedir("POST", "/empresa/diarias/nova", {
            "csrf": csrf, "funcao": "Garçom", "categoria": "Garçom",
            "data": (agora + timedelta(hours=8)).strftime("%Y-%m-%d"),
            "inicio": (agora + timedelta(hours=8)).strftime("%H:%M"),
            "termino": (agora + timedelta(hours=14)).strftime("%H:%M"),
            "valor": "150,00", "prazo_pagamento_dias": 7, "vagas": "2", "cidade": "Contagem",
            "libera_prioritarios_em": dom.fmt_dt(agora - timedelta(hours=2))[:16],
            "libera_geral_em": dom.fmt_dt(agora - timedelta(hours=1))[:16]})
        diaria_id = int(re.search(r"/empresa/diarias/(\d+)", destino).group(1))
        _, _, _, html = ana.pedir("GET", "/diarias")
        self.assertIn(f"/midia/logo/{emp_id}".encode(), html)
        _, _, _, html = empresa.pedir("GET", "/empresa")
        self.assertIn(f"/midia/logo/{emp_id}".encode(), html)

        # Ana EU VOU → empresa vê a foto dela na lista de interessados
        csrf_ana = ana.csrf("/diarias")
        ana.pedir("POST", f"/diarias/{diaria_id}/eu-vou", {"csrf": csrf_ana})
        _, _, _, html = empresa.pedir("GET", f"/empresa/diarias/{diaria_id}")
        self.assertIn(f"/midia/foto/{ana_id}".encode(), html)
        self.assertEqual(empresa.pedir("GET", f"/midia/foto/{ana_id}")[0], 200)

        # ninguém altera imagem alheia: rotas são por perfil/sessão
        csrf_bruno = bruno.csrf("/perfil")
        status, destino, _, _ = bruno.pedir("POST", "/empresa/logo", {
            "csrf": csrf_bruno, "imagem_base64": b64(PNG)})
        self.assertEqual(status, 303)  # barrado pela proteção de perfil
        csrf_emp = empresa.csrf("/empresa/configuracoes")
        status, destino, _, _ = empresa.pedir("POST", "/perfil/foto", {
            "csrf": csrf_emp, "imagem_base64": b64(PNG)})
        self.assertEqual(status, 303)
        # sem CSRF também não troca
        status, _, _, _ = ana.pedir("POST", "/perfil/foto",
                                    {"csrf": "errado", "imagem_base64": b64(PNG)})
        self.assertEqual(status, 400)

        # disfarçado, SVG e acima do limite: 400 com erro claro
        csrf_ana = ana.csrf("/perfil")
        for dados, trecho in ((b"MZ nao sou imagem", "não é uma imagem válida"),
                              (SVG, "SVG não é aceito"),
                              (PNG + b"\x00" * dom.IMAGEM_MAX_BYTES, "512 KB")):
            status, _, _, html = ana.pedir("POST", "/perfil/foto", {
                "csrf": csrf_ana, "imagem_base64": b64(dados)})
            self.assertEqual(status, 400)
            self.assertIn(trecho.encode(), html)

        # upload multipart de verdade (sem JS): troca a foto para WebP
        fronteira = "----layonworkteste"
        corpo_mp = (
            f"--{fronteira}\r\nContent-Disposition: form-data; name=\"csrf\"\r\n\r\n"
            f"{csrf_ana}\r\n--{fronteira}\r\n"
            "Content-Disposition: form-data; name=\"imagem\"; filename=\"foto.webp\"\r\n"
            "Content-Type: image/webp\r\n\r\n").encode() + WEBP + \
            f"\r\n--{fronteira}--\r\n".encode()
        status, _, _, _ = ana.pedir(
            "POST", "/perfil/foto", bruto=corpo_mp,
            tipo=f"multipart/form-data; boundary={fronteira}")
        self.assertEqual(status, 303)
        status, _, tipo, corpo = ana.pedir("GET", f"/midia/foto/{ana_id}")
        self.assertEqual((status, tipo, corpo), (200, "image/webp", WEBP))

        # remover volta para iniciais e a rota vira 404
        csrf_ana = ana.csrf("/perfil")
        status, _, _, _ = ana.pedir("POST", "/perfil/foto/remover",
                                    {"csrf": csrf_ana})
        self.assertEqual(status, 303)
        self.assertEqual(ana.pedir("GET", f"/midia/foto/{ana_id}")[0], 404)
        _, _, _, html = ana.pedir("GET", "/perfil")
        self.assertIn(b"avatar-iniciais", html)
        self.assertIn(b">AS<", html)

        # cadastro com imagem inválida não cria conta
        visitante = Cliente(self.porta)
        status, _, _, html = visitante.pedir("POST", "/cadastro", {
            "tipo": "freelancer", "chave_pix": "freelancer.teste@exemplo.com", "chave_pix_tipo": "email", "declaracao_pix": "1", "nome": "Zé", "telefone": "31977770001",
            "cpf": "11144477735", "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1", "imagem_base64": b64(SVG)})
        self.assertEqual(status, 400)
        self.assertIn("SVG não é aceito".encode(), html)


class TestUploadFotoCelular(unittest.TestCase):
    """Regressão do bug real: foto de celular (vários MB) não subia.

    O formulário mandava o arquivo original JUNTO da versão reduzida em
    base64; acima de 3 MB o servidor cortava com 413 antes de salvar.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = App(db=LocalDB(":memory:"), configurado=False)
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0), criar_handler(cls.app))
        cls.porta = cls.servidor.server_address[1]
        threading.Thread(target=cls.servidor.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    _seq = 0

    _cpfs = ["529.982.247-25", "11144477735", "390.533.447-05",
             "145.382.067-17"]

    def _empresa(self):
        type(self)._seq += 1
        self.telefone = f"3199999007{type(self)._seq}"
        c = Cliente(self.porta)
        status, _, _, html = c.pedir("POST", "/cadastro", {
            "tipo": "empresa", "nome": "Loja Celular", "telefone": self.telefone,
            "cpf": self._cpfs[type(self)._seq - 1], "cidade": "Contagem",
            "senha": "senha123", "consentimento": "1"})
        assert status == 303, html[:200]
        return c

    def _multipart_logo(self, cliente, csrf, original_mb, com_base64=True):
        foto = b"\xff\xd8\xff\xe1" + b"\x00" * (original_mb * 1024 * 1024) + b"\xff\xd9"
        fronteira = "----layonworkcelular"
        corpo = (
            f"--{fronteira}\r\nContent-Disposition: form-data; name=\"csrf\"\r\n\r\n"
            f"{csrf}\r\n--{fronteira}\r\n"
            "Content-Disposition: form-data; name=\"imagem\"; "
            "filename=\"IMG_20261221.jpg\"\r\n"
            "Content-Type: image/jpeg\r\n\r\n").encode() + foto
        if com_base64:
            corpo += (
                f"\r\n--{fronteira}\r\nContent-Disposition: form-data; "
                "name=\"imagem_base64\"\r\n\r\n").encode() + \
                base64.b64encode(PNG) + b""
        corpo += f"\r\n--{fronteira}--\r\n".encode()
        return cliente.pedir("POST", "/empresa/logo", bruto=corpo,
                             tipo=f"multipart/form-data; boundary={fronteira}")

    def test_foto_grande_com_reduzida_salva(self):
        empresa = self._empresa()
        csrf = empresa.csrf("/empresa/configuracoes")
        for mb in (4, 8):
            status, destino, _, _ = self._multipart_logo(empresa, csrf, mb)
            self.assertEqual(status, 303, f"foto de {mb} MB deveria salvar")
            self.assertIn("Logo+atualizada", destino)
        emp_id = self.app.db.query(
            "SELECT id FROM usuarios WHERE telefone=?", (self.telefone,))[0]["id"]
        status, _, tipo, corpo = empresa.pedir("GET", f"/midia/logo/{emp_id}")
        self.assertEqual((status, tipo, corpo), (200, "image/png", PNG))
        # sucesso visível na tela de configurações e no painel
        _, _, _, html = empresa.pedir(
            "GET", "/empresa/configuracoes?aviso=Logo+atualizada")
        self.assertIn("Logo atualizada".encode(), html)
        self.assertIn(f"/midia/logo/{emp_id}".encode(), html)
        _, _, _, html = empresa.pedir("GET", "/empresa")
        self.assertIn(f"/midia/logo/{emp_id}".encode(), html)

    def test_sem_js_foto_grande_erro_claro(self):
        empresa = self._empresa()
        csrf = empresa.csrf("/empresa/configuracoes")
        status, _, _, html = self._multipart_logo(empresa, csrf, 4,
                                                  com_base64=False)
        self.assertEqual(status, 400)
        self.assertIn("512 KB".encode(), html)
        self.assertIn("reduz sozinho".encode(), html)

    def test_acima_de_12mb_413_com_mensagem_e_conexao_intacta(self):
        empresa = self._empresa()
        csrf = empresa.csrf("/empresa/configuracoes")
        status, _, _, html = self._multipart_logo(empresa, csrf, 14)
        self.assertEqual(status, 413)
        self.assertIn("passou de 12 MB".encode(), html)
        # servidor continua respondendo normalmente depois do corte
        self.assertEqual(empresa.pedir("GET", "/empresa/configuracoes")[0], 200)

    def test_js_nao_envia_original_e_aceita_heic(self):
        empresa = self._empresa()
        _, _, _, html = empresa.pedir("GET", "/empresa/configuracoes")
        self.assertIn(b"image/heic", html)
        _, _, _, js = empresa.pedir("GET", "/static/app.js")
        # com a versão reduzida pronta, o arquivo original sai do envio
        self.assertIn(b"input.disabled = true", js)
        self.assertIn(b"image/heic", js)
        self.assertIn("Preparando a imagem".encode(), js)


class TestFotoAntigaQuebrada(unittest.TestCase):
    """Regressão 2026-12-22: avatar quebrado no header hospedado.

    Foto antiga gravada como TEXT (base64/repr) ou dado inválido não
    pode virar 200 com corpo que o navegador não decodifica.
    """

    def setUp(self):
        self.db, self.empresa, self.ana, self.bruno = banco_com_usuarios()
        self.app = App(db=self.db, configurado=False)
        self.token = dom.criar_sessao(self.db, self.ana["id"], "freelancer")

    def _gravar_cru(self, dados):
        self.db.execute(
            "INSERT INTO imagens_perfil (usuario_id, mime, dados, "
            "atualizado_em) VALUES (?,?,?,?) ON CONFLICT(usuario_id) "
            "DO UPDATE SET mime=excluded.mime, dados=excluded.dados, "
            "atualizado_em=excluded.atualizado_em",
            (self.ana["id"], "image/png", dados, "2026-12-22T23:43:00"))

    def _midia(self):
        return self.app.tratar(
            "GET", f"/midia/foto/{self.ana['id']}", {}, {},
            {"sessao": self.token}, {}, {})

    def test_foto_antiga_em_texto_base64_recuperada(self):
        self._gravar_cru(base64.b64encode(PNG).decode())
        mime, dados, _ = dom.buscar_imagem(self.db, self.ana["id"])
        self.assertEqual((mime, dados), ("image/png", PNG))
        status, tipo, corpo, _ = self._midia()
        self.assertEqual((status, tipo, corpo), (200, "image/png", PNG))

    def test_foto_antiga_repr_de_bytes_recuperada(self):
        self._gravar_cru(repr(PNG))
        self.assertEqual(dom.buscar_imagem(self.db, self.ana["id"])[1], PNG)

    def test_dado_invalido_404_sem_cache_nunca_200_vazio(self):
        for dados in ("", "nao-e-imagem", b"", b"\x89PNG quebrado"):
            self._gravar_cru(dados)
            self.assertIsNone(dom.buscar_imagem(self.db, self.ana["id"]))
            status, _, corpo, headers = self._midia()
            self.assertEqual(status, 404)
            self.assertIn(("Cache-Control", "no-store"), headers)

    def test_avatar_tem_fallback_iniciais_e_cache_novo(self):
        dom.salvar_imagem(self.db, self.ana, PNG)
        status, _, corpo, _ = self.app.tratar(
            "GET", "/diarias", {}, {}, {"sessao": self.token}, {}, {})
        self.assertEqual(status, 200)
        self.assertIn(b'data-iniciais="AS"', corpo)
        self.assertIn(b".2\"", corpo)  # quebra cache da foto quebrada
        _, _, js, _ = self.app.tratar("GET", "/static/app.js", {}, {}, {}, {}, {})
        self.assertIn(b"avatarFallback", js)
        self.assertIn(b"naturalWidth === 0", js)


if __name__ == "__main__":
    unittest.main()
