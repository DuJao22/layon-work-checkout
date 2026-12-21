"""Evolução 2026-12-21: performance, PWA, avaliações e push.

Tudo local e mockado onde há rede: nenhum push real é enviado nos testes.
"""
import gzip
import http.client
import json
import os
import re
import struct
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"

from layonwork import domain as dom  # noqa: E402
from layonwork import push as push_mod  # noqa: E402
from layonwork import pwa  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App, criar_handler, ASSET_VERSAO  # noqa: E402

CPF1, CPF2, CPF3 = "52998224725", "39053344705", "14538206717"


def banco_temporario():
    db = LocalDB(tempfile.mktemp(suffix=".db"))
    inicializar(db)
    return db


def cenario(db, termino_passado=True):
    """Empresa + freelancer confirmado numa diária (encerrada ou não)."""
    empresa = dom.cadastrar(db, "empresa", "Bar do Zé", "31999990001",
                            CPF1, "Contagem", "senha123", 1)
    free = dom.cadastrar(db, "freelancer", "Ana Silva", "31999990002",
                         CPF2, "Contagem", "senha123", 1)
    outro = dom.cadastrar(db, "freelancer", "Beto Lima", "31999990003",
                          CPF3, "Contagem", "senha123", 1)
    base = dom.agora() + timedelta(days=-1 if termino_passado else 1)
    diaria = dom.publicar_diaria(db, empresa["id"], {
        "funcao": "Garçom", "categoria": "Garçom",
        "data": base.strftime("%Y-%m-%d"), "inicio": "14:00",
        "termino": "22:00", "valor": "150,00", "prazo_pagamento_dias": 7, "vagas": 2,
        "cidade": "Contagem",
        "libera_prioritarios_em": dom.fmt_dt(base - timedelta(days=2))[:16],
        "libera_geral_em": dom.fmt_dt(base - timedelta(days=2, hours=-1))[:16]})
    # EU VOU/confirmar "no passado" da diária: usa momento antes do início.
    momento = base - timedelta(hours=12)
    dom.eu_vou(db, free["id"], diaria["id"], momento=momento)
    interesse = db.query("SELECT id FROM interesses WHERE diaria_id = ?",
                         (diaria["id"],))[0]
    dom.confirmar(db, empresa["id"], diaria["id"], interesse["id"])
    return empresa, free, outro, diaria


class TestAvaliacoes(unittest.TestCase):
    def setUp(self):
        self.db = banco_temporario()
        self.empresa, self.free, self.outro, self.diaria = cenario(self.db)

    def test_dois_lados_avaliam_e_media(self):
        dom.avaliar(self.db, self.free, self.diaria["id"], 5, "Pagou certinho")
        dom.avaliar_freelancer(self.db, self.empresa, self.diaria["id"],
                               self.free["id"], 4, "Pontual")
        self.assertEqual(dom.reputacao(self.db, self.empresa["id"]),
                         {"media": 5.0, "qtd": 1})
        self.assertEqual(dom.reputacao(self.db, self.free["id"]),
                         {"media": 4.0, "qtd": 1})
        recebidas = dom.avaliacoes_recebidas(self.db, self.empresa["id"])
        self.assertEqual(recebidas[0]["comentario"], "Pagou certinho")
        self.assertEqual(recebidas[0]["avaliador_nome"], "Ana Silva")

    def test_editar_a_propria_nao_duplica(self):
        dom.avaliar(self.db, self.free, self.diaria["id"], 3, "regular")
        dom.avaliar(self.db, self.free, self.diaria["id"], 5, "melhorou")
        rep = dom.reputacao(self.db, self.empresa["id"])
        self.assertEqual((rep["media"], rep["qtd"]), (5.0, 1))
        linha = self.db.query("SELECT * FROM avaliacoes")[0]
        self.assertGreaterEqual(linha["atualizado_em"], linha["criado_em"])

    def test_antes_do_termino_barra(self):
        db = banco_temporario()
        empresa, free, _, diaria = cenario(db, termino_passado=False)
        with self.assertRaises(dom.Erro):
            dom.avaliar(db, free, diaria["id"], 5)
        with self.assertRaises(dom.Erro):
            dom.avaliar_freelancer(db, empresa, diaria["id"], free["id"], 5)

    def test_nao_confirmado_e_terceiro_barram(self):
        with self.assertRaises(dom.Erro):  # outro nem clicou EU VOU
            dom.avaliar(self.db, self.outro, self.diaria["id"], 1)
        with self.assertRaises(dom.Erro):  # empresa avaliando não confirmado
            dom.avaliar_freelancer(self.db, self.empresa, self.diaria["id"],
                                   self.outro["id"], 1)
        with self.assertRaises(dom.Erro):  # estrelas fora da faixa
            dom.avaliar(self.db, self.free, self.diaria["id"], 6)

    def test_moderacao_oculta_da_media_e_da_lista(self):
        dom.avaliar(self.db, self.free, self.diaria["id"], 1, "abusivo")
        aid = self.db.query("SELECT id FROM avaliacoes")[0]["id"]
        dom.ocultar_avaliacao(self.db, aid)
        self.assertEqual(dom.reputacao(self.db, self.empresa["id"])["qtd"], 0)
        self.assertEqual(dom.avaliacoes_recebidas(self.db, self.empresa["id"]), [])
        # Continua registrada no banco; reexibir volta.
        self.assertEqual(len(self.db.query("SELECT id FROM avaliacoes")), 1)
        dom.ocultar_avaliacao(self.db, aid, ocultar=False)
        self.assertEqual(dom.reputacao(self.db, self.empresa["id"])["qtd"], 1)


