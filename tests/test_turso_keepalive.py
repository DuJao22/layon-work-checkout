"""Keep-alive da conexão com o Turso: reuso, reciclagem e retry seguro."""
import json
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from layonwork.db import DBError, TursoDB  # noqa: E402

URL = "libsql://exemplo.aws-sa-east-1.turso.io"
TOKEN = "token-de-teste-nao-real"

CORPO_OK = json.dumps({"results": [
    {"type": "ok", "response": {"type": "execute", "result": {
        "cols": [{"name": "ok"}], "rows": [[{"type": "integer",
                                              "value": "1"}]],
        "affected_row_count": 0, "last_insert_rowid": None}}},
    {"type": "ok", "response": {"type": "close"}},
]}).encode()


class _Resp:
    status = 200
    will_close = False

    def read(self):
        return CORPO_OK


class _ConnFalsa:
    criadas = 0
    falhar_proxima = False

    def __init__(self, host, timeout=None):
        type(self).criadas += 1
        self.fechada = False

    def request(self, metodo, caminho, body=None, headers=None):
        if type(self).falhar_proxima:
            type(self).falhar_proxima = False
            raise ConnectionResetError("conexao reaproveitada caiu")

    def getresponse(self):
        return _Resp()

    def close(self):
        self.fechada = True


class TestKeepAlive(unittest.TestCase):
    def setUp(self):
        _ConnFalsa.criadas = 0
        _ConnFalsa.falhar_proxima = False
        self.db = TursoDB(URL, TOKEN)
        patcher = mock.patch.object(self.db, "_nova_conexao",
                                    side_effect=lambda: _ConnFalsa("h"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_consultas_seguidas_reaproveitam_conexao(self):
        for _ in range(5):
            self.assertEqual(self.db.query("SELECT 1 AS ok"), [{"ok": 1}])
        self.assertEqual(_ConnFalsa.criadas, 1)

    def test_conexao_ociosa_e_reciclada(self):
        self.db.query("SELECT 1 AS ok")
        self.db._local.ultimo_uso = time.monotonic() - 3600
        self.db.query("SELECT 1 AS ok")
        self.assertEqual(_ConnFalsa.criadas, 2)

    def test_leitura_repete_em_conexao_nova_se_reaproveitada_cai(self):
        self.db.query("SELECT 1 AS ok")
        _ConnFalsa.falhar_proxima = True
        self.assertEqual(self.db.query("SELECT 1 AS ok"), [{"ok": 1}])
        self.assertEqual(_ConnFalsa.criadas, 2)

    def test_escrita_nunca_repete(self):
        self.db.query("SELECT 1 AS ok")
        _ConnFalsa.falhar_proxima = True
        with self.assertRaises(DBError):
            self.db.execute("INSERT INTO x VALUES (1)")
        # Uma conexão só: a escrita não foi reenviada.
        self.assertEqual(_ConnFalsa.criadas, 1)


if __name__ == "__main__":
    unittest.main()
