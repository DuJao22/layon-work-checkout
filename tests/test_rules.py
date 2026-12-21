"""Testes das regras críticas do Layon Work (etapa 1).

Rodar:  cd ~/workspace/layon-work && python3 -m unittest discover -s tests -v
"""
import os
import sys
import threading
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from layonwork import domain as dom  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402


def daqui(horas):
    return dom.agora() + timedelta(hours=horas)


def cpf_teste(n):
    """CPF válido de teste, gerado pela fórmula a partir de uma base única."""
    base = f"{100000000 + n * 7919:09d}"
    digitos = [int(c) for c in base]
    for pos in (9, 10):
        soma = sum(digitos[i] * (pos + 1 - i) for i in range(pos))
        resto = (soma * 10) % 11
        digitos.append(0 if resto == 10 else resto)
    return "".join(str(d) for d in digitos)


class Base(unittest.TestCase):
    def setUp(self):
        self.db = LocalDB(":memory:")
        inicializar(self.db)
        self.empresa = dom.cadastrar(self.db, "empresa", "Buffet Sabor",
                                     "31999990001", cpf_teste(1), "Contagem", "senha123", True)
        self.outra = dom.cadastrar(self.db, "empresa", "Rival Lanches",
                                   "31999990002", cpf_teste(2), "Contagem", "senha123", True)
        self.pri = dom.cadastrar(self.db, "freelancer", "Ana Prioritária",
                                 "31988880001", cpf_teste(3), "Contagem", "senha123", True)
        self.publico = dom.cadastrar(self.db, "freelancer", "Bruno Público",
                                     "31988880002", cpf_teste(4), "Belo Horizonte", "senha123", True)
        dom.adicionar_prioritario(self.db, self.empresa["id"], "31988880001")

    def dados(self, vagas=2, pri_h=1, geral_h=3, inicio_h=8):
        inicio = daqui(inicio_h)
        return {
            "funcao": "Garçom para evento", "categoria": "Garçom",
            "data": inicio.strftime("%Y-%m-%d"),
            "inicio": inicio.strftime("%H:%M"),
            "termino": (inicio + timedelta(hours=6)).strftime("%H:%M"),
            "valor": "150,00", "prazo_pagamento_dias": 7, "vagas": vagas, "cidade": "Contagem",
            "local": "Eldorado", "descricao": "Evento fechado",
            "libera_prioritarios_em": dom.fmt_dt(daqui(pri_h))[:16],
            "libera_geral_em": dom.fmt_dt(daqui(geral_h))[:16] if geral_h else "",
        }

    def publicar(self, **kw):
        return dom.publicar_diaria(self.db, self.empresa["id"], self.dados(**kw))


class TestCadastro(Base):
    def test_login_e_senha_errada(self):
        u = dom.autenticar(self.db, "(31) 99999-0001", "senha123")
        self.assertEqual(u["id"], self.empresa["id"])
        with self.assertRaises(dom.Erro):
            dom.autenticar(self.db, "31999990001", "errada")

    def test_telefone_duplicado_e_sem_consentimento(self):
        with self.assertRaises(dom.Erro):
            dom.cadastrar(self.db, "freelancer", "Clone", "31999990001",
                          cpf_teste(10), "Contagem", "senha123", True)
        with self.assertRaises(dom.Erro):
            dom.cadastrar(self.db, "freelancer", "Sem LGPD", "31977770001",
                          cpf_teste(11), "Contagem", "senha123", False)

    def test_prioritario_pendente_vincula_no_cadastro(self):
        dom.adicionar_prioritario(self.db, self.empresa["id"], "31966660001", "Carlos")
        lista = dom.listar_prioritarios(self.db, self.empresa["id"])
        pendente = [p for p in lista if p["telefone"] == "31966660001"][0]
        self.assertIsNone(pendente["freelancer_id"])
        carlos = dom.cadastrar(self.db, "freelancer", "Carlos Silva",
                               "31966660001", cpf_teste(12), "Contagem", "senha123", True)
        lista = dom.listar_prioritarios(self.db, self.empresa["id"])
        vinculado = [p for p in lista if p["telefone"] == "31966660001"][0]
        self.assertEqual(vinculado["freelancer_id"], carlos["id"])
        self.assertTrue(dom.eh_prioritario(self.db, self.empresa["id"], carlos["id"]))

    def test_prioritario_duplicado(self):
        with self.assertRaises(dom.Erro):
            dom.adicionar_prioritario(self.db, self.empresa["id"], "31988880001")


