"""Prazo de pagamento (pedido de João): empresa especifica ao publicar,
freelancer vê no card e acompanha a contagem até receber; empresa enxerga
vencendo/atrasado; dashboard conta atrasados e prazo médio."""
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
from layonwork import templates as tpl  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App, criar_handler  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735"]


def banco():
    db = LocalDB(tempfile.mktemp(suffix=".db"))
    inicializar(db)
    return db


class Base(unittest.TestCase):
    def setUp(self):
        self.db = banco()
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Bar do Zé", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.free = dom.cadastrar(
            self.db, "freelancer", "Ana Silva", "31999990002", CPFS[1],
            "Contagem", "senha123", 1)

    def dados(self, prazo=7, inicio_h=8, **kw):
        inicio = self.agora + timedelta(hours=inicio_h)
        d = {"funcao": "Garçom", "categoria": "Garçom",
             "data": inicio.strftime("%Y-%m-%d"),
             "inicio": inicio.strftime("%H:%M"),
             "termino": (inicio + timedelta(hours=6)).strftime("%H:%M"),
             "valor": "150,00", "prazo_pagamento_dias": prazo,
             "vagas": 2, "cidade": "Contagem",
             "libera_prioritarios_em":
                 dom.fmt_dt(self.agora - timedelta(hours=2))[:16],
             "libera_geral_em":
                 dom.fmt_dt(self.agora - timedelta(hours=1))[:16]}
        d.update(kw)
        return d

    def diaria_fechada(self, dias_atras, prazo, pago=False):
        """Diária passada, presente, lista fechada (pagamento pendente)."""
        inicio = self.agora - timedelta(days=dias_atras, hours=2)
        _, did = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, prazo_pagamento_dias, vagas, "
            "cidade, local, descricao, libera_prioritarios_em, "
            "libera_geral_em, status, criado_em, atualizado_em) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.empresa["id"], "Garçom", "Garçom",
             inicio.strftime("%Y-%m-%d"), dom.fmt_dt(inicio),
             dom.fmt_dt(inicio + timedelta(hours=8)), 15000, prazo, 1,
             "Contagem", "", "",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), "ativa",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=2))))
        self.db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'confirmado',?,?)",
            (did, self.free["id"], dom.fmt_dt(self.agora),
             dom.fmt_dt(self.agora)))
        dom.marcar_presenca(self.db, self.empresa["id"], did,
                            self.free["id"], "presente", momento=self.agora)
        dom.fechar_lista_presenca(self.db, self.empresa["id"], did,
                                  momento=self.agora)
        if pago:
            dom.marcar_pago(self.db, self.empresa["id"], did,
                            momento=self.agora)
        return dom.buscar_diaria(self.db, did)


class TestPublicarComPrazo(Base):
    def test_prazo_obrigatorio_e_valido(self):
        for ruim in (None, "", "abc", -1, 91):
            dados = self.dados()
            if ruim is None:
                del dados["prazo_pagamento_dias"]
            else:
                dados["prazo_pagamento_dias"] = ruim
            with self.assertRaises(dom.Erro):
                dom.publicar_diaria(self.db, self.empresa["id"], dados)
        for bom, esperado in ((0, 0), ("1", 1), (3, 3), (7, 7),
                              (15, 15), (30, 30)):
            d = dom.publicar_diaria(self.db, self.empresa["id"],
                                    self.dados(prazo=bom))
            self.assertEqual(d["prazo_pagamento_dias"], esperado)

    def test_prazo_personalizado(self):
        d = dom.publicar_diaria(
            self.db, self.empresa["id"],
            self.dados(prazo=7, prazo_pagamento_personalizado="5"))
        self.assertEqual(d["prazo_pagamento_dias"], 5)
        self.assertEqual(dom.rotulo_prazo_pagamento(5), "em até 5 dias")
        self.assertEqual(dom.rotulo_prazo_pagamento(0), "no mesmo dia")

    def test_card_e_filtro_por_prazo(self):
        dom.publicar_diaria(self.db, self.empresa["id"],
                            self.dados(prazo=0))
        dom.publicar_diaria(self.db, self.empresa["id"],
                            self.dados(prazo=30))
        todas = dom.diarias_disponiveis(self.db, self.free["id"])
        self.assertEqual(len(todas), 2)
        html = "".join(tpl.card_diaria_freelancer(d, "csrf") for d in todas)
        self.assertIn("Pagamento:", html)
        self.assertIn("no mesmo dia", html)
        self.assertIn("em até 30 dias", html)
        rapidas = dom.diarias_disponiveis(
            self.db, self.free["id"], {"prazo_max": 7})
        self.assertEqual([d["prazo_pagamento_dias"] for d in rapidas], [0])

    def test_editar_prazo_com_confirmado_nao_aumenta(self):
        diaria = dom.publicar_diaria(self.db, self.empresa["id"],
                                     self.dados(prazo=7))
        dom.eu_vou(self.db, self.free["id"], diaria["id"])
        interesse = self.db.query(
            "SELECT id FROM interesses WHERE diaria_id = ?",
            (diaria["id"],))[0]
        dom.confirmar(self.db, self.empresa["id"], diaria["id"],
                      interesse["id"])
        with self.assertRaises(dom.Erro):
            dom.editar_diaria(self.db, self.empresa["id"], diaria["id"],
                              self.dados(prazo=15))
        # Diminuir pode — e avisa o confirmado.
        editada = dom.editar_diaria(self.db, self.empresa["id"],
                                    diaria["id"], self.dados(prazo=1))
        self.assertEqual(editada["prazo_pagamento_dias"], 1)
        tipos = {n["tipo"] for n in dom.notificacoes_do_usuario(
            self.db, self.free["id"])}
        self.assertIn("prazo_pagamento_alterado", tipos)


