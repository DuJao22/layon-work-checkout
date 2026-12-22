"""Portaria da empresa (ordem de João, 2026-12-22): a empresa cadastra
a portaria e ganha uma página exclusiva por link com os confirmados
de hoje/próximas horas para liberar a entrada — sem login, sem CPF,
sem telefone, sem chave Pix, isolada por empresa, link revogável.
E-mail automático via Resend (mock): confirmação/cancelamento disparam;
sem RESEND_API_KEY nada quebra.
"""
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"
os.environ.pop("RESEND_API_KEY", None)

from layonwork import domain as dom  # noqa: E402
from layonwork import portaria as port  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780", "28625587887"]


class ClienteEmailMock:
    def __init__(self, configurado=True, falhar=False):
        self.configurado = configurado
        self.falhar = falhar
        self.enviados = []

    def enviar(self, para, assunto, texto, html):
        if self.falhar:
            raise RuntimeError("falha simulada com segredo-que-nao-vaza")
        self.enviados.append({"para": para, "assunto": assunto,
                              "texto": texto, "html": html})
        return {"id": "mock"}


class Base(unittest.TestCase):
    def setUp(self):
        self.db = LocalDB(tempfile.mktemp(suffix=".db"))
        inicializar(self.db)
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            self.db, "empresa", "Buffet Sabor", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.outra = dom.cadastrar(
            self.db, "empresa", "Bar do Zé", "31999990009", CPFS[5],
            "Contagem", "senha123", 1)
        self.ana = dom.cadastrar(
            self.db, "freelancer", "Ana Silva", "31999990002", CPFS[1],
            "Contagem", "senha123", 1,
            chave_pix="ana.silva@exemplo.com", chave_pix_tipo="email",
            declaracao_pix=1)
        self.bruno = dom.cadastrar(
            self.db, "freelancer", "Bruno Costa", "31999990003", CPFS[2],
            "Contagem", "senha123", 1,
            chave_pix="bruno.costa@exemplo.com", chave_pix_tipo="email",
            declaracao_pix=1)
        self.mock = ClienteEmailMock()
        port.CLIENTE_EMAIL = self.mock
        port.ENVIAR_SINCRONO = True

    def tearDown(self):
        port.CLIENTE_EMAIL = None
        port.ENVIAR_SINCRONO = False

    def publicar(self, empresa=None, inicio_em_horas=2, vagas=2):
        empresa = empresa or self.empresa
        inicio = self.agora + timedelta(hours=inicio_em_horas)
        termino = inicio + timedelta(hours=5)
        if termino.date() != inicio.date():
            termino = inicio.replace(hour=23, minute=59)
        return dom.publicar_diaria(self.db, empresa["id"], {
            "funcao": "Garçom", "categoria": "Garçom",
            "data": inicio.strftime("%Y-%m-%d"),
            "inicio": inicio.strftime("%H:%M"),
            "termino": termino.strftime("%H:%M"),
            "valor": "150,00", "prazo_pagamento_dias": 0, "vagas": vagas,
            "cidade": "Contagem", "local": "Salão principal",
            "libera_prioritarios_em":
                dom.fmt_dt(self.agora - timedelta(days=2))[:16],
            "libera_geral_em":
                dom.fmt_dt(self.agora - timedelta(days=1))[:16]})

    def interesse(self, diaria, freelancer):
        dom.eu_vou(self.db, freelancer["id"], diaria["id"],
                   momento=self.agora)
        return self.db.query(
            "SELECT id FROM interesses WHERE diaria_id = ? "
            "AND freelancer_id = ?", (diaria["id"], freelancer["id"]))[0]

    def confirmar(self, diaria, freelancer, empresa=None):
        empresa = empresa or self.empresa
        interesse = self.interesse(diaria, freelancer)
        dom.confirmar(self.db, empresa["id"], diaria["id"], interesse["id"])
        return interesse


