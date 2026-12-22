"""Checkout Mercado Pago (versão com cobrança): 10 confirmações de
teste gratuitas por empresa e, da 11ª em diante, fatura semanal de
R$ 10 por confirmação trabalhada, Pix dentro do sistema, webhook com
conferência na API, pausa por atraso e ajustes de correção.

A API do Mercado Pago é SEMPRE mockada aqui: nenhuma chamada real,
nenhum token real.
"""
import http.client
import json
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
        "93541134780", "28625587887"]


class TransporteMock:
    """Mercado Pago de mentira: registra chamadas, status controlável."""

    def __init__(self):
        self.chamadas = []
        self.pagamentos = {}
        self._seq = 1000

    def __call__(self, metodo, url, cabecalhos, corpo):
        self.chamadas.append((metodo, url, cabecalhos, corpo))
        if metodo == "POST" and url.endswith("/v1/orders"):
            self._seq += 1
            oid = f"ORD{self._seq:020d}"
            pagamento = corpo["transactions"]["payments"][0]
            self.pagamentos[oid] = {
                "id": oid, "type": "online",
                "processing_mode": "automatic",
                "status": "action_required",
                "status_detail": "waiting_transfer",
                "total_amount": corpo["total_amount"],
                "external_reference": corpo["external_reference"],
                "transactions": {"payments": [{
                    "id": f"PAY{self._seq:020d}",
                    "amount": pagamento["amount"],
                    "status": "action_required",
                    "status_detail": "waiting_transfer",
                    "payment_method": {
                        "id": "pix", "type": "bank_transfer",
                        "qr_code": f"000201pix-copia-e-cola-{oid}",
                        "qr_code_base64": "iVBORw0KGgo=",
                    }}]},
            }
            return 201, self.pagamentos[oid]
        if metodo == "GET" and "/v1/orders/" in url:
            oid = url.rsplit("/", 1)[-1]
            if oid in self.pagamentos:
                return 200, self.pagamentos[oid]
            return 404, {"message": "not found"}
        return 400, {}

    def aprovar(self, oid):
        order = self.pagamentos[str(oid)]
        order["status"] = "processed"
        order["status_detail"] = "accredited"
        order["total_paid_amount"] = order["total_amount"]
        pagamento = order["transactions"]["payments"][0]
        pagamento["status"] = "processed"
        pagamento["status_detail"] = "accredited"
        pagamento["paid_amount"] = pagamento["amount"]


def cliente_mock():
    transporte = TransporteMock()
    return cobranca.MercadoPago(token="token-de-teste",
                                transporte=transporte), transporte


class Cenario:
    def __init__(self):
        self.db = LocalDB(":memory:")
        inicializar(self.db)
        # A cobrança nasce desligada; o cenário liga como o admin faria.
        cobranca.salvar_configuracao(self.db, True, 1000, 3,
                                     cota_gratuita=0)
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Buffet Sabor", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.freelancers = [
            dom.cadastrar(self.db, "freelancer", f"Free {i}",
                          f"3199999001{i}", CPFS[i + 1], "Contagem",
                          "senha123", 1, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
            for i in range(3)]

    def diaria_fechada(self, marcacoes, dias_atras=0):
        """Diária passada, confirmados marcados e lista fechada."""
        inicio = self.agora - timedelta(days=dias_atras, hours=2)
        _, did = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.empresa["id"], "Garçom", "Garçom",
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
            dom.marcar_presenca(self.db, self.empresa["id"], did,
                                freelancer["id"], status, momento=momento)
        dom.fechar_lista_presenca(self.db, self.empresa["id"], did,
                                  momento=momento)
        return did

    def fatura_unica(self):
        faturas = cobranca.faturas_da_empresa(self.db, self.empresa["id"])
        self.assert_len = len(faturas)
        return faturas[0] if faturas else None


