"""Isenção da taxa por empresa (admin geral, 2026-12-22).

Empresa isenta: confirmação trabalhada entra a R$ 0 como "isento",
sem consumir a cota de teste, fatura R$ 0 sem Pix, nunca pausa por
fatura vencida. Retirar a isenção vale só para itens novos. Nada em
página pública/de vendas — só admin e o extrato da própria empresa.
"""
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
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"
os.environ.pop("MERCADO_PAGO_ACCESS_TOKEN", None)

from layonwork import cobranca  # noqa: E402
from layonwork import domain as dom  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App, criar_handler  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780", "28625587887", "01234567890"]


class Cenario:
    def __init__(self, cota=10):
        self.db = LocalDB(":memory:")
        inicializar(self.db)
        cobranca.salvar_configuracao(self.db, True, 1000, 3,
                                     cota_gratuita=cota)
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Buffet Isento", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.outra = dom.cadastrar(
            self.db, "empresa", "Buffet Comum", "31999990002", CPFS[1],
            "Contagem", "senha123", 1)
        self.freelancers = [
            dom.cadastrar(self.db, "freelancer", f"Free {i}",
                          f"3199999001{i}", CPFS[i + 2], "Contagem",
                          "senha123", 1,
                          chave_pix="free.teste@exemplo.com",
                          chave_pix_tipo="email", declaracao_pix=1)
            for i in range(4)]

    def diaria_fechada(self, empresa, marcacoes, dias_atras=0):
        inicio = self.agora - timedelta(days=dias_atras, hours=2)
        _, did = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (empresa["id"], "Garçom", "Garçom",
             inicio.strftime("%Y-%m-%d"), dom.fmt_dt(inicio),
             dom.fmt_dt(inicio + timedelta(hours=8)), 15000,
             len(marcacoes), "Contagem", "", "",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), "ativa",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=2))))
        momento = inicio + timedelta(hours=3)
        for freelancer, status in marcacoes:
            self.db.execute(
                "INSERT INTO interesses (diaria_id, freelancer_id, status, "
                "criado_em, atualizado_em) VALUES (?,?,'confirmado',?,?)",
                (did, freelancer["id"], dom.fmt_dt(self.agora),
                 dom.fmt_dt(self.agora)))
            dom.marcar_presenca(self.db, empresa["id"], did,
                                freelancer["id"], status, momento=momento)
        dom.fechar_lista_presenca(self.db, empresa["id"], did,
                                  momento=momento)
        cobranca.sincronizar_diaria(self.db, did)
        return did

    def faturas(self, empresa):
        return cobranca.faturas_da_empresa(self.db, empresa["id"])


class TestIsencao(unittest.TestCase):
    def test_item_isento_zero_sem_consumir_cota(self):
        c = Cenario(cota=10)
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)
        f = c.freelancers
        c.diaria_fechada(c.empresa, [(f[0], "presente"),
                                     (f[1], "presente"),
                                     (f[2], "ausente")])
        fatura = c.faturas(c.empresa)[0]
        self.assertEqual(fatura["total_centavos"], 0)
        self.assertEqual(fatura["qtd_itens"], 2)
        self.assertEqual(fatura["qtd_isentas"], 2)
        self.assertEqual(fatura["qtd_cobradas"], 0)
        self.assertEqual(fatura["qtd_gratuitas"], 0)
        detalhe = cobranca.detalhe_fatura(c.db, c.empresa["id"],
                                          fatura["id"])
        self.assertTrue(all(i["isento"] == 1 and i["gratuito"] == 0
                            and i["valor_centavos"] == 0
                            and "isento" in i["descricao"]
                            for i in detalhe["itens"]))
        saldo = cobranca.saldo_cota(c.db, c.empresa["id"])
        self.assertTrue(saldo["isenta"])
        self.assertEqual(saldo["usadas"], 0)      # cota intacta
        self.assertEqual(saldo["restantes"], 10)
        # Fatura zero: Pix e baixa manual bloqueados, sem saldo.
        with self.assertRaises(dom.Erro):
            cobranca.gerar_pix_fatura(c.db, c.empresa["id"], fatura["id"],
                                      email="a@b.com")
        with self.assertRaises(dom.Erro):
            cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])

    def test_retirada_nao_retroage_e_cota_volta_a_valer(self):
        c = Cenario(cota=1)
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)
        f = c.freelancers
        c.diaria_fechada(c.empresa, [(f[0], "presente")])
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], False)
        # Item novo: usa a cota (1) — a isenção não a consumiu.
        c.diaria_fechada(c.empresa, [(f[1], "presente")])
        # Próximo: cota esgotada, cobra R$ 10.
        c.diaria_fechada(c.empresa, [(f[2], "presente")])
        fatura = c.faturas(c.empresa)[0]
        detalhe = cobranca.detalhe_fatura(c.db, c.empresa["id"],
                                          fatura["id"])
        valores = sorted(i["valor_centavos"] for i in detalhe["itens"])
        self.assertEqual(valores, [0, 0, 1000])
        self.assertEqual(fatura["qtd_isentas"], 1)   # isento ficou R$ 0
        self.assertEqual(fatura["qtd_gratuitas"], 1)
        self.assertEqual(fatura["qtd_cobradas"], 1)
        self.assertEqual(fatura["total_centavos"], 1000)
        self.assertFalse(cobranca.saldo_cota(c.db, c.empresa["id"])["isenta"])

    def test_empresa_comum_segue_cobrando(self):
        c = Cenario(cota=0)
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)
        f = c.freelancers
        c.diaria_fechada(c.outra, [(f[0], "presente"), (f[1], "presente")])
        fatura = c.faturas(c.outra)[0]
        self.assertEqual(fatura["total_centavos"], 2000)
        self.assertEqual(fatura["qtd_cobradas"], 2)
        self.assertEqual(fatura["qtd_isentas"], 0)

    def test_isenta_nao_pausa_por_fatura_vencida(self):
        c = Cenario(cota=0)
        f = c.freelancers
        # Fatura antiga vencida (antes da isenção): pausa a empresa.
        c.diaria_fechada(c.empresa, [(f[0], "presente")], dias_atras=20)
        self.assertTrue(cobranca.empresa_pausada(c.db, c.empresa["id"]))
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)
        self.assertEqual(cobranca.empresa_pausada(c.db, c.empresa["id"]), [])
        self.assertTrue(cobranca.garantir_empresa_pode_publicar(
            c.db, c.empresa["id"]))
        # Retirou a isenção: a fatura vencida volta a pausar.
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], False)
        self.assertTrue(cobranca.empresa_pausada(c.db, c.empresa["id"]))

    def test_auditoria_e_validacao(self):
        c = Cenario()
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], True)  # idempotente
        cobranca.definir_isencao_admin(c.db, c.empresa["id"], False)
        acoes = [l["acao"] for l in c.db.query(
            "SELECT acao FROM auditoria WHERE acao LIKE 'cobranca_isencao%' "
            "ORDER BY id")]
        self.assertEqual(acoes, ["cobranca_isencao_definida",
                                 "cobranca_isencao_removida"])
        # Freelancer / inexistente não é isentável.
        with self.assertRaises(dom.Erro):
            cobranca.definir_isencao_admin(
                c.db, c.freelancers[0]["id"], True)
        with self.assertRaises(dom.Erro):
            cobranca.definir_isencao_admin(c.db, 999999, True)
        cotas = {x["empresa_id"]: x for x in cobranca.cotas_admin(c.db)}
        self.assertEqual(cotas[c.empresa["id"]]["isenta_cobranca"], 0)


