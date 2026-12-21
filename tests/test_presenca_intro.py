"""Intro cinematográfica + lista de presença, contabilidade do
pagamento e bloqueio progressivo por faltas (regras de João)."""
import os
import re
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"

from layonwork import domain as dom  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App  # noqa: E402

CPFS = ["52998224725", "39053344705", "14538206717", "11144477735",
        "93541134780", "28625587887", "15350946056", "74697131401"]


def banco():
    db = LocalDB(tempfile.mktemp(suffix=".db"))
    inicializar(db)
    return db


class Cenario:
    """Empresa + freelancers + diária já iniciada com confirmados."""

    def __init__(self, db, n_freelancers=2, vagas=None, valor="150,00"):
        self.db = db
        self.agora = dom.agora()
        self.empresa = dom.cadastrar(
            db, "empresa", "Bar do Zé", "31999990001", CPFS[0],
            "Contagem", "senha123", 1)
        self.freelancers = [
            dom.cadastrar(db, "freelancer", f"Free {i}", f"3199999001{i}",
                          CPFS[i + 1], "Contagem", "senha123", 1)
            for i in range(n_freelancers)]
        inicio = self.agora - timedelta(hours=1)
        self.diaria = self._publicar(inicio, vagas or n_freelancers, valor)
        for f in self.freelancers[:vagas or n_freelancers]:
            self.confirmar(self.diaria, f)

    def _publicar(self, inicio, vagas, valor="150,00"):
        # Publica "no passado" direto no banco: as regras de liberação
        # já foram testadas; aqui o foco é presença/pagamento/falta.
        _, did = self.db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.empresa["id"], "Garçom", "Garçom",
             inicio.strftime("%Y-%m-%d"), dom.fmt_dt(inicio),
             dom.fmt_dt(inicio + timedelta(hours=8)),
             int(float(valor.replace(",", ".")) * 100), vagas,
             "Contagem", "", "",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), "ativa",
             dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=2))))
        return dom.buscar_diaria(self.db, did)

    def confirmar(self, diaria, freelancer):
        self.db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'confirmado',?,?)",
            (diaria["id"], freelancer["id"], dom.fmt_dt(self.agora),
             dom.fmt_dt(self.agora)))

    def diaria_fechada(self, freelancer, status, dias_atras=1):
        """Diária passada com lista fechada e a marcação dada."""
        inicio = self.agora - timedelta(days=dias_atras, hours=2)
        diaria = self._publicar(inicio, 1)
        self.confirmar(diaria, freelancer)
        dom.marcar_presenca(self.db, self.empresa["id"], diaria["id"],
                            freelancer["id"], status, momento=self.agora)
        return dom.fechar_lista_presenca(
            self.db, self.empresa["id"], diaria["id"], momento=self.agora)