class TestStatusPagamento(Base):
    def test_contagem_ate_receber(self):
        # Diária de 2 dias atrás, prazo 7 → a receber em 5 dias.
        d = self.diaria_fechada(dias_atras=2, prazo=7)
        minhas = dom.minhas_diarias(self.db, self.free["id"],
                                    momento=self.agora)
        pag = minhas["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "a_receber")
        self.assertEqual(pag["dias_restantes"], 5)
        self.assertIn("a receber em 5 dia(s)", pag["texto"])
        fin = dom.financeiro_freelancer(self.db, self.free["id"],
                                        momento=self.agora)
        self.assertEqual(fin["a_receber_centavos"], 15000)
        self.assertEqual(fin["atrasados_qtd"], 0)

    def test_vence_hoje_e_atrasado(self):
        hoje = self.diaria_fechada(dias_atras=7, prazo=7)   # vence hoje
        velha = self.diaria_fechada(dias_atras=10, prazo=7)  # 3 dias atrás
        fin = dom.financeiro_freelancer(self.db, self.free["id"],
                                        momento=self.agora)
        self.assertEqual(fin["vencendo_hoje_qtd"], 1)
        self.assertEqual(fin["vencendo_hoje_centavos"], 15000)
        self.assertEqual(fin["atrasados_qtd"], 1)
        self.assertEqual(fin["atrasados_centavos"], 15000)
        minhas = dom.minhas_diarias(self.db, self.free["id"],
                                    momento=self.agora)
        por_id = {d["id"]: d["pagamento"] for d in minhas["confirmadas"]}
        self.assertEqual(por_id[hoje["id"]]["estado"], "vence_hoje")
        self.assertEqual(por_id[velha["id"]]["estado"], "atrasado")
        self.assertEqual(por_id[velha["id"]]["dias_atraso"], 3)
        # Empresa enxerga os mesmos destaques + pendente por freelancer.
        fin_emp = dom.financeiro_empresa(self.db, self.empresa["id"],
                                         momento=self.agora)
        self.assertEqual(fin_emp["totais"]["atrasados_qtd"], 1)
        self.assertEqual(fin_emp["totais"]["vencendo_hoje_qtd"], 1)
        estados = {p["diaria_id"]: p["pagamento"]["estado"]
                   for p in fin_emp["pendentes"]}
        self.assertEqual(estados[velha["id"]], "atrasado")
        html = tpl.pagina_financeiro_empresa(fin_emp)
        self.assertIn("atrasado", html)
        self.assertIn("Ana Silva", html)

    def test_mesmo_dia_e_marcar_pago_muda_status(self):
        d = self.diaria_fechada(dias_atras=0, prazo=0)
        pag = dom.minhas_diarias(self.db, self.free["id"],
                                 momento=self.agora
                                 )["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "vence_hoje")
        dom.marcar_pago(self.db, self.empresa["id"], d["id"],
                        momento=self.agora)
        pag = dom.minhas_diarias(self.db, self.free["id"],
                                 momento=self.agora
                                 )["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "pago")
        dom.confirmar_recebimento(self.db, self.free["id"], d["id"],
                                  momento=self.agora)
        pag = dom.minhas_diarias(self.db, self.free["id"],
                                 momento=self.agora
                                 )["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "recebido")

    def test_aguardando_diaria_e_presenca(self):
        diaria = dom.publicar_diaria(self.db, self.empresa["id"],
                                     self.dados(prazo=3, inicio_h=8))
        dom.eu_vou(self.db, self.free["id"], diaria["id"])
        interesse = self.db.query(
            "SELECT id FROM interesses WHERE diaria_id = ?",
            (diaria["id"],))[0]
        dom.confirmar(self.db, self.empresa["id"], diaria["id"],
                      interesse["id"])
        pag = dom.minhas_diarias(self.db, self.free["id"],
                                 momento=self.agora
                                 )["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "aguardando_diaria")
        depois = self.agora + timedelta(hours=9)
        pag = dom.minhas_diarias(self.db, self.free["id"],
                                 momento=depois
                                 )["confirmadas"][0]["pagamento"]
        self.assertEqual(pag["estado"], "aguardando_presenca")

    def test_avisos_vencimento_sem_repetir_no_dia(self):
        self.diaria_fechada(dias_atras=10, prazo=7)
        r1 = dom.avisos_pagamento_freelancer(
            self.db, self.free["id"], momento=self.agora)
        self.assertTrue(r1["criou_aviso"])
        r2 = dom.avisos_pagamento_freelancer(
            self.db, self.free["id"], momento=self.agora)
        self.assertFalse(r2["criou_aviso"])
        tipos = [n["tipo"] for n in dom.notificacoes_do_usuario(
            self.db, self.free["id"])]
        self.assertEqual(tipos.count("pagamento_atrasado"), 1)
        # HEAD (gerar_aviso=False) não grava nada.
        r3 = dom.avisos_pagamento_empresa(
            self.db, self.empresa["id"], momento=self.agora,
            gerar_aviso=False)
        self.assertFalse(r3["criou_aviso"])
        r4 = dom.avisos_pagamento_empresa(
            self.db, self.empresa["id"], momento=self.agora)
        self.assertTrue(r4["criou_aviso"])


class TestDashboardEMigracao(Base):
    def test_dashboard_atrasados_e_prazo_medio(self):
        self.diaria_fechada(dias_atras=10, prazo=7)   # atrasado
        self.diaria_fechada(dias_atras=1, prazo=15)   # em dia
        dom.publicar_diaria(self.db, self.empresa["id"], self.dados(prazo=0))
        dash = dom.dashboard_admin(self.db, 30, momento=self.agora)
        k = dash["kpis"]
        self.assertEqual(k["pagamentos_atrasados_qtd"], 1)
        self.assertEqual(k["pagamentos_atrasados_centavos"], 15000)
        self.assertAlmostEqual(k["prazo_medio_dias"], (7 + 15 + 0) / 3,
                               places=1)

    def test_diaria_antiga_migra_para_mesmo_dia(self):
        db = LocalDB(tempfile.mktemp(suffix=".db"))
        # Schema antigo: diarias sem a coluna de prazo.
        db.execute(
            "CREATE TABLE diarias (id INTEGER PRIMARY KEY, "
            "empresa_id INTEGER, funcao TEXT, categoria TEXT, data TEXT, "
            "inicio TEXT, termino TEXT, valor_centavos INTEGER, "
            "vagas INTEGER, cidade TEXT, local TEXT, descricao TEXT, "
            "libera_prioritarios_em TEXT, libera_geral_em TEXT, "
            "status TEXT, criado_em TEXT, atualizado_em TEXT)")
        db.execute(
            "INSERT INTO diarias VALUES (1, 1, 'Garçom', 'Garçom', "
            "'2026-12-20', '2026-12-20T14:00:00', '2026-12-20T22:00:00', "
            "15000, 1, 'Contagem', '', '', '2026-12-19T08:00:00', NULL, "
            "'ativa', '2026-12-19T08:00:00', '2026-12-19T08:00:00')")
        inicializar(db)
        inicializar(db)  # idempotente: rodar de novo não quebra
        linha = db.query("SELECT prazo_pagamento_dias FROM diarias "
                         "WHERE id = 1")[0]
        self.assertEqual(linha["prazo_pagamento_dias"], 0)


class Cliente:
    def __init__(self, porta):
        self.porta = porta
        self.cookie = ""

    def pedir(self, metodo, caminho, dados=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta,
                                          timeout=10)
        corpo = urlencode(dados) if dados is not None else None
        headers = {"Cookie": self.cookie}
        if corpo is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(metodo, caminho, corpo, headers)
        resp = conn.getresponse()
        texto = resp.read().decode()
        for nome, valor in resp.getheaders():
            if nome.lower() == "set-cookie" and valor.startswith("sessao="):
                self.cookie = valor.split(";")[0]
        conn.close()
        return resp.status, resp.getheader("Location") or "", texto

    def csrf(self, caminho):
        _, _, html = self.pedir("GET", caminho)
        m = re.search(r'name="csrf" value="([^"]+)"', html)
        assert m, f"csrf não encontrado em {caminho}"
        return m.group(1)


class TestFluxoHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App(db=LocalDB(":memory:"), configurado=False)
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0),
                                           criar_handler(cls.app))
        cls.porta = cls.servidor.server_address[1]
        cls.thread = threading.Thread(target=cls.servidor.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def test_publicar_ver_card_e_status(self):
        empresa = Cliente(self.porta)
        empresa.pedir("POST", "/cadastro", {
            "tipo": "empresa", "nome": "Buffet Sabor",
            "telefone": "31999990001", "cpf": CPFS[0],
            "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1"})
        agora = dom.agora()
        inicio = agora + timedelta(hours=8)
        base = {"funcao": "Garçom", "categoria": "Garçom",
                "data": inicio.strftime("%Y-%m-%d"),
                "inicio": inicio.strftime("%H:%M"),
                "termino": (inicio + timedelta(hours=6)).strftime("%H:%M"),
                "valor": "150,00", "vagas": "1", "cidade": "Contagem",
                "libera_prioritarios_em":
                    dom.fmt_dt(agora - timedelta(hours=2))[:16],
                "libera_geral_em":
                    dom.fmt_dt(agora - timedelta(hours=1))[:16]}
        # Sem prazo: formulário volta com erro, nada é publicado.
        csrf = empresa.csrf("/empresa/diarias/nova")
        _, _, html = empresa.pedir("POST", "/empresa/diarias/nova",
                                   {**base, "csrf": csrf,
                                    "prazo_pagamento_dias": ""})
        self.assertIn("pagamento é efetuado", html)
        # Com prazo de 3 dias: publica.
        csrf = empresa.csrf("/empresa/diarias/nova")
        status, destino, _ = empresa.pedir(
            "POST", "/empresa/diarias/nova",
            {**base, "csrf": csrf, "prazo_pagamento_dias": "3"})
        self.assertEqual(status, 303)
        diaria_id = int(re.search(r"/empresa/diarias/(\d+)", destino).group(1))

        ana = Cliente(self.porta)
        ana.pedir("POST", "/cadastro", {
            "tipo": "freelancer", "nome": "Ana Silva",
            "telefone": "31999990002", "cpf": CPFS[1],
            "cidade": "Contagem", "senha": "senha123",
            "consentimento": "1"})
        _, _, html = ana.pedir("GET", "/diarias")
        self.assertIn("Pagamento:", html)
        self.assertIn("em até 3 dias", html)
        # Filtro por prazo máximo esconde a vaga de 3 dias em "mesmo dia".
        _, _, html = ana.pedir("GET", "/diarias?prazo_max=0")
        self.assertIn("Nenhuma diária aberta", html)
        # EU VOU + confirmação → Minhas diárias mostra a previsão.
        csrf_ana = ana.csrf("/diarias")
        ana.pedir("POST", f"/diarias/{diaria_id}/eu-vou",
                  {"csrf": csrf_ana})
        interesse = self.app.db.query(
            "SELECT id FROM interesses WHERE diaria_id = ?",
            (diaria_id,))[0]
        csrf_emp = empresa.csrf(f"/empresa/diarias/{diaria_id}")
        empresa.pedir("POST", f"/empresa/diarias/{diaria_id}/confirmar",
                      {"csrf": csrf_emp, "interesse_id": interesse["id"]})
        _, _, html = ana.pedir("GET", "/minhas-diarias")
        self.assertIn("aguardando a diária", html)
        self.assertIn("em até 3 dias", html)
        self.assertIn("vencendo hoje", html)
        self.assertIn("atrasado", html)


if __name__ == "__main__":
    unittest.main()
