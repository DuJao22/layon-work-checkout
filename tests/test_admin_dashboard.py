"""Dashboard administrativa dinâmica: KPIs reais, presença, funil,
série por dia, endpoint JSON protegido e gestão antiga intacta."""
import json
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

CPFS = ["52998224725", "39053344705", "14538206717",
        "11144477735", "93541134780"]


class BancoContando(LocalDB):
    consultas = 0

    def query(self, sql, params=()):
        self.consultas += 1
        return super().query(sql, params)


def banco_temporario():
    db = BancoContando(tempfile.mktemp(suffix=".db"))
    inicializar(db)
    return db


def cenario(db):
    """2 empresas, 3 freelancers, 4 diárias com funil conhecido."""
    momento = dom.agora()
    emp1 = dom.cadastrar(db, "empresa", "Bar do Zé", "31999990001",
                         CPFS[0], "Contagem", "senha123", 1)
    emp2 = dom.cadastrar(db, "empresa", "Restaurante Sabor", "31999990002",
                         CPFS[1], "Belo Horizonte", "senha123", 1)
    ana = dom.cadastrar(db, "freelancer", "Ana Silva", "31999990003",
                        CPFS[2], "Contagem", "senha123", 1, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
    beto = dom.cadastrar(db, "freelancer", "Beto Lima", "31999990004",
                         CPFS[3], "Contagem", "senha123", 1, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
    cris = dom.cadastrar(db, "freelancer", "Cris Reis", "31999990005",
                         CPFS[4], "Betim", "senha123", 1, chave_pix="freelancer.teste@exemplo.com", chave_pix_tipo="email", declaracao_pix=1)
    # Cadastros: emp1/ana/beto hoje, emp2 há 20 dias, cris há 40 dias.
    for usuario, dias in ((emp1, 0), (ana, 0), (beto, 0), (emp2, 20),
                          (cris, 40)):
        db.execute("UPDATE usuarios SET criado_em = ? WHERE id = ?",
                   (dom.fmt_dt(momento - timedelta(days=dias)), usuario["id"]))

    def diaria(empresa, funcao, categoria, cidade, inicio, vagas, valor,
               status="ativa", criado_dias=0):
        _, did = db.execute(
            "INSERT INTO diarias (empresa_id, funcao, categoria, data, "
            "inicio, termino, valor_centavos, vagas, cidade, local, "
            "descricao, libera_prioritarios_em, libera_geral_em, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (empresa["id"], funcao, categoria,
             inicio.strftime("%Y-%m-%d"), dom.fmt_dt(inicio),
             dom.fmt_dt(inicio + timedelta(hours=8)), valor, vagas, cidade,
             "", "", dom.fmt_dt(inicio - timedelta(days=2)),
             dom.fmt_dt(inicio - timedelta(days=1)), status,
             dom.fmt_dt(momento - timedelta(days=criado_dias)),
             dom.fmt_dt(momento - timedelta(days=criado_dias))))
        return did

    def interesse(did, freelancer, status, criado_dias=0, atualizado_dias=0):
        db.execute(
            "INSERT INTO interesses (diaria_id, freelancer_id, status, "
            "criado_em, atualizado_em) VALUES (?,?,?,?,?)",
            (did, freelancer["id"], status,
             dom.fmt_dt(momento - timedelta(days=criado_dias)),
             dom.fmt_dt(momento - timedelta(days=atualizado_dias))))

    # d1 concluída e preenchida (2/2 confirmados + 1 interessado)
    d1 = diaria(emp1, "Garçom", "Garçom", "Contagem",
                momento - timedelta(days=1), 2, 15000)
    interesse(d1, ana, "confirmado", 2, 2)
    interesse(d1, beto, "confirmado", 2, 2)
    interesse(d1, cris, "interessado", 2, 2)
    # d2 aberta (1/3 confirmado + 1 interessado)
    d2 = diaria(emp2, "Cozinheiro", "Cozinha", "Belo Horizonte",
                momento + timedelta(days=2), 3, 10000)
    interesse(d2, ana, "confirmado")
    interesse(d2, beto, "interessado")
    # d3 lotada (1/1), ainda não começou
    d3 = diaria(emp1, "Churrasqueiro", "Churrasqueiro", "Contagem",
                momento + timedelta(days=3), 1, 20000)
    interesse(d3, cris, "confirmado")
    # d4 cancelada: não conta vaga ofertada nem aberta
    diaria(emp2, "Limpeza", "Limpeza", "Betim",
           momento + timedelta(days=4), 5, 8000, status="cancelada")

    # Avaliações: média visível 4,0 (5 e 3); a de 1 está oculta.
    for avaliador, avaliado, estrelas, oculta in (
            (ana, emp1, 5, 0), (emp1, ana, 3, 0), (beto, emp1, 1, 1)):
        db.execute(
            "INSERT INTO avaliacoes (diaria_id, avaliador_id, avaliado_id, "
            "estrelas, comentario, oculta, criado_em, atualizado_em) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (d1, avaliador["id"], avaliado["id"], estrelas, "", oculta,
             dom.fmt_dt(momento), dom.fmt_dt(momento)))

    # Notificações e push para a saúde do sistema.
    for i, lida in enumerate((0, 0, 1)):
        dom.notificar(db, emp1["id"], "teste", f"Aviso {i}")
        if lida:
            db.execute("UPDATE notificacoes SET lida = 1 "
                       "WHERE titulo = ?", (f"Aviso {i}",))
    dom.salvar_assinatura_push(db, ana["id"], "https://push.exemplo/1")
    dom.salvar_assinatura_push(db, beto["id"], "https://push.exemplo/2")

    # Presença: emp1, ana e admin recentes; beto há 1h (fora da janela);
    # cris com sessão expirada não conta, mesmo com atividade recente.
    def sessao(usuario_id, papel, atividade_min, expira_dias=30):
        token = dom.criar_sessao(db, usuario_id, papel)
        db.execute(
            "UPDATE sessoes SET ultima_atividade_em = ?, expira_em = ? "
            "WHERE token = ?",
            (dom.fmt_dt(momento - timedelta(minutes=atividade_min)),
             dom.fmt_dt(momento + timedelta(days=expira_dias)), token))
        return token

    tokens = {
        "emp1": sessao(emp1["id"], "empresa", 5),
        "ana": sessao(ana["id"], "freelancer", 2),
        "beto": sessao(beto["id"], "freelancer", 60),
        "cris": sessao(cris["id"], "freelancer", 1, expira_dias=-1),
        "admin": sessao(None, "admin", 0),
    }
    return momento, emp1, emp2, ana, beto, cris, (d1, d2, d3), tokens