class TestFaturaSemanal(unittest.TestCase):
    def test_dez_reais_por_quem_trabalhou_falta_nao_cobra(self):
        c = Cenario()
        f = c.freelancers
        c.diaria_fechada([(f[0], "presente"), (f[1], "presente"),
                          (f[2], "ausente")])
        fatura = c.fatura_unica()
        self.assertEqual(fatura["total_centavos"], 2000)   # 2 × R$ 10
        self.assertEqual(fatura["qtd_itens"], 2)
        self.assertEqual(fatura["saldo_centavos"], 2000)
        detalhe = cobranca.detalhe_fatura(c.db, c.empresa["id"],
                                          fatura["id"])
        self.assertEqual(len(detalhe["itens"]), 2)
        self.assertTrue(all(i["valor_centavos"] == 1000
                            for i in detalhe["itens"]))
        # Semana seg–dom e vencimento = domingo + 3 dias de carência.
        segunda, domingo = cobranca.semana_de(
            c.agora.date().isoformat())
        self.assertEqual(fatura["semana_inicio"], segunda.isoformat())
        self.assertEqual(fatura["semana_fim"], domingo.isoformat())
        self.assertEqual(fatura["vencimento"],
                         (domingo + timedelta(days=3)).isoformat())
        # Idempotência: sincronizar de novo não duplica item.
        cobranca.sincronizar_empresa(c.db, c.empresa["id"])
        fatura2 = c.fatura_unica()
        self.assertEqual(fatura2["total_centavos"], 2000)

    def test_desligada_nao_gera_e_religar_nao_e_retroativo(self):
        c = Cenario()
        cobranca.salvar_configuracao(c.db, False, 1000, 3,
                                     cota_gratuita=0)
        c.diaria_fechada([(c.freelancers[0], "presente")], dias_atras=1)
        self.assertEqual(
            cobranca.faturas_da_empresa(c.db, c.empresa["id"]), [])
        cobranca.salvar_configuracao(c.db, True, 1000, 3,
                                     cota_gratuita=0)
        # Presença do período desligado não entra (sem retroativo).
        self.assertEqual(
            cobranca.faturas_da_empresa(c.db, c.empresa["id"]), [])
        c.diaria_fechada([(c.freelancers[1], "presente")])
        self.assertEqual(c.fatura_unica()["total_centavos"], 1000)

    def test_preco_novo_vale_so_para_item_novo(self):
        c = Cenario()
        c.diaria_fechada([(c.freelancers[0], "presente")])
        cobranca.salvar_configuracao(c.db, True, 1500, 3,
                                     cota_gratuita=0)
        c.diaria_fechada([(c.freelancers[1], "presente")])
        fatura = c.fatura_unica()
        self.assertEqual(fatura["total_centavos"], 1000 + 1500)


