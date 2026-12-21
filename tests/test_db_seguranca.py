"""Testes de segurança da configuração do Turso.

Regressão do primeiro deploy real: TURSO_URL e TURSO_TOKEN colados trocados
fizeram a exceção do urllib imprimir o token nos logs. Estes testes provam
que nenhum erro ecoa URL, token ou senha.
"""
import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from layonwork import db as dbmod  # noqa: E402
from layonwork.db import DBError, TursoDB, abrir_banco, validar_turso_url  # noqa: E402

TOKEN_FALSO = "eyJhbGciOiJFZERTQSJ9.token-de-teste-nao-e-real.assinatura-falsa"
SENHA_FALSA = "senha-admin-de-teste-nao-real"
URL_VALIDA = "libsql://layon-work-exemplo.aws-sa-east-1.turso.io"


class TestValidacaoURL(unittest.TestCase):
    def test_url_libsql_valida_aceita(self):
        self.assertEqual(
            validar_turso_url(URL_VALIDA),
            "https://layon-work-exemplo.aws-sa-east-1.turso.io")
        db = TursoDB(URL_VALIDA, TOKEN_FALSO)
        self.assertEqual(db.base,
                         "https://layon-work-exemplo.aws-sa-east-1.turso.io")

    def test_url_https_valida_aceita(self):
        self.assertEqual(validar_turso_url("https://exemplo.turso.io/"),
                         "https://exemplo.turso.io")

    def test_token_no_lugar_da_url_erro_sem_ecoar(self):
        with self.assertRaises(DBError) as ctx:
            TursoDB(TOKEN_FALSO, URL_VALIDA)
        self.assertNotIn(TOKEN_FALSO, str(ctx.exception))
        self.assertNotIn(URL_VALIDA, str(ctx.exception))
        self.assertIn("TURSO_URL inválida", str(ctx.exception))

    def test_url_no_lugar_do_token_erro_sem_ecoar(self):
        with self.assertRaises(DBError) as ctx:
            TursoDB(URL_VALIDA, URL_VALIDA)
        self.assertNotIn(URL_VALIDA, str(ctx.exception))
        self.assertIn("TURSO_TOKEN inválido", str(ctx.exception))

    def test_formatos_invalidos_rejeitados_sem_ecoar(self):
        for valor in ("http://exemplo.turso.io",
                      "ftp://exemplo.turso.io",
                      "exemplo.turso.io",
                      "libsql://",
                      "https://usuario:segredo@exemplo.turso.io",
                      "https://exemplo.turso.io/caminho",
                      "https://exemplo.turso.io?x=1",
                      "libsql://exemplo .turso.io",
                      ""):
            with self.assertRaises(DBError, msg=valor) as ctx:
                validar_turso_url(valor)
            # "libsql://" sozinho aparece como exemplo genérico na mensagem;
            # o que não pode vazar é o valor concreto recebido.
            if valor and valor != "libsql://":
                self.assertNotIn(valor, str(ctx.exception))


class TestAbrirBanco(unittest.TestCase):
    def _env(self, **kw):
        base = {"TURSO_URL": "", "TURSO_TOKEN": "",
                "ADMIN_USUARIO": "admin-teste", "ADMIN_SENHA": SENHA_FALSA}
        base.update(kw)
        return mock.patch.dict(os.environ, base)

    def test_variaveis_trocadas_falha_sem_vazar(self):
        with self._env(TURSO_URL=TOKEN_FALSO, TURSO_TOKEN=URL_VALIDA):
            with self.assertRaises(DBError) as ctx:
                abrir_banco()
        self.assertNotIn(TOKEN_FALSO, str(ctx.exception))
        self.assertNotIn(URL_VALIDA, str(ctx.exception))
        self.assertNotIn(SENHA_FALSA, str(ctx.exception))

    def test_so_url_presente_falha_sem_cair_para_local(self):
        with self._env(TURSO_URL=URL_VALIDA):
            with self.assertRaises(DBError) as ctx:
                abrir_banco()
        self.assertNotIn(URL_VALIDA, str(ctx.exception))

    def test_so_token_presente_falha_sem_vazar(self):
        with self._env(TURSO_TOKEN=TOKEN_FALSO):
            with self.assertRaises(DBError) as ctx:
                abrir_banco()
        self.assertNotIn(TOKEN_FALSO, str(ctx.exception))

    def test_config_valida_abre_turso(self):
        with self._env(TURSO_URL=URL_VALIDA, TURSO_TOKEN=TOKEN_FALSO):
            db, configurado = abrir_banco()
        self.assertEqual(db.nome, "turso")
        self.assertTrue(configurado)


class TestErrosDeRedeSemVazar(unittest.TestCase):
    def setUp(self):
        self.db = TursoDB(URL_VALIDA, TOKEN_FALSO)

    def _assert_sem_segredos(self, texto):
        self.assertNotIn(TOKEN_FALSO, texto)
        self.assertNotIn(SENHA_FALSA, texto)
        self.assertNotIn(URL_VALIDA, texto)
        self.assertNotIn("layon-work-exemplo", texto)

    def test_excecao_de_rede_com_segredo_nao_vaza(self):
        erro = Exception(f"falha em {URL_VALIDA} token={TOKEN_FALSO} "
                         f"senha={SENHA_FALSA}")
        with mock.patch.object(dbmod.urllib.request, "urlopen",
                               side_effect=erro):
            with self.assertRaises(DBError) as ctx:
                self.db.query("SELECT 1")
        self._assert_sem_segredos(str(ctx.exception))
        # Cadeia cortada: traceback não imprime a exceção original.
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_http_error_so_codigo_sem_url(self):
        erro = urllib.error.HTTPError(
            URL_VALIDA + "/v2/pipeline", 401, "Unauthorized", {}, None)
        with mock.patch.object(dbmod.urllib.request, "urlopen",
                               side_effect=erro):
            with self.assertRaises(DBError) as ctx:
                self.db.query("SELECT 1")
        self._assert_sem_segredos(str(ctx.exception))
        self.assertIn("401", str(ctx.exception))
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_erro_do_servidor_nao_ecoado(self):
        corpo = json.dumps({"results": [
            {"type": "error",
             "error": {"message": f"token {TOKEN_FALSO} senha {SENHA_FALSA}"}},
            {"type": "ok", "response": {"type": "close"}},
        ]}).encode()
        resp = io.BytesIO(corpo)
        resp.__enter__ = lambda s: s
        resp.__exit__ = lambda s, *a: False
        with mock.patch.object(dbmod.urllib.request, "urlopen",
                               return_value=resp):
            with self.assertRaises(DBError) as ctx:
                self.db.query("SELECT 1")
        self._assert_sem_segredos(str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
