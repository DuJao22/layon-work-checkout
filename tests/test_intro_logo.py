"""Intro de marca com a logo do sistema (correção de João): abertura
curta e pulável na landing deslogada, hero de sempre por baixo."""
import gzip
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.setdefault("ADMIN_USUARIO", "admin-teste")
os.environ.setdefault("ADMIN_SENHA", "senha-teste-admin")

from layonwork import domain as dom  # noqa: E402
from layonwork.db import LocalDB, inicializar  # noqa: E402
from layonwork.web import App  # noqa: E402


class TestIntroLogo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = LocalDB(":memory:")
        inicializar(cls.db)
        cls.app = App(db=cls.db, configurado=False)

    def requisitar(self, metodo, caminho, cookies=None):
        return self.app.tratar(metodo, caminho, {}, {}, cookies or {})

    def test_abertura_com_logo_pular_e_hero_intacto(self):
        status, _, corpo, _ = self.requisitar("GET", "/")
        html = corpo.decode()
        self.assertEqual(status, 200)
        # Cortina de abertura com a logo SVG desenhada e botão Pular.
        self.assertIn("data-abertura", html)
        self.assertIn("data-abertura-pular", html)
        self.assertIn("Pular", html)
        self.assertIn('class="logo-svg abertura-logo"', html)
        self.assertIn("abertura-anel", html)      # anel âmbar traçado
        self.assertIn("abertura-canto", html)     # brackets travando
        self.assertIn("Diárias com prioridade", html)  # tagline
        self.assertIn("abertura-progresso", html)
        # Nome letra a letra (spans com stagger) + acessível.
        self.assertIn('aria-label="Layon Work"', html)
        self.assertIn("--i:0", html)
        self.assertIn("--i:9", html)
        # Só 1x por sessão e nunca com movimento reduzido (script inline).
        self.assertIn("sessionStorage", html)
        self.assertIn("layon-intro", html)
        self.assertIn("prefers-reduced-motion", html)
        # Logo SVG também no cabeçalho e no hero (coerência com o PWA).
        self.assertIn("logo-svg-topo", html)
        self.assertIn("logo-svg-hero", html)
        # Hero de sempre, estrutura e textos principais intactos.
        self.assertIn("data-intro", html)
        self.assertIn("Prioritários primeiro", html)
        self.assertIn("EU VOU", html)
        self.assertIn("/cadastro?tipo=empresa", html)
        self.assertIn("/cadastro?tipo=freelancer", html)
        self.assertIn("/login", html)
        self.assertIn("data-revelar", html)
        # Leve: sem biblioteca e landing enxuta mesmo com a intro.
        self.assertNotIn("gsap", html.lower())
        self.assertLess(len(corpo), 20000)
        self.assertLess(len(gzip.compress(corpo)), 6000)

    def test_css_js_da_abertura(self):
        _, _, css_b, _ = self.requisitar("GET", "/static/style.css")
        css = css_b.decode()
        self.assertIn(".abertura{position:fixed", css)
        self.assertIn("abertura-travar", css)
        self.assertIn("abertura-letra", css)
        # Sem JS a cortina se dissolve; reduced-motion nem mostra.
        self.assertIn("abertura-sumir", css)
        self.assertIn(".abertura{display:none!important}", css)
        _, _, js_b, _ = self.requisitar("GET", "/static/app.js")
        js = js_b.decode()
        self.assertIn("data-abertura", js)
        self.assertIn("layon:abertura-fim", js)
        self.assertIn("Escape", js)

    def test_logado_nao_ve_intro_vai_ao_painel(self):
        usuario = dom.cadastrar(self.db, "freelancer", "Ana Teste",
                                "31988887777", "52998224725", "Contagem",
                                "senha123", 1)
        token = dom.criar_sessao(self.db, usuario["id"], "freelancer")
        status, _, corpo, cabecalhos = self.requisitar(
            "GET", "/", cookies={"sessao": token})
        self.assertIn(status, (302, 303))
        self.assertNotIn("data-abertura", corpo.decode())
        destino = dict(cabecalhos).get("Location", "")
        self.assertIn("/freelancer", destino)

    def test_head_landing_sem_efeito(self):
        # O corpo é suprimido na camada HTTP (do_HEAD); aqui o status
        # é o mesmo do GET, sem efeito colateral.
        status, _, _, _ = self.requisitar("HEAD", "/")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