class TestDashboardDominio(unittest.TestCase):
    def setUp(self):
        self.db = banco_temporario()
        (self.momento, self.emp1, self.emp2, self.ana, self.beto,
         self.cris, self.diarias, self.tokens) = cenario(self.db)
        self.db.consultas = 0
        self.dados = dom.dashboard_admin(self.db, 14, momento=self.momento)

    def test_kpis_reais(self):
        k = self.dados["kpis"]
        self.assertEqual((k["empresas"], k["freelancers"]), (2, 3))
        self.assertEqual(k["diarias_total"], 4)
        self.assertEqual(k["diarias_abertas"], 1)       # só a d2
        self.assertEqual(k["vagas_ofertadas"], 6)       # 2+3+1, sem cancelada
        self.assertEqual(k["eu_vou_total"], 6)
        self.assertEqual(k["aguardando"], 2)
        self.assertEqual(k["confirmados"], 4)           # mão de obra
        self.assertEqual(k["diarias_concluidas"], 1)
        self.assertEqual(k["taxa_preenchimento"], 66.7)
        self.assertEqual(k["valor_confirmadas_centavos"], 60000)
        self.assertEqual(k["valor_concluidas_centavos"], 30000)
        self.assertEqual((k["avaliacao_media"], k["avaliacoes_qtd"],
                          k["avaliacoes_ocultas"]), (4.0, 2, 1))

    def test_online_janela_15_min(self):
        k = self.dados["kpis"]
        self.assertEqual(k["online_empresas"], 1)
        self.assertEqual(k["online_freelancers"], 1)  # beto fora, cris expirada
        self.assertEqual(k["online_admin"], 1)
        self.assertEqual(k["online_total"], 3)
        self.assertEqual(self.dados["janela_online_min"], 15)

    def test_funil_e_periodo(self):
        funil = {e["etapa"]: (e["qtd"], e["pct"])
                 for e in self.dados["funil"]}
        self.assertEqual(funil["Publicadas"], (4, 100.0))
        self.assertEqual(funil["Com interessados"], (3, 75.0))
        self.assertEqual(funil["Preenchidas"], (2, 50.0))
        self.assertEqual(funil["Concluídas"], (1, 25.0))
        per = self.dados["periodo"]
        self.assertEqual(per["cad_empresas"], 1)       # emp1 hoje
        self.assertEqual(per["variacoes"]["cad_empresas"], 0.0)  # emp2 antes
        self.assertEqual(per["cad_freelancers"], 2)
        self.assertIsNone(per["variacoes"]["cad_freelancers"])   # sem base

    def test_serie_recortes_rankings_timeline_saude(self):
        serie = self.dados["serie"]
        self.assertEqual(len(serie), 14)
        hoje = serie[-1]
        self.assertEqual((hoje["empresas"], hoje["freelancers"]), (1, 2))
        self.assertEqual(hoje["diarias"], 4)
        self.assertEqual(hoje["eu_vou"], 3)       # d2 x2 + d3
        self.assertEqual(hoje["confirmados"], 2)  # ana d2 + cris d3
        categorias = {r["rotulo"]: r["diarias"]
                      for r in self.dados["recortes"]["categoria"]}
        self.assertEqual(categorias["Garçom"], 1)
        self.assertNotIn("Limpeza", categorias)   # cancelada fora
        cidades = {r["rotulo"]: r["diarias"]
                   for r in self.dados["recortes"]["cidade"]}
        self.assertEqual(cidades["Contagem"], 2)
        empresas = self.dados["rankings"]["empresas"]
        self.assertEqual(empresas[0]["nome"], "Bar do Zé")
        self.assertEqual(empresas[0]["confirmados"], 3)
        freelancers = self.dados["rankings"]["freelancers"]
        self.assertEqual(freelancers[0]["nome"], "Ana Silva")
        self.assertEqual(freelancers[0]["confirmados"], 2)
        tipos = {a["tipo"] for a in self.dados["atividades"]}
        self.assertTrue({"cadastro", "diaria", "eu_vou", "confirmacao",
                         "avaliacao"} <= tipos)
        saude = self.dados["saude"]
        self.assertEqual(saude["notificacoes_total"], 3)
        self.assertEqual(saude["notificacoes_nao_lidas"], 2)
        self.assertEqual(saude["push_assinaturas"], 2)

    def test_dashboard_em_cinco_consultas(self):
        self.assertEqual(self.db.consultas, 5)

    def test_banco_vazio_zero_e_zero(self):
        db = banco_temporario()
        dados = dom.dashboard_admin(db, 30)
        self.assertEqual(dados["kpis"]["empresas"], 0)
        self.assertIsNone(dados["kpis"]["avaliacao_media"])
        self.assertEqual(len(dados["serie"]), 30)
        self.assertEqual(dados["funil"][0]["pct"], 0.0)