class TestPixMercadoPago(unittest.TestCase):
    def _cenario_com_fatura(self):
        c = Cenario()
        c.diaria_fechada([(c.freelancers[0], "presente"),
                          (c.freelancers[1], "presente")])
        return c, c.fatura_unica()

    def test_pix_no_valor_exato_com_descricao_personalizada(self):
        c, fatura = self._cenario_com_fatura()
        cliente, transporte = cliente_mock()
        pix = cobranca.gerar_pix_fatura(
            c.db, c.empresa["id"], fatura["id"],
            email="financeiro@buffet.com.br",
            base_url="https://layon-work.onrender.com", cliente=cliente)
        self.assertEqual(pix["valor_centavos"], 2000)
        self.assertTrue(pix["qr_code"].startswith("000201pix"))
        metodo, url, cabecalhos, corpo = transporte.chamadas[-1]
        self.assertTrue(url.endswith("/v1/orders"))
        self.assertEqual(corpo["type"], "online")
        self.assertEqual(corpo["processing_mode"], "automatic")
        self.assertEqual(corpo["total_amount"], "20.00")
        pagamento = corpo["transactions"]["payments"][0]
        self.assertEqual(pagamento["amount"], "20.00")
        self.assertEqual(pagamento["payment_method"],
                         {"id": "pix", "type": "bank_transfer"})
        self.assertEqual(pagamento["expiration_time"], "PT24H")
        self.assertNotIn("notification_url", corpo)
        self.assertEqual(corpo["external_reference"],
                         f"layonwork-fatura-{fatura['id']}")
        self.assertIn("Buffet Sabor", corpo["description"])
        self.assertIn("2 confirmação", corpo["description"])
        self.assertEqual(corpo["payer"]["email"],
                         "financeiro@buffet.com.br")
        self.assertIn("X-Idempotency-Key", cabecalhos)
        # E-mail fica salvo para a próxima fatura.
        empresa = dom.buscar_usuario(c.db, c.empresa["id"])
        self.assertEqual(empresa["email_cobranca"],
                         "financeiro@buffet.com.br")
        # Pix vigente é reaproveitado, não gera outro.
        pix2 = cobranca.gerar_pix_fatura(
            c.db, c.empresa["id"], fatura["id"], cliente=cliente)
        self.assertEqual(pix2["mp_payment_id"], pix["mp_payment_id"])
        self.assertEqual(
            len([x for x in transporte.chamadas if x[0] == "POST"]), 1)

    def test_webhook_confere_na_api_e_baixa_uma_vez_so(self):
        c, fatura = self._cenario_com_fatura()
        cliente, transporte = cliente_mock()
        pix = cobranca.gerar_pix_fatura(
            c.db, c.empresa["id"], fatura["id"],
            email="financeiro@buffet.com.br", cliente=cliente)
        # Webhook antes da aprovação: não baixa.
        corpo = {"type": "order", "data": {"id": pix["mp_payment_id"]}}
        self.assertFalse(cobranca.processar_webhook(
            c.db, corpo, cliente=cliente))
        self.assertEqual(cobranca.buscar_fatura(c.db, fatura["id"])
                         ["status"], "aberta")
        transporte.aprovar(pix["mp_payment_id"])
        self.assertTrue(cobranca.processar_webhook(
            c.db, corpo, cliente=cliente))
        paga = cobranca.buscar_fatura(c.db, fatura["id"])
        self.assertEqual(paga["status"], "paga")
        self.assertEqual(paga["valor_pago_centavos"], 2000)
        self.assertEqual(paga["forma_pagamento"], "mercado_pago")
        # Repetição do webhook não baixa duas vezes.
        cobranca.processar_webhook(c.db, corpo, cliente=cliente)
        self.assertEqual(cobranca.buscar_fatura(c.db, fatura["id"])
                         ["valor_pago_centavos"], 2000)
        # Fatura paga nunca cobra de novo.
        with self.assertRaises(dom.Erro):
            cobranca.gerar_pix_fatura(c.db, c.empresa["id"], fatura["id"],
                                      cliente=cliente)

    def test_verificar_pagamento_baixa_e_pendente_avisa(self):
        c, fatura = self._cenario_com_fatura()
        cliente, transporte = cliente_mock()
        pix = cobranca.gerar_pix_fatura(
            c.db, c.empresa["id"], fatura["id"],
            email="financeiro@buffet.com.br", cliente=cliente)
        with self.assertRaises(dom.Erro) as ctx:
            cobranca.verificar_pagamento(c.db, c.empresa["id"],
                                         fatura["id"], cliente=cliente)
        self.assertIn("ainda não foi confirmado", str(ctx.exception))
        transporte.aprovar(pix["mp_payment_id"])
        paga = cobranca.verificar_pagamento(c.db, c.empresa["id"],
                                            fatura["id"], cliente=cliente)
        self.assertEqual(paga["status"], "paga")

    def test_sem_token_avisa_e_sistema_funciona(self):
        c, fatura = self._cenario_com_fatura()
        sem_token = cobranca.MercadoPago(token="")
        with self.assertRaises(dom.Erro) as ctx:
            cobranca.gerar_pix_fatura(
                c.db, c.empresa["id"], fatura["id"],
                email="financeiro@buffet.com.br", cliente=sem_token)
        self.assertIn("ainda não ativada", str(ctx.exception))
        self.assertFalse(cobranca.configuracao(c.db)
                         ["mercado_pago_configurado"])
        # Publicar diária continua funcionando sem token.
        inicio = c.agora + timedelta(days=2)
        diaria = dom.publicar_diaria(c.db, c.empresa["id"], {
            "funcao": "Garçom", "categoria": "Garçom",
            "data": inicio.strftime("%Y-%m-%d"), "inicio": "18:00",
            "termino": "23:00", "valor": "150,00", "vagas": 1,
            "cidade": "Contagem", "prazo_pagamento_dias": 0,
            "libera_prioritarios_em": dom.fmt_dt(
                c.agora + timedelta(hours=1))[:16],
            "libera_geral_em": ""})
        self.assertEqual(diaria["status"], "ativa")