class TestListaPresenca(unittest.TestCase):
    def setUp(self):
        self.db = banco()
        self.c = Cenario(self.db, n_freelancers=2)

    def test_nao_fecha_com_alguem_sem_marcacao(self):
        c, db = self.c, self.db
        dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                            c.freelancers[0]["id"], "presente")
        with self.assertRaises(dom.Erro) as ctx:
            dom.fechar_lista_presenca(db, c.empresa["id"], c.diaria["id"])
        self.assertIn("faltam marcar 1 de 2", str(ctx.exception))
        estado = dom.lista_presenca(db, c.empresa["id"], c.diaria["id"])
        self.assertFalse(estado["fechada"])

    def test_fecha_com_todos_e_gera_contabilidade(self):
        c, db = self.c, self.db
        dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                            c.freelancers[0]["id"], "presente")
        # Corrigir antes de fechar é permitido.
        dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                            c.freelancers[1]["id"], "presente")
        dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                            c.freelancers[1]["id"], "ausente")
        resultado = dom.fechar_lista_presenca(
            db, c.empresa["id"], c.diaria["id"])
        self.assertEqual(resultado["total_centavos"], 15000)
        self.assertEqual(resultado["presentes"], [c.freelancers[0]["id"]])
        self.assertEqual(resultado["ausentes"], [c.freelancers[1]["id"]])
        fin = dom.financeiro_empresa(db, c.empresa["id"])
        self.assertEqual(fin["totais"]["a_pagar_centavos"], 15000)
        self.assertEqual(fin["totais"]["presencas"], 1)
        self.assertEqual(fin["totais"]["ausencias"], 1)
        # Ausente não tem nada a receber; presente tem o valor da diária.
        self.assertEqual(dom.financeiro_freelancer(
            db, c.freelancers[0]["id"])["a_receber_centavos"], 15000)
        self.assertEqual(dom.financeiro_freelancer(
            db, c.freelancers[1]["id"])["a_receber_centavos"], 0)
        # Avisos internos dos dois lados.
        tipos = {n["tipo"] for n in dom.notificacoes_do_usuario(
            db, c.freelancers[0]["id"])}
        self.assertIn("presenca_confirmada", tipos)
        tipos = {n["tipo"] for n in dom.notificacoes_do_usuario(
            db, c.freelancers[1]["id"])}
        self.assertIn("ausencia_registrada", tipos)
        # Fechar de novo / marcar depois de fechada: barrado.
        with self.assertRaises(dom.Erro):
            dom.fechar_lista_presenca(db, c.empresa["id"], c.diaria["id"])
        with self.assertRaises(dom.Erro):
            dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                                c.freelancers[0]["id"], "ausente")

    def test_pagamento_e_confirmacao_de_recebimento(self):
        c, db = self.c, self.db
        for f, status in zip(c.freelancers, ("presente", "ausente")):
            dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                                f["id"], status)
        # Pagar antes de fechar: barrado.
        with self.assertRaises(dom.Erro):
            dom.marcar_pago(db, c.empresa["id"], c.diaria["id"])
        dom.fechar_lista_presenca(db, c.empresa["id"], c.diaria["id"])
        pagos = dom.marcar_pago(db, c.empresa["id"], c.diaria["id"])
        self.assertEqual(pagos, [c.freelancers[0]["id"]])
        fin = dom.financeiro_empresa(db, c.empresa["id"])
        self.assertEqual(fin["totais"]["a_pagar_centavos"], 0)
        self.assertEqual(fin["totais"]["pago_centavos"], 15000)
        tipos = {n["tipo"] for n in dom.notificacoes_do_usuario(
            db, c.freelancers[0]["id"])}
        self.assertIn("pagamento_marcado", tipos)
        # Freelancer confirma o recebimento; repetir é barrado.
        self.assertTrue(dom.confirmar_recebimento(
            db, c.freelancers[0]["id"], c.diaria["id"]))
        with self.assertRaises(dom.Erro):
            dom.confirmar_recebimento(
                db, c.freelancers[0]["id"], c.diaria["id"])
        # Ausente não confirma recebimento.
        with self.assertRaises(dom.Erro):
            dom.confirmar_recebimento(
                db, c.freelancers[1]["id"], c.diaria["id"])

    def test_lista_so_abre_no_inicio_e_so_da_empresa_dona(self):
        c, db = self.c, self.db
        outra = dom.cadastrar(db, "empresa", "Outra", "31999990009",
                              CPFS[7], "Betim", "senha123", 1)
        with self.assertRaises(dom.Erro):
            dom.marcar_presenca(db, outra["id"], c.diaria["id"],
                                c.freelancers[0]["id"], "presente")
        futura = c._publicar(c.agora + timedelta(days=1), 1)
        c.confirmar(futura, c.freelancers[0])
        with self.assertRaises(dom.Erro) as ctx:
            dom.marcar_presenca(db, c.empresa["id"], futura["id"],
                                c.freelancers[0]["id"], "presente")
        self.assertIn("abre no início", str(ctx.exception))

    def test_lembrete_de_lista_pendente_uma_vez_por_dia(self):
        c, db = self.c, self.db
        pendentes = dom.presencas_pendentes_empresa(db, c.empresa["id"])
        self.assertEqual([p["id"] for p in pendentes], [c.diaria["id"]])
        dom.presencas_pendentes_empresa(db, c.empresa["id"])
        avisos = [n for n in dom.notificacoes_do_usuario(db, c.empresa["id"])
                  if n["tipo"] == "presenca_pendente"]
        self.assertEqual(len(avisos), 1)
        for f in c.freelancers:
            dom.marcar_presenca(db, c.empresa["id"], c.diaria["id"],
                                f["id"], "presente")
        dom.fechar_lista_presenca(db, c.empresa["id"], c.diaria["id"])
        self.assertEqual(dom.presencas_pendentes_empresa(
            db, c.empresa["id"]), [])