class TestCadastroELink(Base):
    def test_cadastro_gera_link_longo_e_atualizar_nao_troca(self):
        p = port.salvar_portaria(self.db, self.empresa["id"],
                                 "Portão B", "portaria@exemplo.com")
        self.assertTrue(p["ativo"])
        self.assertGreaterEqual(len(p["token"]), 32)
        link = port.link_portaria(p, base="https://exemplo.test")
        self.assertTrue(link.startswith("https://exemplo.test/portaria/"))
        p2 = port.salvar_portaria(self.db, self.empresa["id"],
                                  "Portaria principal", "")
        self.assertEqual(p2["token"], p["token"])
        self.assertIsNone(p2["email"])

    def test_email_invalido_recusado(self):
        with self.assertRaises(dom.Erro):
            port.salvar_portaria(self.db, self.empresa["id"],
                                 "Portaria", "nao-e-email")

    def test_revogar_mata_link_e_regenerar_troca(self):
        p = port.salvar_portaria(self.db, self.empresa["id"],
                                 "Portaria", None)
        token_antigo = p["token"]
        self.assertIsNotNone(port.lista_portaria(self.db, token_antigo))
        port.revogar_link(self.db, self.empresa["id"])
        self.assertIsNone(port.lista_portaria(self.db, token_antigo))
        p2 = port.salvar_portaria(self.db, self.empresa["id"],
                                  "Portaria", None)
        self.assertNotEqual(p2["token"], token_antigo)
        port.regenerar_link(self.db, self.empresa["id"])
        self.assertIsNone(port.lista_portaria(self.db, p2["token"]))

    def test_token_invalido_404_na_rota(self):
        app = App(db=self.db, configurado=True)
        status, _tipo, corpo, _h = app.tratar(
            "GET", "/portaria/token-invalido-qualquer", {}, {}, {})
        self.assertEqual(status, 404)
        self.assertIn("não encontrada", corpo.decode())


class TestListaPortaria(Base):
    def test_so_confirmados_da_empresa_dona(self):
        port.salvar_portaria(self.db, self.empresa["id"], "Portaria", None)
        port.salvar_portaria(self.db, self.outra["id"], "Portaria", None)
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        self.interesse(diaria, self.bruno)  # só EU VOU, não confirmado
        diaria_outra = self.publicar(empresa=self.outra)
        self.confirmar(diaria_outra, self.bruno, empresa=self.outra)

        token = port.portaria_da_empresa(
            self.db, self.empresa["id"])["token"]
        dados = port.lista_portaria(self.db, token, momento=self.agora)
        nomes = [i["freelancer_nome"] for i in dados["itens"]]
        self.assertEqual(nomes, ["Ana Silva"])
        item = dados["itens"][0]
        self.assertEqual(item["funcao"], "Garçom")
        self.assertEqual(item["empresa_nome"], "Buffet Sabor")
        for sensivel in ("cpf", "telefone", "chave_pix", "valor_centavos"):
            self.assertNotIn(sensivel, item)

    def test_pagina_sem_dado_sensivel_e_com_foto_autorizada(self):
        port.salvar_portaria(self.db, self.empresa["id"], "Portão B", None)
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        token = port.portaria_da_empresa(
            self.db, self.empresa["id"])["token"]
        app = App(db=self.db, configurado=True)
        status, _tipo, corpo, _h = app.tratar(
            "GET", f"/portaria/{token}", {}, {}, {})
        html = corpo.decode()
        self.assertEqual(status, 200)
        self.assertIn("Ana Silva", html)
        self.assertIn("Garçom", html)
        self.assertNotIn(CPFS[1], html)
        self.assertNotIn("31999990002", html)
        self.assertNotIn("ana.silva@exemplo.com", html)
        self.assertTrue(port.foto_autorizada(
            self.db, token, self.ana["id"], momento=self.agora))
        self.assertFalse(port.foto_autorizada(
            self.db, token, self.bruno["id"], momento=self.agora))

    def test_fora_da_janela_nao_aparece(self):
        port.salvar_portaria(self.db, self.empresa["id"], "Portaria", None)
        diaria = self.publicar(inicio_em_horas=72)
        self.confirmar(diaria, self.ana)
        token = port.portaria_da_empresa(
            self.db, self.empresa["id"])["token"]
        dados = port.lista_portaria(self.db, token, momento=self.agora)
        self.assertEqual(dados["itens"], [])