class TestDashboardHttp(unittest.TestCase):
    def setUp(self):
        self.db = banco_temporario()
        (self.momento, self.emp1, self.emp2, self.ana, self.beto,
         self.cris, self.diarias, self.tokens) = cenario(self.db)
        self.app = App(db=self.db, configurado=False)

    def _login_admin(self):
        status, _, _, headers = self.app.tratar(
            "POST", "/admin/login", {},
            {"usuario": "admin-teste", "senha": "senha-teste-admin"}, {})
        self.assertEqual(status, 303)
        cookie = dict(headers)["Set-Cookie"]
        return cookie.split(";")[0].split("=", 1)[1]

    def test_sem_login_redireciona_e_json_401(self):
        status, _, _, headers = self.app.tratar("GET", "/admin", {}, {}, {})
        self.assertEqual(status, 303)
        self.assertEqual(dict(headers)["Location"], "/login")
        status, _, corpo, _ = self.app.tratar(
            "GET", "/admin/api/dashboard", {}, {}, {})
        self.assertEqual(status, 401)
        # Freelancer logado também não vê a dashboard.
        status, _, _, _ = self.app.tratar(
            "GET", "/admin/api/dashboard", {}, {},
            {"sessao": self.tokens["ana"]})
        self.assertEqual(status, 401)

    def test_pagina_e_json_do_admin(self):
        token = self._login_admin()
        status, _, corpo, _ = self.app.tratar(
            "GET", "/admin", {"periodo": ["14"]}, {}, {"sessao": token})
        html = corpo.decode()
        self.assertEqual(status, 200)
        for trecho in ("Administração geral", "Online agora",
                       "Mão de obra conseguida", "Funil da operação",
                       "Últimas atividades", "Saúde do sistema",
                       "data-dashboard", "dash-grafico",
                       "últimos 15 minutos"):
            self.assertIn(trecho, html)
        # Telefone e CPF nunca completos na tela do admin.
        self.assertNotIn("31999990003", html)
        self.assertNotIn(CPFS[2], html)
        self.assertIn(dom.mascarar_cpf(CPFS[2]), html)

        status, _, corpo, headers = self.app.tratar(
            "GET", "/admin/api/dashboard", {"periodo": ["14"]}, {},
            {"sessao": token})
        self.assertEqual(status, 200)
        self.assertEqual(dict(headers)["Cache-Control"], "no-store")
        dados = json.loads(corpo)
        self.assertEqual(dados["periodo_dias"], 14)
        self.assertEqual(dados["kpis"]["confirmados"], 4)
        self.assertEqual(dados["saude"]["banco"], "sqlite3-local")

    def test_gestao_antiga_intacta(self):
        token = self._login_admin()
        _, _, corpo, _ = self.app.tratar(
            "GET", "/admin", {}, {}, {"sessao": token})
        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"',
                         corpo.decode()).group(1)
        # Bloquear usuário
        status, _, _, _ = self.app.tratar(
            "POST", f"/admin/usuarios/{self.beto['id']}/bloquear", {},
            {"csrf": csrf}, {"sessao": token})
        self.assertEqual(status, 303)
        self.assertEqual(dom.buscar_usuario(self.db, self.beto["id"])
                         ["bloqueado"], 1)
        # Nova categoria + desativar
        self.app.tratar("POST", "/admin/categorias", {},
                        {"csrf": csrf, "nome": "Segurança"},
                        {"sessao": token})
        cat = self.db.query("SELECT * FROM categorias WHERE nome='Segurança'")[0]
        self.assertEqual(cat["ativa"], 1)
        self.app.tratar("POST", f"/admin/categorias/{cat['id']}/desativar",
                        {}, {"csrf": csrf}, {"sessao": token})
        self.assertEqual(self.db.query(
            "SELECT ativa FROM categorias WHERE id = ?", (cat["id"],)
        )[0]["ativa"], 0)
        # Ocultar avaliação
        avaliacao = self.db.query(
            "SELECT id FROM avaliacoes WHERE oculta = 0 LIMIT 1")[0]
        self.app.tratar(
            "POST", f"/admin/avaliacoes/{avaliacao['id']}/ocultar", {},
            {"csrf": csrf}, {"sessao": token})
        self.assertEqual(self.db.query(
            "SELECT oculta FROM avaliacoes WHERE id = ?",
            (avaliacao["id"],))[0]["oculta"], 1)

    def test_head_nao_carimba_atividade(self):
        token = self.tokens["admin"]
        antiga = dom.fmt_dt(dom.agora() - timedelta(hours=2))
        self.db.execute(
            "UPDATE sessoes SET ultima_atividade_em = ? WHERE token = ?",
            (antiga, token))
        status, _, _, _ = self.app.tratar(
            "HEAD", "/admin", {}, {}, {"sessao": token})
        self.assertEqual(status, 200)
        depois = self.db.query(
            "SELECT ultima_atividade_em FROM sessoes WHERE token = ?",
            (token,))[0]["ultima_atividade_em"]
        self.assertEqual(depois, antiga)  # HEAD sem efeito
        self.app.tratar("GET", "/admin", {}, {}, {"sessao": token})
        depois = self.db.query(
            "SELECT ultima_atividade_em FROM sessoes WHERE token = ?",
            (token,))[0]["ultima_atividade_em"]
        self.assertGreater(depois, antiga)  # GET de verdade carimba

    def test_migracao_sessoes_antiga(self):
        db = LocalDB(tempfile.mktemp(suffix=".db"))
        db.execute("CREATE TABLE sessoes (token TEXT PRIMARY KEY, "
                   "usuario_id INTEGER, papel TEXT NOT NULL, "
                   "criado_em TEXT NOT NULL, expira_em TEXT NOT NULL)")
        db.execute("INSERT INTO sessoes VALUES ('tok', NULL, 'admin', "
                   "'2026-12-01T00:00:00', '2027-01-01T00:00:00')")
        inicializar(db)
        inicializar(db)  # idempotente
        colunas = [l["name"] for l in db.query("PRAGMA table_info(sessoes)")]
        self.assertIn("ultima_atividade_em", colunas)
        self.assertEqual(len(db.query("SELECT token FROM sessoes")), 1)