class TestCPF(Base):
    def test_valido_com_e_sem_mascara(self):
        com_mascara = dom.cadastrar(self.db, "freelancer", "Com Máscara",
                                    "31955550001", "529.982.247-25",
                                    "Contagem", "senha123", True)
        self.assertEqual(com_mascara["cpf"], "52998224725")  # guarda só dígitos
        sem_mascara = dom.cadastrar(self.db, "empresa", "Sem Máscara LTDA",
                                    "31955550002", "11144477735",
                                    "Contagem", "senha123", True)
        self.assertEqual(sem_mascara["cpf"], "11144477735")

    def test_digito_verificador_errado_e_repetido(self):
        for cpf_ruim in ("529.982.247-24", "52998224726",  # verificador errado
                         "111.111.111-11", "00000000000", "99999999999",  # repetido
                         "123456789", "", None):  # curto / vazio
            with self.assertRaises(dom.Erro) as ctx:
                dom.cadastrar(self.db, "freelancer", "Inválido", "31955550003",
                              cpf_ruim, "Contagem", "senha123", True)
            self.assertIn("CPF inválido", str(ctx.exception))

    def test_duplicado_entre_perfis(self):
        cpf_da_ana = self.pri["cpf"]
        # empresa tentando usar o CPF de uma freelancer (e vice-versa)
        with self.assertRaises(dom.Erro) as ctx:
            dom.cadastrar(self.db, "empresa", "Empresa Clone", "31955550004",
                          cpf_da_ana, "Contagem", "senha123", True)
        self.assertEqual(str(ctx.exception), "Este CPF já está cadastrado")
        with self.assertRaises(dom.Erro) as ctx:
            dom.cadastrar(self.db, "freelancer", "Freela Clone", "31955550005",
                          self.empresa["cpf"], "Contagem", "senha123", True)
        self.assertEqual(str(ctx.exception), "Este CPF já está cadastrado")
        # com máscara também colide (normalização antes da unicidade)
        formatado = (f"{cpf_da_ana[:3]}.{cpf_da_ana[3:6]}."
                     f"{cpf_da_ana[6:9]}-{cpf_da_ana[9:]}")
        with self.assertRaises(dom.Erro):
            dom.cadastrar(self.db, "freelancer", "Clone Máscara", "31955550006",
                          formatado, "Contagem", "senha123", True)

    def test_mascara_de_exibicao(self):
        self.assertEqual(dom.mascarar_cpf("52998224725"), "529.***.***-25")
        self.assertEqual(dom.mascarar_cpf("529.982.247-25"), "529.***.***-25")
        self.assertEqual(dom.mascarar_cpf(None), "não informado")
        self.assertEqual(dom.mascarar_cpf(""), "não informado")

    def test_cpf_completo_fora_de_auditoria_e_de_terceiros(self):
        d = self.publicar()
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interessados = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])
        self.assertNotIn("cpf", interessados[0])
        self.assertNotIn(self.pri["cpf"], str(interessados))
        auditoria = self.db.query("SELECT * FROM auditoria")
        self.assertNotIn(self.pri["cpf"], str(auditoria))
        self.assertNotIn(self.empresa["cpf"], str(auditoria))

    def test_migracao_banco_antigo_sem_coluna_cpf(self):
        db = LocalDB(":memory:")
        # schema antigo (antes do CPF), com uma conta já existente
        db.execute(
            "CREATE TABLE usuarios (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "tipo TEXT NOT NULL, nome TEXT NOT NULL, telefone TEXT NOT NULL UNIQUE, "
            "cidade TEXT NOT NULL DEFAULT '', senha_hash TEXT NOT NULL, "
            "bloqueado INTEGER NOT NULL DEFAULT 0, "
            "consentimento_lgpd INTEGER NOT NULL DEFAULT 0, criado_em TEXT NOT NULL)")
        db.execute(
            "INSERT INTO usuarios (tipo, nome, telefone, cidade, senha_hash, "
            "consentimento_lgpd, criado_em) VALUES ('freelancer','Antiga',"
            "'31944440001','Contagem',?,1,'2026-12-20T00:00:00')",
            (dom.hash_senha("senha123"),))
        inicializar(db)  # migração idempotente
        inicializar(db)  # rodar de novo não quebra
        # conta antiga continua logando, sem CPF
        antiga = dom.autenticar(db, "31944440001", "senha123")
        self.assertIsNone(antiga["cpf"])
        # cadastro novo exige e grava CPF; duplicado é barrado pelo índice
        nova = dom.cadastrar(db, "freelancer", "Nova", "31944440002",
                             cpf_teste(20), "Contagem", "senha123", True)
        self.assertEqual(nova["cpf"], cpf_teste(20))
        with self.assertRaises(dom.Erro):
            dom.cadastrar(db, "empresa", "Clone", "31944440003",
                          cpf_teste(20), "Contagem", "senha123", True)