class TestEmailPortaria(Base):
    def cadastrar_com_email(self):
        return port.salvar_portaria(self.db, self.empresa["id"],
                                    "Portão B", "portaria@exemplo.com")

    def test_confirmacao_dispara_email_com_link(self):
        p = self.cadastrar_com_email()
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        self.assertEqual(len(self.mock.enviados), 1)
        email = self.mock.enviados[0]
        self.assertEqual(email["para"], "portaria@exemplo.com")
        self.assertIn("Ana Silva", email["assunto"])
        self.assertIn("Garçom", email["texto"])
        self.assertIn(f"/portaria/{p['token']}", email["texto"])
        self.assertNotIn(CPFS[1], email["texto"])
        auditoria = self.db.query(
            "SELECT detalhe FROM auditoria WHERE acao = 'email_portaria'")
        self.assertEqual(len(auditoria), 1)
        self.assertIn("enviado", auditoria[0]["detalhe"])
        self.assertNotIn("portaria@exemplo.com", auditoria[0]["detalhe"])
        self.assertNotIn(p["token"], auditoria[0]["detalhe"])

    def test_cancelar_confirmacao_avisa_nao_liberar(self):
        self.cadastrar_com_email()
        diaria = self.publicar()
        interesse = self.confirmar(diaria, self.ana)
        dom.cancelar_confirmacao(self.db, self.empresa["id"],
                                 diaria["id"], interesse["id"],
                                 momento=self.agora)
        self.assertEqual(len(self.mock.enviados), 2)
        self.assertIn("Não liberar", self.mock.enviados[1]["assunto"])
        token = port.portaria_da_empresa(
            self.db, self.empresa["id"])["token"]
        dados = port.lista_portaria(self.db, token, momento=self.agora)
        self.assertEqual(dados["itens"], [])

    def test_desistencia_e_cancelamento_de_diaria_avisam(self):
        self.cadastrar_com_email()
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        dom.desistir(self.db, self.ana["id"], diaria["id"],
                     momento=self.agora)
        diaria2 = self.publicar()
        self.confirmar(diaria2, self.bruno)
        dom.cancelar_diaria(self.db, self.empresa["id"], diaria2["id"])
        assuntos = [e["assunto"] for e in self.mock.enviados]
        self.assertEqual(len(assuntos), 4)
        self.assertIn("Não liberar", assuntos[1])
        self.assertIn("Diária cancelada", assuntos[3])

    def test_sem_chave_nao_quebra_confirmacao(self):
        port.CLIENTE_EMAIL = ClienteEmailMock(configurado=False)
        self.cadastrar_com_email()
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)  # não levanta
        status = self.db.query(
            "SELECT status FROM interesses WHERE diaria_id = ?",
            (diaria["id"],))[0]["status"]
        self.assertEqual(status, "confirmado")
        detalhe = self.db.query(
            "SELECT detalhe FROM auditoria WHERE acao = 'email_portaria'"
        )[0]["detalhe"]
        self.assertIn("nao_configurado", detalhe)

    def test_falha_de_email_nao_quebra_nem_vaza(self):
        port.CLIENTE_EMAIL = ClienteEmailMock(falhar=True)
        self.cadastrar_com_email()
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        detalhe = self.db.query(
            "SELECT detalhe FROM auditoria WHERE acao = 'email_portaria'"
        )[0]["detalhe"]
        self.assertIn("falhou", detalhe)
        self.assertNotIn("segredo-que-nao-vaza", detalhe)

    def test_sem_email_cadastrado_nao_dispara(self):
        port.salvar_portaria(self.db, self.empresa["id"], "Portaria", None)
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        self.assertEqual(self.mock.enviados, [])


if __name__ == "__main__":
    unittest.main()
