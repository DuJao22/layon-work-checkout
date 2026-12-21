"""Histórico para todos (pedido de João): empresa vê quem trabalhou em
cada dia, freelancer vê o histórico completo dele, empresa só vê o
freelancer no contexto das diárias dela e o admin consulta qualquer um."""
import http.client
import os
import re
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
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App, criar_handler  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780"]


class Base(unittest.TestCase):
    def setUp(self):
        self.db = LocalDB(tempfile.mktemp(suffix=".db"))
        inicializar(self.db)
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Bar do Zé", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.outra = dom.cadastrar(
            self.db, "empresa", "Buffet Sabor", "31999990009", CPFS[4],
            "Contagem", "senha123", 1)
        self.ana = dom.cadastrar(
            self.db, "freelancer", "Ana Silva", "31999990002", CPFS[1],
            "Contagem", "senha123", 1)
        self.bruno = dom.cadastrar(
            self.db, "freelancer", "Bruno Costa", "31999990003", CPFS[2],
            "Contagem", "senha123", 1)

    def diaria(self, empresa, dias_atras, valor=15000, prazo=7,
               funcao="Garçom"):
        inicio = self.agora - timedelta(days=dias_atras, hours=2)
        _, did = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, prazo_pagamento_dias, vagas, "
            "cidade, local, descricao, libera_prioritarios_em, "
            "libera_geral_em, status, criado_em, atualizado_em) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (empresa["id"], funcao, "Garçom", inicio.strftime("%Y-%m-%d"),
             dom.fmt_dt(inicio), dom.fmt_dt(inicio + timedelta(hours=8)),
             valor, prazo, 3, "Contagem", "", "",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), "ativa",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=2))))
        return did

    def fechar(self, empresa, did, marcacoes, pago=False):
        for free, status in marcacoes:
            self.db.execute(
                "INSERT INTO interesses (diaria_id, freelancer_id, status, "
                "criado_em, atualizado_em) VALUES (?,?,'confirmado',?,?)",
                (did, free["id"], dom.fmt_dt(self.agora),
                 dom.fmt_dt(self.agora)))
            dom.marcar_presenca(self.db, empresa["id"], did, free["id"],
                                status, momento=self.agora)
        dom.fechar_lista_presenca(self.db, empresa["id"], did,
                                  momento=self.agora)
        if pago:
            dom.marcar_pago(self.db, empresa["id"], did,
                            momento=self.agora)


class TestHistoricoEmpresa(Base):
    def test_quem_trabalhou_por_dia_com_valores(self):
        d1 = self.diaria(self.empresa, 1, valor=15000, prazo=7)
        self.fechar(self.empresa, d1,
                    [(self.ana, "presente"), (self.bruno, "ausente")])
        d2 = self.diaria(self.empresa, 3, valor=20000, prazo=0)
        self.fechar(self.empresa, d2, [(self.ana, "presente")], pago=True)
        # Diária de outra empresa não entra.
        d3 = self.diaria(self.outra, 1, valor=99900)
        self.fechar(self.outra, d3, [(self.ana, "presente")])
        dom.avaliar_freelancer(self.db, self.empresa, d1, self.ana["id"],
                               5, "ótima", momento=self.agora)
        hist = dom.historico_empresa(self.db, self.empresa["id"],
                                     momento=self.agora)
        self.assertEqual(len(hist["dias"]), 2)
        recente = hist["dias"][0]
        nomes = {i["freelancer_nome"]: i for i in recente["itens"]}
        self.assertEqual(nomes["Ana Silva"]["presenca_status"], "presente")
        self.assertEqual(nomes["Ana Silva"]["valor_centavos"], 15000)
        self.assertEqual(nomes["Ana Silva"]["avaliacao_dada"], 5)
        self.assertEqual(nomes["Bruno Costa"]["presenca_status"], "ausente")
        self.assertEqual(recente["presentes"], 1)
        self.assertEqual(recente["ausentes"], 1)
        self.assertEqual(recente["total_centavos"], 15000)
        t = hist["totais"]
        self.assertEqual(t["diarias_publicadas"], 2)
        self.assertEqual(t["presencas"], 2)
        self.assertEqual(t["faltas"], 1)
        self.assertEqual(t["pago_centavos"], 20000)
        self.assertEqual(t["a_pagar_centavos"], 15000)
        self.assertEqual(len(hist["diarias"]), 2)

    def test_filtro_periodo_e_busca(self):
        d1 = self.diaria(self.empresa, 1)
        self.fechar(self.empresa, d1, [(self.ana, "presente"),
                                       (self.bruno, "presente")])
        d2 = self.diaria(self.empresa, 60)
        self.fechar(self.empresa, d2, [(self.ana, "presente")])
        hist = dom.historico_empresa(self.db, self.empresa["id"],
                                     periodo_dias=30, busca="ana",
                                     momento=self.agora)
        self.assertEqual(len(hist["dias"]), 1)
        self.assertEqual(
            [i["freelancer_nome"] for i in hist["dias"][0]["itens"]],
            ["Ana Silva"])