class TestValidacaoDiaria(Base):
    def test_geral_antes_da_prioritaria(self):
        with self.assertRaises(dom.Erro):
            self.publicar(pri_h=3, geral_h=1)

    def test_liberacao_depois_do_inicio(self):
        with self.assertRaises(dom.Erro):
            self.publicar(pri_h=9, geral_h=None, inicio_h=8)

    def test_geral_opcional_so_prioritarios(self):
        d = self.publicar(geral_h=None)
        self.assertIsNone(d["libera_geral_em"])
        depois = daqui(5)
        visivel_pri, fase_pri, _ = dom.visivel_para(self.db, d, self.pri["id"], depois)
        visivel_pub, _, _ = dom.visivel_para(self.db, d, self.publico["id"], depois)
        self.assertTrue(visivel_pri)
        self.assertEqual(fase_pri, "prioritarios")
        self.assertFalse(visivel_pub)


class TestLiberacao(Base):
    def test_fases_por_horario_e_perfil(self):
        d = self.publicar()
        # antes da prioritária: ninguém vê
        for uid in (self.pri["id"], self.publico["id"]):
            visivel, fase, _ = dom.visivel_para(self.db, d, uid, daqui(0.5))
            self.assertFalse(visivel)
            self.assertEqual(fase, "oculta")
        # janela prioritária: só prioritário
        visivel, fase, _ = dom.visivel_para(self.db, d, self.pri["id"], daqui(2))
        self.assertTrue(visivel)
        self.assertEqual(fase, "prioritarios")
        visivel, _, _ = dom.visivel_para(self.db, d, self.publico["id"], daqui(2))
        self.assertFalse(visivel)
        # janela geral: todos
        for uid in (self.pri["id"], self.publico["id"]):
            visivel, fase, _ = dom.visivel_para(self.db, d, uid, daqui(4))
            self.assertTrue(visivel)
            self.assertEqual(fase, "geral")

    def test_eu_vou_antes_da_hora_bloqueado(self):
        d = self.publicar()
        with self.assertRaises(dom.Erro):
            dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(0.5))
        with self.assertRaises(dom.Erro):  # público na janela prioritária
            dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(2))

    def test_lotada_na_prioritaria_nunca_abre_ao_publico(self):
        d = self.publicar(vagas=1)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interesse = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])[0]
        dom.confirmar(self.db, self.empresa["id"], d["id"], interesse["id"])
        visivel, fase, _ = dom.visivel_para(self.db, d, self.publico["id"], daqui(4))
        self.assertFalse(visivel)
        self.assertEqual(fase, "lotada")
        with self.assertRaises(dom.Erro):
            dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))

    def test_cancelada_e_pausada_bloqueiam(self):
        d = self.publicar()
        dom.pausar_diaria(self.db, self.empresa["id"], d["id"], True)
        with self.assertRaises(dom.Erro):
            dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        dom.pausar_diaria(self.db, self.empresa["id"], d["id"], False)
        dom.cancelar_diaria(self.db, self.empresa["id"], d["id"])
        with self.assertRaises(dom.Erro):
            dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))


class TestEuVouEConfirmacao(Base):
    def test_duplicado(self):
        d = self.publicar()
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        with self.assertRaises(dom.Erro):
            dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))

    def test_interessados_podem_exceder_vagas(self):
        d = self.publicar(vagas=1)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))
        c = dom.contagens(self.db, d["id"])
        self.assertEqual(c["interessados"], 2)
        self.assertEqual(c["confirmados"], 0)  # EU VOU não confirma

    def test_confirmacao_acima_do_limite(self):
        d = self.publicar(vagas=1)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))
        interesses = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])
        dom.confirmar(self.db, self.empresa["id"], d["id"], interesses[0]["id"])
        with self.assertRaises(dom.Erro):
            dom.confirmar(self.db, self.empresa["id"], d["id"], interesses[1]["id"])
        self.assertEqual(dom.contagens(self.db, d["id"])["confirmados"], 1)

    def test_concorrencia_ultima_vaga(self):
        d = self.publicar(vagas=1)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))
        interesses = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])
        resultados = []

        def tentar(interesse_id):
            try:
                dom.confirmar(self.db, self.empresa["id"], d["id"], interesse_id)
                resultados.append("ok")
            except dom.Erro:
                resultados.append("erro")

        threads = [threading.Thread(target=tentar, args=(i["id"],)) for i in interesses]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(resultados), ["erro", "ok"])
        self.assertEqual(dom.contagens(self.db, d["id"])["confirmados"], 1)

    def test_desistencia_reabre_vaga(self):
        d = self.publicar(vagas=1)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interesse = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])[0]
        dom.confirmar(self.db, self.empresa["id"], d["id"], interesse["id"])
        with self.assertRaises(dom.Erro):  # lotada
            dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))
        dom.desistir(self.db, self.pri["id"], d["id"], momento=daqui(4))
        dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))  # reabriu
        self.assertEqual(dom.contagens(self.db, d["id"])["interessados"], 1)

    def test_desistir_depois_do_inicio_bloqueado(self):
        d = self.publicar()
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        with self.assertRaises(dom.Erro):
            dom.desistir(self.db, self.pri["id"], d["id"], momento=daqui(9))