class TestPushDominio(unittest.TestCase):
    def setUp(self):
        self.db = banco_temporario()
        self.empresa, self.free, _, _ = cenario(self.db)

    def test_assinatura_salva_e_removida(self):
        dom.salvar_assinatura_push(self.db, self.empresa["id"],
                                   "https://push.exemplo/abc", "chave", "auth")
        subs = dom.assinaturas_push(self.db, self.empresa["id"])
        self.assertEqual(len(subs), 1)
        # Endpoint/chaves nunca na auditoria.
        auditoria = str(self.db.query("SELECT * FROM auditoria"))
        self.assertNotIn("push.exemplo", auditoria)
        self.assertTrue(dom.remover_assinatura_push(
            self.db, self.empresa["id"], "https://push.exemplo/abc"))
        self.assertEqual(dom.assinaturas_push(self.db, self.empresa["id"]), [])

    def test_vapid_assina_e_verifica(self):
        publica, privada = push_mod.gerar_par_vapid()
        env = {"VAPID_PUBLIC_KEY": publica, "VAPID_PRIVATE_KEY": privada,
               "VAPID_SUBJECT": "mailto:teste@exemplo.com"}
        self.assertTrue(push_mod.configurado(env))
        cfg = push_mod.configuracao(env)
        jwt = push_mod._jwt_vapid(cfg, "https://push.exemplo/abc")
        cab, corpo, assinatura = jwt.split(".")
        import base64
        dec = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertEqual(json.loads(dec(corpo))["aud"], "https://push.exemplo")
        self.assertTrue(push_mod.verificar_es256(
            dec(publica), f"{cab}.{corpo}".encode(), dec(assinatura)))

    def test_envio_mockado_e_assinatura_morta(self):
        publica, privada = push_mod.gerar_par_vapid()
        env = {"VAPID_PUBLIC_KEY": publica, "VAPID_PRIVATE_KEY": privada,
               "VAPID_SUBJECT": "mailto:teste@exemplo.com"}
        dom.salvar_assinatura_push(self.db, self.empresa["id"],
                                   "https://push.exemplo/viva")
        dom.salvar_assinatura_push(self.db, self.empresa["id"],
                                   "https://push.exemplo/morta")
        chamadas = []

        def enviar_falso(endpoint, headers):
            chamadas.append((endpoint, headers))
            return 410 if endpoint.endswith("morta") else 201

        aceitos = push_mod.enviar_para_usuario(
            self.db, self.empresa["id"], env=env, enviar_http=enviar_falso)
        self.assertEqual(aceitos, 1)
        self.assertEqual(len(chamadas), 2)
        self.assertIn("vapid t=", chamadas[0][1]["Authorization"])
        restantes = dom.assinaturas_push(self.db, self.empresa["id"])
        self.assertEqual([r["endpoint"] for r in restantes],
                         ["https://push.exemplo/viva"])

    def test_sem_env_vapid_gera_sozinho(self):
        # Sem variáveis de ambiente o sistema gera o par, persiste no
        # banco e envia — ninguém precisa gerar chave manualmente.
        dom.salvar_assinatura_push(self.db, self.empresa["id"],
                                   "https://push.exemplo/abc")
        chamadas = []
        aceitos = push_mod.enviar_para_usuario(
            self.db, self.empresa["id"], env={},
            enviar_http=lambda e, h: chamadas.append((e, h)) or 201)
        self.assertEqual(aceitos, 1)
        self.assertIn("vapid t=", chamadas[0][1]["Authorization"])
        self.assertTrue(push_mod.configurado({}, db=self.db))
        self.assertTrue(push_mod.chave_publica({}, db=self.db))
        # Sem banco e sem ambiente, continua sem configurar (sem quebrar).
        self.assertFalse(push_mod.configurado({}))
        self.assertEqual(push_mod.chave_publica({}), "")


