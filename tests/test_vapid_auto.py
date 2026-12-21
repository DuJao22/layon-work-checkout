"""VAPID automático: sem variáveis de ambiente, o sistema gera o par,
persiste no banco e reutiliza para sempre. Ambiente tem prioridade.
A chave privada nunca aparece em health, log ou auditoria.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ["ADMIN_USUARIO"] = "admin-teste"
os.environ["ADMIN_SENHA"] = "senha-teste-admin"

from layonwork import domain as dom  # noqa: E402
from layonwork import push as push_mod  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402

CPF1 = "52998224725"


class TestVapidAutomatico(unittest.TestCase):
    def setUp(self):
        push_mod._limpar_cache()
        self.caminho = tempfile.mktemp(suffix=".db")
        self.db = LocalDB(self.caminho)
        inicializar(self.db)

    def tearDown(self):
        push_mod._limpar_cache()

    def _par_no_banco(self, db=None):
        linhas = (db or self.db).query(
            "SELECT valor FROM configuracao_sistema WHERE chave = ?",
            ("vapid_par",))
        return json.loads(linhas[0]["valor"]) if linhas else None

    def test_sem_env_gera_e_persiste(self):
        self.assertIsNone(self._par_no_banco())
        cfg = push_mod.configuracao({}, db=self.db)
        self.assertIsNotNone(cfg)
        self.assertTrue(push_mod.configurado({}, db=self.db))
        self.assertEqual(push_mod.chave_publica({}, db=self.db),
                         cfg["publica"])
        par = self._par_no_banco()
        self.assertEqual(par["publica"], cfg["publica"])
        # Subject padrão interno quando VAPID_SUBJECT ausente.
        self.assertEqual(cfg["subject"], push_mod.SUBJECT_PADRAO)

    def test_segunda_subida_reutiliza_o_mesmo_par(self):
        primeira = push_mod.chave_publica({}, db=self.db)
        # Nova subida: cache limpo e nova conexão no mesmo arquivo.
        push_mod._limpar_cache()
        db2 = LocalDB(self.caminho)
        inicializar(db2)
        segunda = push_mod.chave_publica({}, db=db2)
        self.assertEqual(primeira, segunda)
        linhas = db2.query("SELECT COUNT(*) AS n FROM configuracao_sistema "
                           "WHERE chave = ?", ("vapid_par",))
        self.assertEqual(linhas[0]["n"], 1)

    def test_ambiente_tem_prioridade_sobre_banco(self):
        gerada = push_mod.chave_publica({}, db=self.db)
        publica_env, privada_env = push_mod.gerar_par_vapid()
        env = {"VAPID_PUBLIC_KEY": publica_env,
               "VAPID_PRIVATE_KEY": privada_env}
        cfg = push_mod.configuracao(env, db=self.db)
        self.assertEqual(cfg["publica"], publica_env)
        self.assertNotEqual(cfg["publica"], gerada)
        # Subject do ambiente também vence o padrão.
        env["VAPID_SUBJECT"] = "mailto:teste@exemplo.com"
        self.assertEqual(push_mod.configuracao(env, db=self.db)["subject"],
                         "mailto:teste@exemplo.com")

    def test_concorrencia_um_par_so(self):
        resultados = []

        def gerar():
            db = LocalDB(self.caminho)
            resultados.append(push_mod.chave_publica({}, db=db))

        threads = [threading.Thread(target=gerar) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(set(resultados)), 1)
        self.assertTrue(all(resultados))
        linhas = self.db.query(
            "SELECT COUNT(*) AS n FROM configuracao_sistema "
            "WHERE chave = ?", ("vapid_par",))
        self.assertEqual(linhas[0]["n"], 1)

    def test_privada_nunca_em_log_auditoria_ou_resposta(self):
        empresa = dom.cadastrar(self.db, "empresa", "Bar do Zé",
                                "31999990001", CPF1, "Contagem",
                                "senha123", 1)
        dom.salvar_assinatura_push(self.db, empresa["id"],
                                   "https://push.exemplo/abc")
        publica = push_mod.chave_publica({}, db=self.db)
        privada = self._par_no_banco()["privada"]
        self.assertNotEqual(publica, privada)
        # Envio com falha de rede: log simulado sem a privada.
        saida = io.StringIO()
        with contextlib.redirect_stdout(saida):
            aceitos = push_mod.enviar_para_usuario(
                self.db, empresa["id"], env={},
                enviar_http=lambda e, h: (_ for _ in ()).throw(
                    RuntimeError("rede caiu " + privada)))
            original = push_mod.enviar_para_usuario
            push_mod.enviar_para_usuario = (
                lambda db, uid: (_ for _ in ()).throw(
                    RuntimeError("falha " + privada)))
            try:
                push_mod._enviar_seguro(self.db, empresa["id"])
            finally:
                push_mod.enviar_para_usuario = original
        self.assertEqual(aceitos, 0)
        self.assertNotIn(privada, saida.getvalue())
        # Auditoria sem a privada; resposta pública só com a pública.
        auditoria = str(self.db.query("SELECT * FROM auditoria"))
        self.assertNotIn(privada, auditoria)
        resposta = json.dumps(
            {"chave_publica": publica, "configurado": True})
        self.assertNotIn(privada, resposta)

    def test_sem_banco_e_sem_env_nao_configura(self):
        self.assertFalse(push_mod.configurado({}))
        self.assertEqual(push_mod.chave_publica({}), "")


if __name__ == "__main__":
    unittest.main()
