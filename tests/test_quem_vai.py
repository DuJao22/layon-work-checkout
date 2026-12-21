"""Quem vai (pedido de João): empresa vê claramente, por diária, quem
confirmou (vai trabalhar) e quem pediu pra ir (EU VOU aguardando), com
contadores, badge de pedidos nos cards e visão de hoje/amanhã — sem
confundir com a lista de presença de fechamento (foi/não foi)."""
import http.client
import os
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
from layonwork import templates as tpl  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App, criar_handler  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780", "28625587887", "12345678909"]


class Base(unittest.TestCase):
    def setUp(self):
        self.db = LocalDB(tempfile.mktemp(suffix=".db"))
        inicializar(self.db)
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Bar do Zé", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.outra = dom.cadastrar(
            self.db, "empresa", "Buffet Sabor", "31999990009", CPFS[5],
            "Contagem", "senha123", 1)
        self.ana = dom.cadastrar(
            self.db, "freelancer", "Ana Silva", "31999990002", CPFS[1],
            "Contagem", "senha123", 1)
        self.bruno = dom.cadastrar(
            self.db, "freelancer", "Bruno Costa", "31999990003", CPFS[2],
            "Contagem", "senha123", 1)
        self.carla = dom.cadastrar(
            self.db, "freelancer", "Carla Dias", "31999990004", CPFS[3],
            "Contagem", "senha123", 1)
        self.diego = dom.cadastrar(
            self.db, "freelancer", "Diego Melo", "31999990005", CPFS[4],
            "Contagem", "senha123", 1)
        # Diária de amanhã, 2 vagas: Ana confirmada, Bruno e Carla
        # pediram, Diego pediu e desistiu.
        self.diaria = self.publicar(self.empresa, dias=1, vagas=2)
        for free in (self.ana, self.bruno, self.carla, self.diego):
            dom.eu_vou(self.db, free["id"], self.diaria["id"],
                       momento=self.agora)
        interesse_ana = self.db.query(
            "SELECT id FROM interesses WHERE diaria_id = ? "
            "AND freelancer_id = ?", (self.diaria["id"], self.ana["id"]))[0]
        dom.confirmar(self.db, self.empresa["id"], self.diaria["id"],
                      interesse_ana["id"])
        dom.desistir(self.db, self.diego["id"], self.diaria["id"],
                     momento=self.agora)

    def publicar(self, empresa, dias, vagas=2, funcao="Garçom"):
        base = self.agora + timedelta(days=dias)
        return dom.publicar_diaria(self.db, empresa["id"], {
            "funcao": funcao, "categoria": "Garçom",
            "data": base.strftime("%Y-%m-%d"), "inicio": "18:00",
            "termino": "23:00", "valor": "150,00",
            "prazo_pagamento_dias": 0, "vagas": vagas,
            "cidade": "Contagem",
            "libera_prioritarios_em":
                dom.fmt_dt(self.agora - timedelta(days=2))[:16],
            "libera_geral_em":
                dom.fmt_dt(self.agora - timedelta(days=1))[:16]})


class TestQuemVaiDominio(Base):
    def test_hoje_e_amanha_separa_confirmados_e_pedidos(self):
        # Diária de hoje inserida direto (início pode já ter passado no
        # relógio do teste; a visão do dia é só leitura).
        _, hoje_id = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, prazo_pagamento_dias, vagas, "
            "cidade, local, descricao, libera_prioritarios_em, "
            "libera_geral_em, status, criado_em, atualizado_em) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.empresa["id"], "Churrasqueiro", "Garçom",
             self.agora.strftime("%Y-%m-%d"),
             dom.fmt_dt(self.agora + timedelta(hours=2)),
             dom.fmt_dt(self.agora + timedelta(hours=6)),
             15000, 0, 1, "Contagem", "", "",
             dom.fmt_dt(self.agora - timedelta(days=2)),
             dom.fmt_dt(self.agora - timedelta(days=1)), "ativa",
             dom.fmt_dt(self.agora), dom.fmt_dt(self.agora)))
        self.db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'interessado',?,?)",
            (hoje_id, self.bruno["id"], dom.fmt_dt(self.agora),
             dom.fmt_dt(self.agora)))
        # Diária de outra empresa e diária daqui a 5 dias não entram.
        alheia = self.publicar(self.outra, dias=1)
        dom.eu_vou(self.db, self.ana["id"], alheia["id"],
                   momento=self.agora)
        self.publicar(self.empresa, dias=5, funcao="Longe")
        dias = dom.quem_vai_empresa(self.db, self.empresa["id"],
                                    momento=self.agora)
        self.assertEqual([d["rotulo"] for d in dias], ["Hoje", "Amanhã"])
        d_hoje = dias[0]["diarias"][0]
        self.assertEqual(d_hoje["funcao"], "Churrasqueiro")
        self.assertEqual([p["freelancer_nome"] for p in d_hoje["pedidos"]],
                         ["Bruno Costa"])
        d_amanha = dias[1]["diarias"][0]
        self.assertEqual(
            [p["freelancer_nome"] for p in d_amanha["confirmados"]],
            ["Ana Silva"])
        self.assertEqual(
            sorted(p["freelancer_nome"] for p in d_amanha["pedidos"]),
            ["Bruno Costa", "Carla Dias"])
        # Quem desistiu não aparece como quem vai; telefone só de quem
        # clicou EU VOU nesta empresa.
        nomes = [p["freelancer_nome"] for d in dias
                 for diaria in d["diarias"]
                 for p in diaria["confirmados"] + diaria["pedidos"]]
        self.assertNotIn("Diego Melo", nomes)
        self.assertEqual(d_amanha["confirmados"][0]["freelancer_telefone"],
                         "31999990002")

    def test_sem_diaria_hoje_amanha_vazio_e_isolamento(self):
        self.assertEqual(
            dom.quem_vai_empresa(self.db, self.outra["id"],
                                 momento=self.agora), [])

    def test_whatsapp_url(self):
        self.assertEqual(tpl.whatsapp_url("31999990002"),
                         "https://wa.me/5531999990002")
        self.assertEqual(tpl.whatsapp_url("+55 (31) 99999-0002"),
                         "https://wa.me/5531999990002")
        self.assertEqual(tpl.whatsapp_url("123"), "")