class TestHistoricoFreelancer(Base):
    def test_completo_bate_com_presencas_e_pagamentos(self):
        d1 = self.diaria(self.empresa, 1, valor=15000, prazo=7)
        self.fechar(self.empresa, d1, [(self.ana, "presente")])
        d2 = self.diaria(self.outra, 5, valor=20000, prazo=0)
        self.fechar(self.outra, d2, [(self.ana, "presente")], pago=True)
        d3 = self.diaria(self.empresa, 8, valor=10000)
        self.fechar(self.empresa, d3, [(self.ana, "ausente")])
        # Interesse sem confirmação também aparece.
        d4 = self.diaria(self.outra, -1)
        self.db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'interessado',?,?)",
            (d4, self.ana["id"], dom.fmt_dt(self.agora),
             dom.fmt_dt(self.agora)))
        hist = dom.historico_freelancer(self.db, self.ana["id"],
                                        momento=self.agora)
        t = hist["totais"]
        self.assertEqual(t["presencas"], 2)
        self.assertEqual(t["faltas"], 1)
        self.assertEqual(t["recebido_centavos"], 20000)
        self.assertEqual(t["a_receber_centavos"], 15000)
        self.assertEqual(t["comparecimento_pct"], 67)
        empresas = {i["empresa_nome"] for i in hist["itens"]}
        self.assertEqual(empresas, {"Bar do Zé", "Buffet Sabor"})
        pendente = [i for i in hist["itens"]
                    if i["presenca_status"] == "presente"
                    and not i["pago_em"]][0]
        self.assertEqual(pendente["pagamento"]["estado"], "a_receber")


class TestIsolamento(Base):
    def test_empresa_so_ve_no_contexto_dela(self):
        d1 = self.diaria(self.empresa, 1, valor=15000)
        self.fechar(self.empresa, d1, [(self.ana, "presente")])
        d2 = self.diaria(self.outra, 2, valor=20000)
        self.fechar(self.outra, d2, [(self.ana, "presente")], pago=True)
        ficha = dom.historico_freelancer_na_empresa(
            self.db, self.empresa["id"], self.ana["id"],
            momento=self.agora)
        self.assertEqual(ficha["totais"]["diarias"], 1)
        self.assertEqual(ficha["totais"]["pago_centavos"], 0)
        self.assertEqual(ficha["totais"]["a_pagar_centavos"], 15000)
        self.assertTrue(all(i["empresa_id"] == self.empresa["id"]
                            for i in ficha["itens"]))
        # Bruno nunca trabalhou aqui: para a empresa, não existe.
        with self.assertRaises(dom.Erro):
            dom.historico_freelancer_na_empresa(
                self.db, self.empresa["id"], self.bruno["id"],
                momento=self.agora)

    def test_admin_consulta_qualquer_usuario(self):
        d1 = self.diaria(self.empresa, 1)
        self.fechar(self.empresa, d1, [(self.ana, "presente")])
        da_empresa = dom.historico_admin_usuario(self.db,
                                                 self.empresa["id"])
        self.assertEqual(da_empresa["usuario"]["tipo"], "empresa")
        self.assertEqual(da_empresa["historico"]["totais"]["presencas"], 1)
        da_ana = dom.historico_admin_usuario(self.db, self.ana["id"])
        self.assertEqual(da_ana["historico"]["totais"]["presencas"], 1)
        with self.assertRaises(dom.Erro):
            dom.historico_admin_usuario(self.db, 999999)


class TestFluxoHTTP(Base):
    def setUp(self):
        super().setUp()
        d1 = self.diaria(self.empresa, 1, valor=15000, prazo=7)
        self.fechar(self.empresa, d1, [(self.ana, "presente"),
                                       (self.bruno, "ausente")])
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
            "POST", "/login",
            {"telefone": telefone, "senha": "senha123"})
        self.assertIn(status, (200, 302, 303))
        return cookie

    def test_telas_de_historico(self):
        cookie = self.login("31999990001")  # empresa
        status, html, cookie = self.req("GET", "/empresa/historico",
                                        cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Ana Silva", html)
        self.assertIn("Bruno Costa", html)
        self.assertIn("Histórico da empresa", html)
        status, html, cookie = self.req(
            "GET", f"/empresa/historico/freelancer/{self.ana['id']}",
            cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("histórico só nas suas diárias", html)
        cookie = self.login("31999990002")  # Ana
        status, html, cookie = self.req("GET", "/historico", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Meu histórico", html)
        self.assertIn("Bar do Zé", html)
        # Freelancer não entra no histórico da empresa.
        status, _, _ = self.req("GET", "/empresa/historico", cookie=cookie)
        self.assertIn(status, (302, 303, 403))


if __name__ == "__main__":
    unittest.main()