class TestIsencaoHttp(unittest.TestCase):
    """Só admin geral marca isenção; empresa vê no extrato."""

    def setUp(self):
        self.c = Cenario(cota=0)
        self.app = App(self.c.db)
        self.servidor = ThreadingHTTPServer(
            ("127.0.0.1", 0), criar_handler(self.app))
        self.porta = self.servidor.server_address[1]
        threading.Thread(target=self.servidor.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.servidor.shutdown()

    def pedir(self, metodo, caminho, dados=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta,
                                          timeout=10)
        corpo = urlencode(dados) if dados else None
        cab = {"Content-Type": "application/x-www-form-urlencoded"}
        if cookie:
            cab["Cookie"] = cookie
        conn.request(metodo, caminho, corpo, cab)
        resp = conn.getresponse()
        texto = resp.read().decode()
        cookie_novo = resp.getheader("Set-Cookie") or ""
        conn.close()
        return resp.status, texto, cookie_novo.split(";")[0]

    def login_empresa(self):
        status, _, cookie = self.pedir(
            "POST", "/login",
            {"telefone": "31999990001", "senha": "senha123"})
        self.assertIn(status, (302, 303))
        return cookie

    def csrf_de(self, caminho, cookie):
        status, texto, _ = self.pedir("GET", caminho, cookie=cookie)
        self.assertEqual(status, 200)
        m = re.search(r'name="csrf" value="([^"]+)"', texto)
        return m.group(1) if m else "", texto

    def test_so_admin_isenta_e_empresa_ve_no_extrato(self):
        empresa_id = self.c.empresa["id"]
        caminho = f"/admin/cobranca/empresas/{empresa_id}/isencao"
        # Empresa logada tentando se isentar: barrada, nada muda.
        cookie_emp = self.login_empresa()
        csrf, _ = self.csrf_de("/empresa/faturas", cookie_emp)
        status, _, _ = self.pedir("POST", caminho,
                                  {"csrf": csrf, "isenta": "1"},
                                  cookie_emp)
        self.assertIn(status, (302, 303))
        self.assertFalse(cobranca.empresa_isenta(self.c.db, empresa_id))
        # Sem login: idem.
        status, _, _ = self.pedir("POST", caminho, {"isenta": "1"})
        self.assertIn(status, (302, 303))
        self.assertFalse(cobranca.empresa_isenta(self.c.db, empresa_id))
        # Admin geral: isenta.
        status, _, cookie_admin = self.pedir(
            "POST", "/admin/login",
            {"usuario": "admin-teste", "senha": "senha-teste-admin"})
        self.assertIn(status, (302, 303))
        csrf, pagina = self.csrf_de("/admin/cobranca", cookie_admin)
        self.assertIn("Isentar empresa", pagina)
        status, _, _ = self.pedir("POST", caminho,
                                  {"csrf": csrf, "isenta": "1"},
                                  cookie_admin)
        self.assertIn(status, (302, 303))
        self.assertTrue(cobranca.empresa_isenta(self.c.db, empresa_id))
        _, pagina = self.csrf_de("/admin/cobranca", cookie_admin)
        self.assertIn("ISENTA", pagina)
        self.assertIn("Retirar isenção", pagina)
        # Empresa vê a isenção no próprio extrato.
        _, extrato = self.csrf_de("/empresa/faturas", cookie_emp)
        self.assertIn("isenta da taxa", extrato)


if __name__ == "__main__":
    unittest.main()