class TestPausaEAjustes(unittest.TestCase):
    def test_vencida_pausa_publicacao_admin_libera_e_baixa_manual(self):
        c = Cenario()
        # Semana passada, vencimento já passou (domingo + 3).
        c.diaria_fechada([(c.freelancers[0], "presente")], dias_atras=10)
        vencidas = cobranca.empresa_pausada(c.db, c.empresa["id"])
        self.assertEqual(len(vencidas), 1)
        inicio = c.agora + timedelta(days=2)
        dados = {
            "funcao": "Garçom", "categoria": "Garçom",
            "data": inicio.strftime("%Y-%m-%d"), "inicio": "18:00",
            "termino": "23:00", "valor": "150,00", "vagas": 1,
            "cidade": "Contagem", "prazo_pagamento_dias": 0,
            "libera_prioritarios_em": dom.fmt_dt(
                c.agora + timedelta(hours=1))[:16],
            "libera_geral_em": ""}
        with self.assertRaises(dom.Erro) as ctx:
            dom.publicar_diaria(c.db, c.empresa["id"], dados)
        self.assertIn("pausada por fatura vencida", str(ctx.exception))
        # Admin libera: volta a publicar mesmo devendo.
        self.assertEqual(
            cobranca.liberar_empresa_admin(c.db, c.empresa["id"]), 1)
        self.assertEqual(
            dom.publicar_diaria(c.db, c.empresa["id"], dados)["status"],
            "ativa")
        # Baixa manual e receita da dashboard.
        fatura = cobranca.faturas_vencidas(c.db, c.empresa["id"])[0]
        cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])
        resumo = cobranca.resumo_receita(c.db)
        self.assertEqual(resumo["faturado"], 1000)
        self.assertEqual(resumo["recebido"], 1000)
        self.assertEqual(resumo["em_aberto"], 0)
        self.assertEqual(resumo["atrasado"], 0)
        with self.assertRaises(dom.Erro):
            cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])

    def test_correcao_de_presenca_ajusta_fatura_aberta_e_paga(self):
        c = Cenario()
        did = c.diaria_fechada([(c.freelancers[0], "presente")])
        presenca = c.db.query(
            "SELECT * FROM presencas WHERE diaria_id = ?", (did,))[0]
        self.assertEqual(c.fatura_unica()["total_centavos"], 1000)
        # Aberta: presente -> ausente zera; volta -> cobra de novo.
        dom.corrigir_presenca_admin(c.db, presenca["id"], "ausente")
        self.assertEqual(c.fatura_unica()["total_centavos"], 0)
        dom.corrigir_presenca_admin(c.db, presenca["id"], "presente")
        self.assertEqual(c.fatura_unica()["total_centavos"], 1000)
        # Paga: presente -> ausente gera crédito registrado.
        fatura = c.fatura_unica()
        cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])
        dom.corrigir_presenca_admin(c.db, presenca["id"], "ausente")
        faturas = cobranca.faturas_da_empresa(c.db, c.empresa["id"])
        creditos = [i for f in faturas
                    for i in cobranca.itens_da_fatura(c.db, f["id"])
                    if i["tipo"] == "ajuste_credito"]
        self.assertEqual(len(creditos), 1)
        self.assertEqual(creditos[0]["valor_centavos"], -1000)
        # Volta a presente: crédito é desfeito, sem cobrança duplicada.
        dom.corrigir_presenca_admin(c.db, presenca["id"], "presente")
        resumo = cobranca.resumo_receita(c.db)
        self.assertEqual(resumo["faturado"], 1000)
        self.assertEqual(resumo["recebido"], 1000)
        self.assertEqual(resumo["em_aberto"], 0)