class TestBloqueioFaltas(unittest.TestCase):
    def setUp(self):
        self.db = banco()
        self.c = Cenario(self.db, n_freelancers=1)
        self.free = self.c.freelancers[0]

    def faltar(self, vezes):
        for i in range(vezes):
            self.c.diaria_fechada(self.free, "ausente", dias_atras=i + 1)

    def test_tres_faltas_bloqueiam_sete_dias_em_todas_as_empresas(self):
        c, db = self.c, self.db
        self.faltar(2)
        resumo = dom.resumo_faltas(db, self.free["id"])
        self.assertEqual(resumo["faltas_ciclo"], 2)
        self.assertIsNone(resumo["bloqueio_atual"])
        self.faltar(1)
        resumo = dom.resumo_faltas(db, self.free["id"])
        self.assertEqual(resumo["faltas_total"], 3)
        self.assertEqual(resumo["faltas_ciclo"], 0)  # consumidas
        bloqueio = resumo["bloqueio_atual"]
        self.assertIsNotNone(bloqueio)
        self.assertEqual(bloqueio["dias"], 7)
        self.assertEqual(bloqueio["ciclo"], 1)
        # EU VOU barrado numa diária aberta de OUTRA empresa.
        outra = dom.cadastrar(db, "empresa", "Outra", "31999990009",
                              CPFS[7], "Betim", "senha123", 1)
        inicio = c.agora + timedelta(days=2)
        _, did = db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (outra["id"], "Garçom", "Garçom", inicio.strftime("%Y-%m-%d"),
             dom.fmt_dt(inicio), dom.fmt_dt(inicio + timedelta(hours=8)),
             15000, 2, "Betim", "", "",
             dom.fmt_dt(c.agora - timedelta(hours=2)),
             dom.fmt_dt(c.agora - timedelta(hours=1)), "ativa",
             dom.fmt_dt(c.agora), dom.fmt_dt(c.agora)))
        with self.assertRaises(dom.Erro) as ctx:
            dom.eu_vou(db, self.free["id"], did)
        self.assertIn("bloqueado por faltas", str(ctx.exception))
        # E a empresa não consegue confirmar quem já tinha interesse.
        db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,'interessado',?,?)",
            (did, self.free["id"], dom.fmt_dt(c.agora),
             dom.fmt_dt(c.agora)))
        interesse = db.query(
            "SELECT id FROM interesses WHERE diaria_id = ?", (did,))[0]
        with self.assertRaises(dom.Erro) as ctx:
            dom.confirmar(db, outra["id"], did, interesse["id"])
        self.assertIn("bloqueado por faltas", str(ctx.exception))
        # Aviso de bloqueio chegou.
        tipos = {n["tipo"] for n in dom.notificacoes_do_usuario(
            db, self.free["id"])}
        self.assertIn("bloqueio_faltas", tipos)

    def test_reincidencia_escala_e_bloqueio_vencido_libera(self):
        c, db = self.c, self.db
        self.faltar(3)
        primeiro = dom.bloqueio_vigente(db, self.free["id"])
        self.assertEqual(primeiro["dias"], 7)
        # Depois do vencimento, libera.
        depois = dom.parse_dt(primeiro["fim_em"]) + timedelta(minutes=1)
        self.assertIsNone(dom.bloqueio_vigente(db, self.free["id"], depois))
        dom.garantir_sem_bloqueio_falta(db, self.free["id"], depois)
        # Novo ciclo de 3 faltas = 14 dias; terceiro ciclo = 30.
        for ciclo, dias in ((2, 14), (3, 30)):
            db.execute("UPDATE bloqueios_falta SET fim_em = ? "
                       "WHERE freelancer_id = ?",
                       (dom.fmt_dt(c.agora - timedelta(days=1)),
                        self.free["id"]))
            self.faltar(3)
            bloqueio = dom.bloqueio_vigente(db, self.free["id"])
            self.assertEqual(bloqueio["ciclo"], ciclo)
            self.assertEqual(bloqueio["dias"], dias)
        resumo = dom.resumo_faltas(db, self.free["id"])
        self.assertEqual(resumo["faltas_total"], 9)
        self.assertEqual(resumo["bloqueios_total"], 3)
        self.assertEqual(resumo["proxima_duracao_dias"], 60)

    def test_desistencia_antes_do_inicio_nao_e_falta(self):
        c, db = self.c, self.db
        # Confirmado que desistiu antes: não entra na lista nem conta.
        diaria = c._publicar(c.agora - timedelta(hours=1), 1)
        c.confirmar(diaria, self.free)
        db.execute("UPDATE interesses SET status = 'desistiu' "
                   "WHERE diaria_id = ? AND freelancer_id = ?",
                   (diaria["id"], self.free["id"]))
        estado = dom.lista_presenca(db, c.empresa["id"], diaria["id"])
        self.assertEqual(estado["total_confirmados"], 0)
        with self.assertRaises(dom.Erro):
            dom.fechar_lista_presenca(db, c.empresa["id"], diaria["id"])
        resumo = dom.resumo_faltas(db, self.free["id"])
        self.assertEqual(resumo["faltas_total"], 0)

    def test_admin_desbloqueia_e_corrige_presenca(self):
        c, db = self.c, self.db
        self.faltar(3)
        bloqueio = dom.bloqueio_vigente(db, self.free["id"])
        dom.desbloquear_falta_admin(db, bloqueio["id"])
        self.assertIsNone(dom.bloqueio_vigente(db, self.free["id"]))
        # Faltas do ciclo não voltam a bloquear sozinhas.
        resumo = dom.resumo_faltas(db, self.free["id"])
        self.assertEqual(resumo["faltas_ciclo"], 0)
        self.assertEqual(resumo["faltas_total"], 3)
        # Correção pós-fechamento: ausente -> presente recalcula a conta.
        presenca = db.query(
            "SELECT p.id, p.diaria_id FROM presencas p "
            "WHERE p.freelancer_id = ? AND p.status = 'ausente' "
            "ORDER BY p.id LIMIT 1", (self.free["id"],))[0]
        dom.corrigir_presenca_admin(db, presenca["id"], "presente")
        estado = dom.lista_presenca(db, c.empresa["id"],
                                    presenca["diaria_id"])
        self.assertEqual(estado["total_centavos"], 15000)
        self.assertEqual(estado["presentes"], 1)
        auditoria = db.query(
            "SELECT acao FROM auditoria WHERE ator = 'admin'")
        acoes = {a["acao"] for a in auditoria}
        self.assertIn("desbloquear_faltas", acoes)
        self.assertIn("corrigir_presenca", acoes)

    def test_dashboard_conta_presenca_bloqueio_e_pagamento(self):
        c, db = self.c, self.db
        self.faltar(3)
        c.diaria_fechada(self.free, "presente", dias_atras=5)
        dados = dom.dashboard_admin(db, 30)
        k = dados["kpis"]
        self.assertEqual(k["presencas"], 1)
        self.assertEqual(k["ausencias"], 3)
        self.assertEqual(k["taxa_comparecimento"], 25.0)
        self.assertEqual(k["bloqueados_falta_agora"], 1)
        self.assertEqual(k["listas_fechadas"], 4)
        self.assertEqual(k["valor_a_pagar_centavos"], 15000)
        self.assertEqual(k["valor_pago_centavos"], 0)
        tipos = {a["tipo"] for a in dados["atividades"]}
        self.assertIn("presenca", tipos)
        self.assertIn("bloqueio", tipos)


class TestIntroEPresencaHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App(db=LocalDB(":memory:"), configurado=False)

    def requisitar(self, metodo, caminho, form=None, cookies=None):
        return self.app.tratar(metodo, caminho, {}, form or {},
                               cookies or {})

    def test_intro_cinematografica_rapida_com_cta_e_reduced_motion(self):
        status, _, corpo, _ = self.requisitar("GET", "/")
        html = corpo.decode()
        self.assertEqual(status, 200)
        # Estágios, promessa, 3 passos, selos e CTA na primeira tela.
        self.assertIn('data-intro', html)
        self.assertIn("Prioritários primeiro", html)
        self.assertIn("EU VOU", html)
        self.assertIn("/cadastro?tipo=empresa", html)
        self.assertIn("/cadastro?tipo=freelancer", html)
        self.assertIn("/login", html)
        self.assertIn("CPF validado", html)
        self.assertIn("data-revelar", html)
        # Leve: landing enxuta, sem biblioteca externa.
        self.assertLess(len(corpo), 20000)
        self.assertNotIn("gsap", html.lower())
        self.assertNotIn("three", html.lower())
        # Reduced motion respeitado no CSS e no JS servidos.
        _, _, css, _ = self.requisitar("GET", "/static/style.css")
        self.assertIn("prefers-reduced-motion", css.decode())
        _, _, js, _ = self.requisitar("GET", "/static/app.js")
        self.assertIn("prefers-reduced-motion", js.decode())
        self.assertIn("IntersectionObserver", js.decode())
        # HEAD da landing: mesmo status, sem efeito.
        status_head, _, _, _ = self.requisitar("HEAD", "/")
        self.assertEqual(status_head, 200)

    def test_fluxo_presenca_ponta_a_ponta_http(self):
        app = self.app
        db = app.db
        c = Cenario(db, n_freelancers=2)
        token = dom.criar_sessao(db, c.empresa["id"], "empresa")
        cookies = {"sessao": token}
        # CSRF da página da lista.
        status, _, corpo, _ = self.requisitar(
            "GET", f"/empresa/diarias/{c.diaria['id']}/presenca",
            cookies=cookies)
        html = corpo.decode()
        self.assertEqual(status, 200)
        self.assertIn("Lista de presença", html)
        csrf = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
        # Fechar sem marcar todos: 400 com o que falta.
        status, _, corpo, _ = self.requisitar(
            "POST", f"/empresa/diarias/{c.diaria['id']}/presenca/fechar",
            {"csrf": csrf}, cookies)
        self.assertEqual(status, 400)
        self.assertIn("faltam marcar", corpo.decode())
        for f, marca in zip(c.freelancers, ("presente", "ausente")):
            status, _, _, _ = self.requisitar(
                "POST", f"/empresa/diarias/{c.diaria['id']}/presenca/marcar",
                {"csrf": csrf, "freelancer_id": str(f["id"]),
                 "status": marca}, cookies)
            self.assertEqual(status, 303)
        status, _, _, _ = self.requisitar(
            "POST", f"/empresa/diarias/{c.diaria['id']}/presenca/fechar",
            {"csrf": csrf}, cookies)
        self.assertEqual(status, 303)
        status, _, corpo, _ = self.requisitar(
            "GET", "/empresa/financeiro", cookies=cookies)
        self.assertIn("R$ 150,00", corpo.decode())
        # Freelancer presente vê a receber e confirma após o pagamento.
        token_free = dom.criar_sessao(db, c.freelancers[0]["id"],
                                      "freelancer")
        status, _, corpo, _ = self.requisitar(
            "GET", "/minhas-diarias", cookies={"sessao": token_free})
        self.assertIn("a receber", corpo.decode())
        dom.marcar_pago(db, c.empresa["id"], c.diaria["id"])
        status, _, corpo, _ = self.requisitar(
            "GET", "/minhas-diarias", cookies={"sessao": token_free})
        html = corpo.decode()
        self.assertIn("Confirmar recebimento", html)
        csrf_free = re.search(r'name="csrf" content="([^"]+)"', html).group(1)
        status, _, _, _ = self.requisitar(
            "POST", f"/diarias/{c.diaria['id']}/recebimento",
            {"csrf": csrf_free}, {"sessao": token_free})
        self.assertEqual(status, 303)


if __name__ == "__main__":
    unittest.main()