class TestQuemVaiHTTP(Base):
    def setUp(self):
        super().setUp()
        self.app = App(db=self.db, configurado=True)
        self.servidor = ThreadingHTTPServer(("127.0.0.1", 0),
                                            criar_handler(self.app))
        self.porta = self.servidor.server_address[1]
        threading.Thread(target=self.servidor.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.servidor.shutdown()

    def req(self, metodo, caminho, dados=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta,
                                          timeout=10)
        corpo = urlencode(dados) if dados else None
        headers = {}
        if corpo:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(metodo, caminho, corpo, headers)
        resp = conn.getresponse()
        texto = resp.read().decode()
        cookie_novo = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, texto, (cookie_novo.split(";")[0]
                                    if cookie_novo else cookie)

    def login(self, telefone):
        status, _, cookie = self.req(
            "POST", "/login", {"telefone": telefone, "senha": "senha123"})
        self.assertIn(status, (200, 302, 303))
        return cookie

    def test_detalhe_separa_quem_vai_com_contadores(self):
        cookie = self.login("31999990001")
        status, html, _ = self.req(
            "GET", f"/empresa/diarias/{self.diaria['id']}", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("👥 Quem vai", html)
        self.assertIn("<strong>2</strong><span>vagas</span>", html)
        self.assertIn("<strong>1</strong><span>confirmados</span>", html)
        self.assertIn("<strong>2</strong><span>pedidos aguardando</span>",
                      html)
        self.assertIn("<strong>1</strong><span>vagas faltando</span>", html)
        # Seções na ordem: confirmados, pedidos, desistências.
        i_conf = html.index("✅ Confirmados — vão trabalhar (1)")
        i_ped = html.index("🙋 Pediram pra ir — aguardando você "
                           "confirmar (2)")
        i_des = html.index("↩️ Desistências e recusados (1)")
        self.assertLess(i_conf, i_ped)
        self.assertLess(i_ped, i_des)
        self.assertLess(i_conf, html.index("Ana Silva"))
        self.assertLess(html.index("Ana Silva"), i_ped)
        self.assertLess(i_ped, html.index("Bruno Costa"))
        self.assertLess(i_des, html.index("Diego Melo"))
        # Horários e contato: confirmado em, pediu em, WhatsApp.
        self.assertIn("confirmado em", html)
        self.assertIn("pediu pra ir em", html)
        self.assertIn("https://wa.me/5531999990002", html)
        self.assertIn("✅ Confirmar", html)
        self.assertIn("Recusar", html)
        # Nomenclatura não confunde com o fechamento foi/não foi.
        self.assertIn("Lista de presença (fechamento", html)

    def test_painel_e_lista_com_badge_e_atalho(self):
        cookie = self.login("31999990001")
        status, html, _ = self.req("GET", "/empresa", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("👥 Quem vai hoje/amanhã", html)
        self.assertIn("🙋 2 pedido(s) aguardando você", html)
        self.assertIn(f"/empresa/diarias/{self.diaria['id']}#quem-vai",
                      html)
        status, html, _ = self.req("GET", "/empresa/diarias",
                                   cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("👥 Quem vai (1/2)", html)

    def test_tela_quem_vai_hoje_amanha(self):
        cookie = self.login("31999990001")
        status, html, _ = self.req("GET", "/empresa/quem-vai",
                                   cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Amanhã", html)
        self.assertIn("✅ Confirmados — vão trabalhar (1)", html)
        self.assertIn("Ana Silva", html)
        self.assertIn("🙋 Pediram pra ir — aguardando você (2)", html)
        self.assertIn("Bruno Costa", html)
        self.assertNotIn("Diego Melo", html)
        self.assertIn("faltam 1 vaga(s)", html)

    def test_isolamento_outra_empresa_e_freelancer(self):
        cookie_outra = self.login("31999990009")
        status, html, _ = self.req(
            "GET", f"/empresa/diarias/{self.diaria['id']}",
            cookie=cookie_outra)
        self.assertNotIn("Ana Silva", html)
        status, html, _ = self.req("GET", "/empresa/quem-vai",
                                   cookie=cookie_outra)
        self.assertEqual(status, 200)
        self.assertNotIn("Ana Silva", html)
        self.assertNotIn("31999990002", html)
        cookie_free = self.login("31999990002")
        status, _, _ = self.req("GET", "/empresa/quem-vai",
                                cookie=cookie_free)
        self.assertIn(status, (302, 303, 403))


if __name__ == "__main__":
    unittest.main()