class TestPWA(unittest.TestCase):
    def test_manifest_completo(self):
        m = json.loads(pwa.manifest_json())
        self.assertEqual(m["short_name"], "Layon Work")
        self.assertEqual(m["display"], "standalone")
        self.assertEqual(m["start_url"], "/")
        tamanhos = {(i["sizes"], i["purpose"]) for i in m["icons"]}
        self.assertIn(("192x192", "any"), tamanhos)
        self.assertIn(("512x512", "any"), tamanhos)
        self.assertIn(("512x512", "maskable"), tamanhos)

    def test_icones_png_validos(self):
        for nome, lado in (("192.png", 192), ("512.png", 512),
                           ("maskable-512.png", 512)):
            dados = pwa.icone(nome)
            self.assertTrue(dados.startswith(b"\x89PNG\r\n\x1a\n"))
            largura, altura = struct.unpack(">II", dados[16:24])
            self.assertEqual((largura, altura), (lado, lado))
        self.assertIsNone(pwa.icone("999.png"))

    def test_service_worker_seguro(self):
        sw = pwa.service_worker("abc123").decode()
        self.assertIn("layon-work-abc123", sw)
        self.assertIn("/offline", sw)
        self.assertIn('e.request.mode === "navigate"', sw)
        self.assertIn("/api/avisos/ultimo", sw)
        # Navegação nunca vai para o cache (só shell/estático).
        self.assertNotIn("c.put(e.request", sw.split("navigate")[1])


class Cliente:
    def __init__(self, porta):
        self.porta, self.cookie = porta, ""

    def pedir(self, metodo, caminho, dados=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta, timeout=10)
        corpo = urlencode(dados) if dados is not None else None
        h = {"Cookie": self.cookie}
        if corpo is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
        h.update(headers or {})
        conn.request(metodo, caminho, corpo, h)
        resp = conn.getresponse()
        bruto = resp.read()
        cab = {k.lower(): v for k, v in resp.getheaders()}
        if cab.get("set-cookie", "").startswith("sessao="):
            self.cookie = cab["set-cookie"].split(";")[0]
        conn.close()
        return resp.status, cab, bruto

    def csrf(self, caminho):
        _, _, html = self.pedir("GET", caminho)
        m = re.search(rb'name="csrf" (?:value|content)="([^"]+)"', html)
        assert m, caminho
        return m.group(1).decode()


