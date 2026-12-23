"""Portaria da empresa (ordem de João, 2026-12-22): a empresa cadastra
a portaria e ganha uma página exclusiva por link com os confirmados
de hoje/próximas horas para liberar a entrada — sem login, sem CPF,
sem telefone, sem chave Pix, isolada por empresa, link revogável.
Sem e-mail (decisão do João, 2026-12-22 23:26): o admin da empresa
copia o sublink e envia à portaria; confirmações aparecem lá
automaticamente.
"""
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"

from layonwork import domain as dom  # noqa: E402
from layonwork import portaria as port  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780", "28625587887"]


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
        p = port.salvar_portaria(self.db, self.empresa["id"], "Portão B")
        self.assertTrue(p["ativo"])
        self.assertGreaterEqual(len(p["token"]), 32)
        link = port.link_portaria(p, base="https://exemplo.test")
        self.assertTrue(link.startswith("https://exemplo.test/portaria/"))
        p2 = port.salvar_portaria(self.db, self.empresa["id"],
                                  "Portaria principal")
        self.assertEqual(p2["token"], p["token"])
        self.assertEqual(p2["nome"], "Portaria principal")

    def test_revogar_mata_link_e_regenerar_troca(self):
        p = port.salvar_portaria(self.db, self.empresa["id"],
                                 "Portaria")
        token_antigo = p["token"]
        self.assertIsNotNone(port.lista_portaria(self.db, token_antigo))
        port.revogar_link(self.db, self.empresa["id"])
        self.assertIsNone(port.lista_portaria(self.db, token_antigo))
        p2 = port.salvar_portaria(self.db, self.empresa["id"],
                                  "Portaria")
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
        port.salvar_portaria(self.db, self.empresa["id"], "Portaria")
        port.salvar_portaria(self.db, self.outra["id"], "Portaria")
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
        port.salvar_portaria(self.db, self.empresa["id"], "Portão B")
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
        port.salvar_portaria(self.db, self.empresa["id"], "Portaria")
        diaria = self.publicar(inicio_em_horas=72)
        self.confirmar(diaria, self.ana)
        token = port.portaria_da_empresa(
            self.db, self.empresa["id"])["token"]
        dados = port.lista_portaria(self.db, token, momento=self.agora)
        self.assertEqual(dados["itens"], [])


class TestSemEmail(Base):
    """Decisão do João: sem disparo por e-mail — só o sublink."""

    def test_modulo_sem_disparo_de_email(self):
        for nome in ("ClienteBrevo", "ClienteResend", "enviar_email_portaria",
                     "notificar_portaria", "email_configurado"):
            self.assertFalse(hasattr(port, nome), nome)

    def test_confirmacao_aparece_e_cancelamento_some_da_lista(self):
        p = port.salvar_portaria(self.db, self.empresa["id"], "Portão B")
        diaria = self.publicar()
        interesse = self.confirmar(diaria, self.ana)
        dados = port.lista_portaria(self.db, p["token"], momento=self.agora)
        self.assertEqual([i["freelancer_nome"] for i in dados["itens"]],
                         ["Ana Silva"])
        dom.cancelar_confirmacao(self.db, self.empresa["id"],
                                 diaria["id"], interesse["id"],
                                 momento=self.agora)
        dados = port.lista_portaria(self.db, p["token"], momento=self.agora)
        self.assertEqual(dados["itens"], [])

    def test_desistencia_e_cancelamento_de_diaria_tiram_da_lista(self):
        p = port.salvar_portaria(self.db, self.empresa["id"], "Portaria")
        diaria = self.publicar()
        self.confirmar(diaria, self.ana)
        dom.desistir(self.db, self.ana["id"], diaria["id"],
                     momento=self.agora)
        diaria2 = self.publicar()
        self.confirmar(diaria2, self.bruno)
        dom.cancelar_diaria(self.db, self.empresa["id"], diaria2["id"])
        dados = port.lista_portaria(self.db, p["token"], momento=self.agora)
        self.assertEqual(dados["itens"], [])

    def test_interface_empresa_sem_campo_email_com_copiar(self):
        from layonwork import templates as tpl
        p = port.salvar_portaria(self.db, self.empresa["id"], "Portão B")
        link = port.link_portaria(p, base="https://exemplo.test")
        html = tpl.bloco_portaria_empresa(p, link, "csrf-teste")
        self.assertIn("Copiar link", html)
        self.assertIn("Enviar para a portaria", html)
        self.assertIn(link, html)
        self.assertNotIn('name="email"', html)
        self.assertNotIn("E-mail da portaria", html)


if __name__ == "__main__":
    unittest.main()