class TestLoginAdminTelaPrincipal(unittest.TestCase):
    """Admin geral entra pela tela de login principal (2026-12-22):
    mesmas credenciais de ambiente, sessão admin separada, dashboard."""

    def setUp(self):
        self.db = LocalDB(":memory:")
        inicializar(self.db)
        self.app = App(db=self.db, configurado=True)
        self.ana = dom.cadastrar(
            self.db, "freelancer", "Ana Silva", "31999990003", CPFS[2],
            "Contagem", "senha123", 1,
            chave_pix="freelancer.teste@exemplo.com",
            chave_pix_tipo="email", declaracao_pix=1)

    def _login(self, telefone, senha):
        return self.app.tratar("POST", "/login", {},
                               {"telefone": telefone, "senha": senha}, {})

    def _cookie(self, headers):
        for nome, valor in headers:
            if nome == "Set-Cookie" and valor.startswith("sessao="):
                return valor.split(";")[0].split("=", 1)[1]
        return ""

    def test_admin_loga_pela_tela_principal_e_cai_no_dashboard(self):
        status, _, _, headers = self._login("admin-teste",
                                            "senha-teste-admin")
        self.assertEqual(status, 303)
        self.assertIn(("Location", "/admin"), headers)
        token = self._cookie(headers)
        usuario, papel = dom.sessao_usuario(self.db, token)
        self.assertEqual((usuario, papel), (None, "admin"))
        status, _, corpo, _ = self.app.tratar(
            "GET", "/admin", {}, {}, {"sessao": token})
        self.assertEqual(status, 200)
        self.assertIn("Administração".encode(), corpo)

    def test_senha_errada_nao_entra_e_nao_vaza_admin(self):
        for telefone, senha in (("admin-teste", "errada"),
                                ("outro", "senha-teste-admin")):
            status, _, corpo, headers = self._login(telefone, senha)
            self.assertEqual(status, 400)
            self.assertIn("telefone ou senha incorretos".encode(), corpo)
            self.assertNotIn("admin", corpo.decode().lower()
                             .replace("layon work", ""))
            self.assertFalse(self._cookie(headers))

    def test_usuario_comum_segue_normal_e_admin_login_antigo_vive(self):
        status, _, _, headers = self._login("31999990003", "senha123")
        self.assertEqual(status, 303)
        self.assertIn(("Location", "/freelancer"), headers)
        status, _, _, headers = self.app.tratar(
            "POST", "/admin/login", {},
            {"usuario": "admin-teste", "senha": "senha-teste-admin"}, {})
        self.assertEqual(status, 303)
        self.assertIn(("Location", "/admin"), headers)


if __name__ == "__main__":
    unittest.main()