class TestFluxoHTTPCheckout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App(db=LocalDB(":memory:"), configurado=False)
        cls.cliente_mp, cls.transporte = cliente_mock()
        cls.app.mp_cliente = cls.cliente_mp
        cobranca.salvar_configuracao(cls.app.db, True, 1000, 3,
                                     cota_gratuita=0)
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0),
                                           criar_handler(cls.app))
        cls.porta = cls.servidor.server_address[1]
        cls.thread = threading.Thread(target=cls.servidor.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()

    def pedir(self, metodo, caminho, dados=None, cookie="",
              json_corpo=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.porta,
                                          timeout=10)
        headers = {"Cookie": cookie}
        corpo = None
        if json_corpo is not None:
            corpo = json.dumps(json_corpo)
            headers["Content-Type"] = "application/json"
        elif dados is not None:
            corpo = urlencode(dados)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(metodo, caminho, corpo, headers)
        resp = conn.getresponse()
        texto = resp.read().decode()
        novo_cookie = cookie
        for nome, valor in resp.getheaders():
            if nome.lower() == "set-cookie" and valor.startswith("sessao="):
                novo_cookie = valor.split(";")[0]
        destino = resp.getheader("Location") or ""
        conn.close()
        return resp.status, destino, texto, novo_cookie

    def test_fatura_pix_webhook_e_admin(self):
        db = self.app.db
        empresa = dom.cadastrar(db, "empresa", "Buffet HTTP",
                                "31999990009", CPFS[3], "Contagem",
                                "senha123", 1)
        free = dom.cadastrar(db, "freelancer", "Free HTTP",
                             "31999990019", CPFS[4], "Contagem",
                             "senha123", 1, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
        agora = dom.agora()
        inicio = agora - timedelta(hours=2)
        _, did = db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (empresa["id"], "Garçom", "Garçom",
             inicio.strftime("%Y-%m-%d"), dom.fmt_dt(inicio),
             dom.fmt_dt(inicio + timedelta(hours=8)), 15000, 1,
             "Contagem", "", "", dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), "ativa",
             dom.fmt_dt(inicio), dom.fmt_dt(inicio)))
        db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'confirmado',?,?)",
            (did, free["id"], dom.fmt_dt(agora), dom.fmt_dt(agora)))
        dom.marcar_presenca(db, empresa["id"], did, free["id"],
                            "presente", momento=agora)
        dom.fechar_lista_presenca(db, empresa["id"], did, momento=agora)
        fatura = cobranca.faturas_da_empresa(db, empresa["id"])[0]
        self.assertEqual(fatura["total_centavos"], 1000)

        # Empresa loga, vê faturas e gera o Pix na página.
        _, _, _, cookie = self.pedir(
            "POST", "/login",
            {"telefone": "31999990009", "senha": "senha123"})
        status, _, html, _ = self.pedir("GET", "/empresa/faturas",
                                        cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Minhas faturas", html)
        self.assertIn("R$ 10,00", html)
        self.assertIn("Teste gratuito", html)
        status, _, html, _ = self.pedir(
            "GET", f"/empresa/faturas/{fatura['id']}", cookie=cookie)
        self.assertIn("Extrato", html)
        csrf = re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        status, destino, _, _ = self.pedir(
            "POST", f"/empresa/faturas/{fatura['id']}/pix",
            {"csrf": csrf, "email_cobranca": "financeiro@buffet.com.br"},
            cookie=cookie)
        self.assertEqual(status, 303)
        status, _, html, _ = self.pedir(
            "GET", f"/empresa/faturas/{fatura['id']}", cookie=cookie)
        self.assertIn("Pix copia e cola", html)
        self.assertIn("000201pix-copia-e-cola-", html)

        # HEAD não gera efeito colateral na página da fatura.
        antes = db.query("SELECT COUNT(*) AS n FROM cobrancas_pix")[0]["n"]
        status, _, _, _ = self.pedir(
            "HEAD", f"/empresa/faturas/{fatura['id']}", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(
            db.query("SELECT COUNT(*) AS n FROM cobrancas_pix")[0]["n"],
            antes)

        # Webhook (JSON) baixa a fatura depois da aprovação no mock.
        pix = cobranca.pix_vigente(db, fatura["id"])
        self.transporte.aprovar(pix["mp_payment_id"])
        status, _, corpo, _ = self.pedir(
            "POST", "/webhooks/mercado-pago",
            json_corpo={"type": "order",
                        "data": {"id": pix["mp_payment_id"]}})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(corpo), {"ok": True})
        self.assertEqual(cobranca.buscar_fatura(db, fatura["id"])
                         ["status"], "paga")

        # Freelancer não vê cobrança: rota da empresa barra.
        _, _, _, cookie_free = self.pedir(
            "POST", "/login",
            {"telefone": "31999990019", "senha": "senha123"})
        status, destino, _, _ = self.pedir("GET", "/empresa/faturas",
                                           cookie=cookie_free)
        self.assertEqual(status, 303)

        # Admin vê receita e configuração da cobrança.
        _, _, _, cookie_admin = self.pedir(
            "POST", "/admin/login",
            {"usuario": "admin-teste", "senha": "senha-teste-admin"})
        status, _, html, _ = self.pedir("GET", "/admin/cobranca",
                                        cookie=cookie_admin)
        self.assertEqual(status, 200)
        self.assertIn("faturado", html)
        self.assertIn("Buffet HTTP", html)
        self.assertIn("Teste gratuito e isenção por empresa", html)
        self.assertIn("Confirmações gratuitas de teste", html)
        self.assertNotIn("token-de-teste", html)
        status, _, html, _ = self.pedir("GET", "/admin",
                                        cookie=cookie_admin)
        self.assertIn("Receita da plataforma", html)


class TestCotaGratuita(unittest.TestCase):
    """Limite gratuito de teste: 10 confirmações por empresa; da 11ª
    em diante, R$ 10 por pessoa confirmada que trabalhou."""

    def cenario_cota(self, cota=10):
        c = Cenario()
        cobranca.salvar_configuracao(c.db, True, 1000, 3,
                                     cota_gratuita=cota)
        return c

    def trabalhar(self, c, n):
        """n presenças presentes, em diárias de até 3 freelancers."""
        dids = []
        while n > 0:
            lote = c.freelancers[:min(n, 3)]
            dids.append(c.diaria_fechada(
                [(f, "presente") for f in lote]))
            n -= len(lote)
        return dids

    def test_padrao_dez_gratuitas_e_decima_primeira_cobra(self):
        # Padrão do sistema, sem configuração gravada: cota 10.
        db = LocalDB(":memory:")
        inicializar(db)
        self.assertEqual(cobranca.configuracao(db)["cota_gratuita"], 10)
        c = self.cenario_cota()
        self.trabalhar(c, 11)
        fatura = c.fatura_unica()
        self.assertEqual(fatura["qtd_itens"], 11)
        self.assertEqual(fatura["qtd_gratuitas"], 10)
        self.assertEqual(fatura["qtd_cobradas"], 1)
        self.assertEqual(fatura["total_centavos"], 1000)  # só a 11ª
        self.assertEqual(fatura["saldo_centavos"], 1000)
        detalhe = cobranca.detalhe_fatura(c.db, c.empresa["id"],
                                          fatura["id"])
        valores = [i["valor_centavos"] for i in detalhe["itens"]]
        self.assertEqual(valores, [0] * 10 + [1000])
        self.assertIn("teste gratuito (1/10)",
                      detalhe["itens"][0]["descricao"])
        self.assertIn("teste gratuito (10/10)",
                      detalhe["itens"][9]["descricao"])
        saldo = cobranca.saldo_cota(c.db, c.empresa["id"])
        self.assertEqual(saldo, {"cota": 10, "usadas": 10,
                                 "restantes": 0, "isenta": False})
        # Pix da fatura mista cobra só o excedente (1 × R$ 10).
        cliente, transporte = cliente_mock()
        pix = cobranca.gerar_pix_fatura(
            c.db, c.empresa["id"], fatura["id"],
            email="financeiro@buffet.com.br", cliente=cliente)
        self.assertEqual(pix["valor_centavos"], 1000)
        corpo = transporte.chamadas[-1][3]
        self.assertEqual(corpo["total_amount"], "10.00")
        self.assertIn("1 confirmação(ões) cobrada(s)",
                      corpo["description"])
        # Idempotência: sincronizar de novo não consome cota de novo.
        cobranca.sincronizar_empresa(c.db, c.empresa["id"])
        self.assertEqual(c.fatura_unica()["total_centavos"], 1000)
        self.assertEqual(
            cobranca.saldo_cota(c.db, c.empresa["id"])["usadas"], 10)

    def test_semana_so_gratuita_fatura_zero_sem_pix(self):
        c = self.cenario_cota()
        self.trabalhar(c, 3)
        fatura = c.fatura_unica()
        self.assertEqual(fatura["total_centavos"], 0)
        self.assertEqual(fatura["saldo_centavos"], 0)
        self.assertEqual(fatura["estado"], "sem_saldo")
        self.assertEqual(fatura["qtd_gratuitas"], 3)
        saldo = cobranca.saldo_cota(c.db, c.empresa["id"])
        self.assertEqual((saldo["usadas"], saldo["restantes"]), (3, 7))
        cliente, _ = cliente_mock()
        with self.assertRaises(dom.Erro) as ctx:
            cobranca.gerar_pix_fatura(
                c.db, c.empresa["id"], fatura["id"],
                email="financeiro@buffet.com.br", cliente=cliente)
        self.assertIn("não tem saldo", str(ctx.exception))
        with self.assertRaises(dom.Erro):
            cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])
        # Não pausa publicação: nada vencido.
        self.assertEqual(cobranca.empresa_pausada(c.db, c.empresa["id"]),
                         [])

    def test_correcao_libera_cota_sem_reprecificar_cobrada(self):
        c = self.cenario_cota()
        dids = self.trabalhar(c, 11)
        presenca = c.db.query(
            "SELECT * FROM presencas WHERE diaria_id = ? ORDER BY id",
            (dids[0],))[0]
        # 1ª (gratuita) vira ausente: a 11ª NÃO vira gratuita
        # retroativamente, mas a vaga da cota libera p/ a próxima.
        dom.corrigir_presenca_admin(c.db, presenca["id"], "ausente")
        fatura = c.fatura_unica()
        self.assertEqual(fatura["total_centavos"], 1000)
        self.assertEqual(fatura["qtd_gratuitas"], 9)
        saldo = cobranca.saldo_cota(c.db, c.empresa["id"])
        self.assertEqual((saldo["usadas"], saldo["restantes"]), (9, 1))
        self.trabalhar(c, 1)   # consome a vaga liberada: R$ 0
        fatura = c.fatura_unica()
        self.assertEqual(fatura["total_centavos"], 1000)
        self.assertEqual(fatura["qtd_gratuitas"], 10)
        self.assertEqual(
            cobranca.saldo_cota(c.db, c.empresa["id"])["restantes"], 0)
        self.trabalhar(c, 1)   # cota cheia de novo: cobra
        self.assertEqual(c.fatura_unica()["total_centavos"], 2000)

    def test_correcao_gratuita_em_fatura_paga_nao_gera_credito(self):
        c = self.cenario_cota()
        dids = self.trabalhar(c, 11)
        fatura = c.fatura_unica()
        cobranca.marcar_fatura_paga_admin(c.db, fatura["id"])
        presenca = c.db.query(
            "SELECT * FROM presencas WHERE diaria_id = ? ORDER BY id",
            (dids[0],))[0]
        dom.corrigir_presenca_admin(c.db, presenca["id"], "ausente")
        # Sem crédito de R$ 0 e sem mexer no que foi pago; cota libera.
        creditos = [i for f in cobranca.faturas_da_empresa(
                        c.db, c.empresa["id"])
                    for i in cobranca.itens_da_fatura(c.db, f["id"])
                    if i["tipo"].startswith("ajuste")]
        self.assertEqual(creditos, [])
        self.assertEqual(
            cobranca.saldo_cota(c.db, c.empresa["id"])["usadas"], 9)
        # Volta a presente: consome a cota de novo, sem débito novo.
        dom.corrigir_presenca_admin(c.db, presenca["id"], "presente")
        self.assertEqual(
            cobranca.saldo_cota(c.db, c.empresa["id"])["usadas"], 10)
        resumo = cobranca.resumo_receita(c.db)
        self.assertEqual((resumo["faturado"], resumo["recebido"],
                          resumo["em_aberto"]), (1000, 1000, 0))

    def test_admin_muda_cota_vale_para_itens_novos(self):
        c = self.cenario_cota()
        self.trabalhar(c, 11)
        self.assertEqual(c.fatura_unica()["total_centavos"], 1000)
        # Aumenta para 12: próximas 2 gratuitas; a 11ª já cobrada
        # continua cobrada (sem crédito retroativo).
        cobranca.salvar_configuracao(c.db, True, 1000, 3,
                                     cota_gratuita=12)
        saldo = cobranca.saldo_cota(c.db, c.empresa["id"])
        self.assertEqual((saldo["usadas"], saldo["restantes"]), (10, 2))
        self.trabalhar(c, 3)
        fatura = c.fatura_unica()
        self.assertEqual(fatura["qtd_gratuitas"], 12)
        self.assertEqual(fatura["total_centavos"], 2000)  # 11ª + 14ª
        # Diminui abaixo do já usado: nada reprecifica, só não há
        # mais gratuita daqui para frente.
        cobranca.salvar_configuracao(c.db, True, 1000, 3,
                                     cota_gratuita=5)
        self.assertEqual(
            cobranca.saldo_cota(c.db, c.empresa["id"])["restantes"], 0)
        self.trabalhar(c, 1)
        fatura = c.fatura_unica()
        self.assertEqual(fatura["qtd_gratuitas"], 12)
        self.assertEqual(fatura["total_centavos"], 3000)
        # Admin enxerga a cota usada por empresa.
        cotas = cobranca.cotas_admin(c.db)
        self.assertEqual(cotas[0]["empresa_nome"], "Buffet Sabor")
        self.assertEqual(cotas[0]["usadas"], 12)
        with self.assertRaises(dom.Erro):
            cobranca.salvar_configuracao(c.db, True, 1000, 3,
                                         cota_gratuita=-1)


if __name__ == "__main__":
    unittest.main()