class TestIsolamento(Base):
    def test_outra_empresa_nao_acessa(self):
        d = self.publicar()
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interesse = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])[0]
        for acao in (
            lambda: dom.diaria_da_empresa(self.db, self.outra["id"], d["id"]),
            lambda: dom.interessados_da_diaria(self.db, self.outra["id"], d["id"]),
            lambda: dom.confirmar(self.db, self.outra["id"], d["id"], interesse["id"]),
            lambda: dom.cancelar_diaria(self.db, self.outra["id"], d["id"]),
            lambda: dom.editar_diaria(self.db, self.outra["id"], d["id"], self.dados()),
        ):
            with self.assertRaises(dom.Erro):
                acao()
        # prioritários de uma não vazam para outra
        self.assertEqual(dom.listar_prioritarios(self.db, self.outra["id"]), [])
        self.assertFalse(dom.eh_prioritario(self.db, self.outra["id"], self.pri["id"]))

    def test_telefone_so_para_empresa_dona_apos_eu_vou(self):
        d = self.publicar()
        disponiveis = dom.diarias_disponiveis(self.db, self.publico["id"], momento=daqui(4))
        self.assertNotIn("telefone", str(disponiveis[0].keys()))
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interessados = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])
        self.assertEqual(interessados[0]["freelancer_telefone"], "31988880001")


class TestNotificacoes(Base):
    def test_fluxo_de_avisos(self):
        d = self.publicar(vagas=1)
        # liberação prioritária gera aviso uma única vez
        dom.diarias_disponiveis(self.db, self.pri["id"], momento=daqui(2))
        dom.diarias_disponiveis(self.db, self.pri["id"], momento=daqui(2))
        avisos = dom.notificacoes_do_usuario(self.db, self.pri["id"])
        self.assertEqual([a["tipo"] for a in avisos], ["liberacao_prioritaria"])
        # EU VOU avisa a empresa; confirmação avisa o freelancer
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        tipos_empresa = [a["tipo"] for a in dom.notificacoes_do_usuario(self.db, self.empresa["id"])]
        self.assertIn("novo_interesse", tipos_empresa)
        interesse = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])[0]
        dom.confirmar(self.db, self.empresa["id"], d["id"], interesse["id"])
        tipos_pri = [a["tipo"] for a in dom.notificacoes_do_usuario(self.db, self.pri["id"])]
        self.assertIn("confirmacao", tipos_pri)
        # desistência avisa a empresa; cancelamento avisa interessados
        dom.desistir(self.db, self.pri["id"], d["id"], momento=daqui(3))
        tipos_empresa = [a["tipo"] for a in dom.notificacoes_do_usuario(self.db, self.empresa["id"])]
        self.assertIn("desistencia", tipos_empresa)
        dom.eu_vou(self.db, self.publico["id"], d["id"], momento=daqui(4))
        dom.cancelar_diaria(self.db, self.empresa["id"], d["id"])
        tipos_pub = [a["tipo"] for a in dom.notificacoes_do_usuario(self.db, self.publico["id"])]
        self.assertIn("cancelamento", tipos_pub)


class TestGestaoDiaria(Base):
    def test_editar_duplicar_pausar(self):
        d = self.publicar()
        dados = self.dados(vagas=3)
        dados["funcao"] = "Garçom sênior"
        editada = dom.editar_diaria(self.db, self.empresa["id"], d["id"], dados)
        self.assertEqual(editada["funcao"], "Garçom sênior")
        self.assertEqual(editada["vagas"], 3)
        copia = dom.duplicar_diaria(self.db, self.empresa["id"], d["id"],
                                    nova_data=(daqui(24 * 7)).strftime("%Y-%m-%d"))
        self.assertNotEqual(copia["id"], d["id"])
        self.assertEqual(copia["funcao"], "Garçom sênior")

    def test_editar_vagas_abaixo_dos_confirmados(self):
        d = self.publicar(vagas=2)
        dom.eu_vou(self.db, self.pri["id"], d["id"], momento=daqui(2))
        interesse = dom.interessados_da_diaria(self.db, self.empresa["id"], d["id"])[0]
        dom.confirmar(self.db, self.empresa["id"], d["id"], interesse["id"])
        # 1 confirmado; reduzir para 1 ok, mas vagas=0 é inválido na validação
        with self.assertRaises(dom.Erro):
            dom.editar_diaria(self.db, self.empresa["id"], d["id"], self.dados(vagas=0))


if __name__ == "__main__":
    unittest.main()
