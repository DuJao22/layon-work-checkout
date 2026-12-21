"""PWA do Layon Work: manifest, ícones e service worker.

Ícones desenhados por código (PNG gerado com zlib/struct da biblioteca
padrão — nenhuma ferramenta externa, nenhum arquivo binário no repo):
fundo índigo da identidade, círculo âmbar e um "L" branco. Gerados uma
vez e guardados em memória.

Service worker com estratégia segura:
- Cache só do shell público e dos estáticos versionados (CSS/JS/ícones/
  manifest) e da página offline.
- Página logada/dado pessoal NUNCA entra em cache: navegação é
  network-first e, sem rede, mostra a tela offline amigável — assim um
  usuário não vê dado de outro no mesmo aparelho.
- Push: busca o aviso mais recente na API autenticada e mostra.
"""
import json
import struct
import zlib

INDIGO = (43, 42, 107)      # #2b2a6b
INDIGO2 = (67, 56, 202)     # #4338ca
AMBAR = (245, 158, 11)      # #f59e0b
FUNDO = (250, 248, 244)     # #faf8f4

MANIFEST = {
    "name": "Layon Work — Diárias com prioridade",
    "short_name": "Layon Work",
    "description": "A empresa publica a diária, os prioritários veem "
                   "primeiro e clicam EU VOU. Sobrou vaga, abre para todos.",
    "lang": "pt-BR",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "theme_color": "#2b2a6b",
    "background_color": "#faf8f4",
    "icons": [
        {"src": "/icones/192.png", "sizes": "192x192",
         "type": "image/png", "purpose": "any"},
        {"src": "/icones/512.png", "sizes": "512x512",
         "type": "image/png", "purpose": "any"},
        {"src": "/icones/maskable-512.png", "sizes": "512x512",
         "type": "image/png", "purpose": "maskable"},
    ],
}


def manifest_json():
    return json.dumps(MANIFEST, ensure_ascii=False).encode("utf-8")


def _png(largura, altura, pixel):
    """PNG RGB simples, linha a linha, com filtro 0."""
    linhas = []
    for y in range(altura):
        linha = bytearray(b"\x00")
        for x in range(largura):
            linha += bytes(pixel(x, y))
        linhas.append(bytes(linha))
    bruto = zlib.compress(b"".join(linhas), 9)

    def bloco(tipo, dados):
        return (struct.pack(">I", len(dados)) + tipo + dados
                + struct.pack(">I", zlib.crc32(tipo + dados) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + bloco(b"IHDR", struct.pack(">IIBBBBB", largura, altura,
                                         8, 2, 0, 0, 0))
            + bloco(b"IDAT", bruto)
            + bloco(b"IEND", b""))


def _desenhar(tamanho, margem):
    """Marca própria: fundo índigo em degradê, anel âmbar, L branco."""
    centro = tamanho / 2
    raio = tamanho * (0.5 - margem)

    def pixel(x, y):
        # Degradê diagonal índigo -> índigo vivo.
        t = (x + y) / (2 * tamanho)
        cor = tuple(round(INDIGO[i] + (INDIGO2[i] - INDIGO[i]) * t)
                    for i in range(3))
        dx, dy = x - centro, y - centro
        dist = (dx * dx + dy * dy) ** 0.5
        if dist <= raio:
            cor = AMBAR
        # "L" branco centrado: haste vertical + pé horizontal.
        u = tamanho / 512
        if (centro - 70 * u <= x <= centro - 18 * u
                and centro - 110 * u <= y <= centro + 110 * u) or \
           (centro - 70 * u <= x <= centro + 82 * u
                and centro + 58 * u <= y <= centro + 110 * u):
            cor = (255, 255, 255)
        return cor

    return _png(tamanho, tamanho, pixel)


_ICONES = {}


def icone(nome):
    """Bytes do ícone pedido ou None. Gerado uma vez, cache em memória."""
    if nome not in _ICONES:
        if nome == "192.png":
            _ICONES[nome] = _desenhar(192, 0.06)
        elif nome == "512.png":
            _ICONES[nome] = _desenhar(512, 0.06)
        elif nome == "maskable-512.png":
            # Maskable: marca dentro da zona segura (margem maior).
            _ICONES[nome] = _desenhar(512, 0.18)
        else:
            return None
    return _ICONES[nome]


def service_worker(versao):
    """SW com cache nomeado pela versão dos estáticos (troca de versão
    apaga o cache antigo na ativação)."""
    return ("""
// Layon Work — service worker. Shell público em cache; página logada e
// dado pessoal NUNCA em cache (network-first + tela offline amigável).
const CACHE = "layon-work-__VERSAO__";
const SHELL = ["/offline", "/manifest.webmanifest",
  "/static/style.css?v=__VERSAO__", "/static/app.js?v=__VERSAO__",
  "/icones/192.png", "/icones/512.png"];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL))
    .then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((chaves) => Promise.all(
    chaves.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  const estatico = url.pathname.startsWith("/static/") ||
    url.pathname.startsWith("/icones/") ||
    url.pathname === "/manifest.webmanifest";
  if (estatico) {  // cache-first: estático versionado é imutável
    e.respondWith(caches.match(e.request, {ignoreSearch: false})
      .then((hit) => hit || fetch(e.request).then((resp) => {
        const copia = resp.clone();
        caches.open(CACHE).then((c) => c.put(e.request, copia));
        return resp;
      })));
    return;
  }
  if (e.request.mode === "navigate") {  // página: rede primeiro, sempre
    e.respondWith(fetch(e.request).catch(() => caches.match("/offline")));
  }
  // Demais GET (API, mídia): só rede, sem cache.
});
self.addEventListener("push", (e) => {
  // Push sem payload: busca o aviso mais recente já autenticado.
  e.waitUntil(fetch("/api/avisos/ultimo", {credentials: "same-origin"})
    .then((r) => r.ok ? r.json() : null)
    .catch(() => null)
    .then((aviso) => self.registration.showNotification(
      aviso && aviso.titulo ? aviso.titulo : "Layon Work",
      {body: aviso && aviso.mensagem ? aviso.mensagem
             : "Você tem um aviso novo no Layon Work.",
       icon: "/icones/192.png", badge: "/icones/192.png",
       data: {url: aviso && aviso.url ? aviso.url : "/notificacoes"}})));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const destino = (e.notification.data && e.notification.data.url) ||
    "/notificacoes";
  e.waitUntil(clients.matchAll({type: "window"}).then((janelas) => {
    for (const j of janelas) { if ("focus" in j) { j.navigate(destino);
      return j.focus(); } }
    return clients.openWindow(destino);
  }));
});
""".replace("__VERSAO__", versao)).strip().encode("utf-8")


OFFLINE_HTML = """<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sem conexão · Layon Work</title>
<meta name="theme-color" content="#2b2a6b">
<style>body{margin:0;font-family:system-ui,sans-serif;background:#faf8f4;
color:#1e1b2e;display:grid;place-items:center;min-height:100vh;text-align:center}
main{padding:2rem}h1{color:#2b2a6b}a{color:#4338ca;font-weight:700}</style></head>
<body><main><h1>Você está sem conexão</h1>
<p>Assim que a internet voltar, o Layon Work abre normalmente.<br>
Nenhum dado seu fica guardado neste aparelho.</p>
<p><a href="/">Tentar de novo</a></p></main></body></html>"""