class TestHTTPPerformancePWA(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = banco_temporario()
        cls.app = App(db=cls.db, configurado=False)
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0),
                                           criar_handler(cls.app))
        cls.porta = cls.servidor.server_address[1]
        threading.Thread(target=cls.servidor.serve_forever,
                         daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def test_estatico_cache_etag_304_e_gzip(self):
        c = Cliente(self.porta)
        caminho = f"/static/style.css?v={ASSET_VERSAO}"
        status, cab, corpo = c.pedir("GET", caminho)
        self.assertEqual(status, 200)
        self.assertIn("immutable", cab["cache-control"])
        self.assertTrue(cab["etag"])
        status, _, corpo304 = c.pedir(
            "GET", caminho, headers={"If-None-Match": cab["etag"]})
        self.assertEqual((status, corpo304), (304, b""))
        status, cab_gz, corpo_gz = c.pedir(
            "GET", caminho, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(cab_gz.get("content-encoding"), "gzip")
        self.assertEqual(gzip.decompress(corpo_gz), corpo)
        self.assertLess(len(corpo_gz), len(corpo))

    def test_html_gzip_e_keepalive(self):
        c = Cliente(self.porta)
        status, cab, corpo = c.pedir("GET", "/",
                                     headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(cab.get("connection"), "keep-alive")
        if cab.get("content-encoding") == "gzip":
            corpo = gzip.decompress(corpo)
        html = corpo.decode()
        self.assertIn('rel="manifest"', html)
        self.assertIn("apple-touch-icon", html)
        self.assertIn(f"/static/app.js?v={ASSET_VERSAO}", html)
        self.assertIn("data-instalar", html)

    def test_rotas_pwa_mime(self):
        c = Cliente(self.porta)
        status, cab, corpo = c.pedir("GET", "/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertIn("application/manifest+json", cab["content-type"])
        self.assertEqual(json.loads(corpo)["short_name"], "Layon Work")
        status, cab, corpo = c.pedir("GET", "/sw.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", cab["content-type"])
        self.assertEqual(cab.get("service-worker-allowed"), "/")
        status, cab, corpo = c.pedir("GET", "/icones/192.png")
        self.assertEqual((status, cab["content-type"]), (200, "image/png"))
        status, _, _ = c.pedir("GET", "/offline")
        self.assertEqual(status, 200)

    def test_fluxo_avaliacao_push_e_sino(self):
        empresa, free, _, diaria = cenario(self.db)
        emp, fre = Cliente(self.porta), Cliente(self.porta)
        emp.pedir("POST", "/login", {"telefone": "31999990001",
                                     "senha": "senha123"})
        fre.pedir("POST", "/login", {"telefone": "31999990002",
                                     "senha": "senha123"})
        # Sino: empresa tem aviso de novo interesse não lido.
        status, _, corpo = emp.pedir("GET", "/api/avisos/contador")
        self.assertGreaterEqual(json.loads(corpo)["nao_lidas"], 1)
        status, _, corpo = emp.pedir("GET", "/api/avisos/ultimo")
        self.assertIn("Novo interesse", json.loads(corpo)["titulo"])
        # Push: assina (salvo no banco) e chave pública responde sem VAPID.
        token = emp.csrf("/empresa/configuracoes")
        status, _, corpo = emp.pedir("POST", "/api/push/assinar", {
            "csrf": token, "endpoint": "https://push.exemplo/http",
            "p256dh": "chave", "auth": "auth"})
        self.assertEqual(json.loads(corpo), {"ok": True})
        self.assertEqual(len(dom.assinaturas_push(self.db, empresa["id"])), 1)
        status, _, corpo = emp.pedir("GET", "/api/push/chave-publica")
        self.assertIn("configurado", json.loads(corpo))
        # Avaliações dos dois lados via HTTP, reputação visível nas telas.
        token_f = fre.csrf("/minhas-diarias")
        status, cab, _ = fre.pedir(
            "POST", f"/diarias/{diaria['id']}/avaliar",
            {"csrf": token_f, "estrelas": "5", "comentario": "Ótima empresa"})
        self.assertEqual(status, 303)
        token_e = emp.csrf(f"/empresa/diarias/{diaria['id']}")
        status, cab, _ = emp.pedir(
            "POST", f"/empresa/diarias/{diaria['id']}/avaliar/{free['id']}",
            {"csrf": token_e, "estrelas": "4", "comentario": "Pontual"})
        self.assertEqual(status, 303)
        _, _, html = fre.pedir("GET", "/perfil")
        self.assertIn("★ 4,0 (1)", html.decode())
        self.assertIn("Pontual", html.decode())
        _, _, html = emp.pedir("GET", "/empresa/configuracoes")
        self.assertIn("Ótima empresa", html.decode())


if __name__ == "__main__":
    unittest.main()
