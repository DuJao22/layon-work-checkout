"""Pool keep-alive do Turso: reuso ENTRE threads, teto, reciclagem,
purga, retry seguro e lote de leituras num roundtrip só.

O servidor é ThreadingHTTPServer (thread nova por requisição): guardar
a conexão em threading.local() nunca reaproveitava entre cliques. Estes
testes provam o reuso a partir de threads diferentes, que é o caso real.
"""
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from layonwork.db import DBError, TursoDB  # noqa: E402

URL = "libsql://exemplo.aws-sa-east-1.turso.io"
TOKEN = "token-de-teste-nao-real"


def _corpo_ok(qtd_execute):
    return json.dumps({"results": [
        {"type": "ok", "response": {"type": "execute", "result": {
            "cols": [{"name": "ok"}], "rows": [[{"type": "integer",
                                                  "value": "1"}]],
            "affected_row_count": 0, "last_insert_rowid": None}}}
        for _ in range(qtd_execute)
    ] + [{"type": "ok", "response": {"type": "close"}}]}).encode()


class _Resp:
    status = 200

    def __init__(self, corpo, will_close=False):
        self._corpo = corpo
        self.will_close = will_close

    def read(self):
        return self._corpo


class _ConnFalsa:
    criadas = 0
    instancias = []
    falhar_proxima = False
    fechar_proxima = False
    atraso = 0

    def __init__(self, host, timeout=None):
        type(self).criadas += 1
        type(self).instancias.append(self)
        self.fechada = False
        self.pedidos = 0
        self._corpo = _corpo_ok(1)
        self._will_close = False

    def request(self, metodo, caminho, body=None, headers=None):
        if type(self).falhar_proxima:
            type(self).falhar_proxima = False
            raise ConnectionResetError("conexao reaproveitada caiu")
        if type(self).atraso:
            time.sleep(type(self).atraso)
        self.pedidos += 1
        qtd = sum(1 for r in json.loads(body)["requests"]
                  if r["type"] == "execute")
        self._corpo = _corpo_ok(qtd)
        self._will_close = type(self).fechar_proxima
        type(self).fechar_proxima = False

    def getresponse(self):
        return _Resp(self._corpo, self._will_close)

    def close(self):
        self.fechada = True


class TestPoolKeepAlive(unittest.TestCase):
    def setUp(self):
        _ConnFalsa.criadas = 0
        _ConnFalsa.instancias = []
        _ConnFalsa.falhar_proxima = False
        _ConnFalsa.fechar_proxima = False
        _ConnFalsa.atraso = 0
        self.db = TursoDB(URL, TOKEN)
        patcher = mock.patch.object(self.db, "_nova_conexao",
                                    side_effect=lambda: _ConnFalsa("h"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _em_threads(self, funcao, qtd):
        erros = []

        def alvo():
            try:
                funcao()
            except Exception as e:  # noqa: BLE001 - reportado no assert
                erros.append(e)

        threads = [threading.Thread(target=alvo) for _ in range(qtd)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(erros, [])

    def test_reuso_entre_threads_diferentes(self):
        # O caso real do ThreadingHTTPServer: cada clique é uma thread
        # nova. Com threading.local() isto criava 5 conexões; com o
        # pool global, 1 só.
        self._em_threads(
            lambda: self.assertEqual(
                self.db.query("SELECT 1 AS ok"), [{"ok": 1}]), 5)
        # Sequencial na prática (threads rápidas), mas mesmo se duas
        # colidirem o teto é baixo; o essencial: bem menos que 5.
        self.assertLessEqual(_ConnFalsa.criadas, 2)

    def test_reuso_sequencial_entre_threads_e_uma_conexao(self):
        for _ in range(5):
            t = threading.Thread(
                target=lambda: self.db.query("SELECT 1 AS ok"))
            t.start()
            t.join()
        self.assertEqual(_ConnFalsa.criadas, 1)
        self.assertEqual(_ConnFalsa.instancias[0].pedidos, 5)

    def test_pool_respeita_teto_sob_concorrencia(self):
        _ConnFalsa.atraso = 0.05
        self._em_threads(lambda: self.db.query("SELECT 1 AS ok"), 8)
        self.assertLessEqual(_ConnFalsa.criadas,
                             TursoDB._MAX_CONEXOES)

    def test_conexao_ociosa_e_reciclada(self):
        self.db.query("SELECT 1 AS ok")
        conn, _ = self.db._livres.get_nowait()
        self.db._livres.put((conn, time.monotonic() - 3600))
        self.db.query("SELECT 1 AS ok")
        self.assertEqual(_ConnFalsa.criadas, 2)
        self.assertTrue(conn.fechada)

    def test_leitura_repete_em_conexao_nova_se_reaproveitada_cai(self):
        self.db.query("SELECT 1 AS ok")
        _ConnFalsa.falhar_proxima = True
        self.assertEqual(self.db.query("SELECT 1 AS ok"), [{"ok": 1}])
        self.assertEqual(_ConnFalsa.criadas, 2)

    def test_falha_de_reaproveitada_purga_as_ociosas(self):
        # Duas conexões paradas no pool; se uma caiu, a outra
        # provavelmente caiu junto — o retry não pode pegá-la.
        _ConnFalsa.atraso = 0.05
        self._em_threads(lambda: self.db.query("SELECT 1 AS ok"), 2)
        _ConnFalsa.atraso = 0
        self.assertEqual(_ConnFalsa.criadas, 2)
        _ConnFalsa.falhar_proxima = True
        self.assertEqual(self.db.query("SELECT 1 AS ok"), [{"ok": 1}])
        # Retry usou conexão nova (3ª) e a ociosa restante foi fechada.
        self.assertEqual(_ConnFalsa.criadas, 3)
        self.assertTrue(all(c.fechada
                            for c in _ConnFalsa.instancias[:2]))

    def test_escrita_nunca_repete(self):
        self.db.query("SELECT 1 AS ok")
        _ConnFalsa.falhar_proxima = True
        with self.assertRaises(DBError):
            self.db.execute("INSERT INTO x VALUES (1)")
        # Uma conexão só: a escrita não foi reenviada.
        self.assertEqual(_ConnFalsa.criadas, 1)

    def test_will_close_descarta_conexao(self):
        _ConnFalsa.fechar_proxima = True
        self.db.query("SELECT 1 AS ok")
        self.db.query("SELECT 1 AS ok")
        self.assertEqual(_ConnFalsa.criadas, 2)

    def test_consultas_em_lote_um_roundtrip(self):
        resultados = self.db.consultas([
            ("SELECT 1 AS ok", ()),
            ("SELECT 1 AS ok", ()),
            ("SELECT 1 AS ok", ()),
        ])
        self.assertEqual(resultados, [[{"ok": 1}]] * 3)
        self.assertEqual(_ConnFalsa.criadas, 1)
        self.assertEqual(_ConnFalsa.instancias[0].pedidos, 1)

    def test_consultas_vazio_nao_fala_com_o_banco(self):
        self.assertEqual(self.db.consultas([]), [])
        self.assertEqual(_ConnFalsa.criadas, 0)


if __name__ == "__main__":
    unittest.main()
