// Layon Work — interações da interface base (código próprio).
(function () {
  // Avatar que não carrega (foto antiga/corrompida, 404, rede) vira
  // iniciais — nunca o ícone de imagem quebrada do navegador.
  function avatarFallback(img) {
    if (!img || img.dataset.fallback) return;
    img.dataset.fallback = "1";
    var span = document.createElement("span");
    span.className = img.className + " avatar-iniciais";
    span.setAttribute("aria-label", img.alt || "");
    span.textContent = img.dataset.iniciais || "?";
    img.replaceWith(span);
  }
  document.addEventListener("error", function (e) {
    if (e.target && e.target.matches &&
        e.target.matches("img.avatar")) avatarFallback(e.target);
  }, true);
  document.querySelectorAll("img.avatar").forEach(function (img) {
    if (img.complete && img.naturalWidth === 0) avatarFallback(img);
  });

  // Bottom nav: marca a aba da página atual.
  var caminho = location.pathname;
  document.querySelectorAll(".nav-inferior a").forEach(function (a) {
    var href = a.getAttribute("href");
    if (href === caminho || (href !== "/" && caminho.indexOf(href) === 0)) {
      a.classList.add("ativo");
    }
  });

  // KPI cards: números contam até o valor (padrão stats cards).
  document.querySelectorAll(".numeros strong").forEach(function (el) {
    var alvo = parseInt(el.textContent, 10);
    if (isNaN(alvo) || alvo === 0) return;
    var inicio = null;
    function passo(t) {
      if (!inicio) inicio = t;
      var p = Math.min(1, (t - inicio) / 600);
      el.textContent = Math.round(alvo * p);
      if (p < 1) requestAnimationFrame(passo);
    }
    requestAnimationFrame(passo);
  });

  // Formulário de diária: barra de progresso conforme preenchimento
  // (padrão multi-step form, sem esconder campos).
  document.querySelectorAll("form.form").forEach(function (form) {
    var obrigatorios = form.querySelectorAll("[required]");
    if (obrigatorios.length < 4) return;
    var barra = document.createElement("div");
    barra.className = "progresso";
    barra.innerHTML = "<i></i>";
    form.insertBefore(barra, form.firstChild);
    function atualizar() {
      var cheios = 0;
      obrigatorios.forEach(function (campo) {
        if ((campo.type === "checkbox" && campo.checked) ||
            (campo.type !== "checkbox" && campo.value)) cheios++;
      });
      barra.firstChild.style.width = (100 * cheios / obrigatorios.length) + "%";
    }
    form.addEventListener("input", atualizar);
    atualizar();
  });

  // Máscara de CPF na digitação: 000.000.000-00 (o servidor normaliza).
  document.querySelectorAll("[data-mascara=cpf]").forEach(function (campo) {
    campo.addEventListener("input", function () {
      var d = campo.value.replace(/\D/g, "").slice(0, 11);
      var partes = [d.slice(0, 3), d.slice(3, 6), d.slice(6, 9)];
      var texto = partes.filter(Boolean).join(".");
      if (d.length > 9) texto += "-" + d.slice(9);
      campo.value = texto;
    });
  });

  // Logo/foto: recorte quadrado + redução no navegador (canvas), sem
  // biblioteca. O resultado vai em base64 no campo oculto; o servidor
  // valida assinatura e tamanho de novo (nunca confia no cliente).
  document.querySelectorAll("[data-imagem-form]").forEach(function (form) {
    var input = form.querySelector("[data-imagem-input]");
    var preview = form.querySelector("[data-imagem-preview]");
    var erro = form.querySelector("[data-imagem-erro]");
    var oculto = form.querySelector("input[name=imagem_base64]");
    if (!input || !oculto) return;
    var processando = false;
    function mostrarErro(msg) {
      if (erro) { erro.textContent = msg; erro.hidden = !msg; }
    }
    // No envio, se o canvas já reduziu, o arquivo ORIGINAL não vai junto:
    // foto de celular tem vários MB e estourava o limite do servidor,
    // derrubando o upload inteiro mesmo com a versão reduzida pronta.
    form.addEventListener("submit", function (e) {
      if (processando) {
        e.preventDefault();
        mostrarErro("Preparando a imagem… espera um instante e toca em salvar de novo.");
        return;
      }
      if (oculto.value) input.disabled = true;
    });
    input.addEventListener("change", function () {
      mostrarErro("");
      oculto.value = "";
      if (preview) preview.hidden = true;
      var arquivo = input.files && input.files[0];
      if (!arquivo) return;
      // HEIC/HEIF (iPhone) e tipo vazio entram: quem decodifica é o
      // navegador e o canvas converte para WebP/JPEG antes de enviar.
      var tipos = ["image/jpeg", "image/jpg", "image/png", "image/webp",
                   "image/heic", "image/heif", ""];
      if (tipos.indexOf((arquivo.type || "").toLowerCase()) < 0) {
        mostrarErro("Formato não aceito — envie uma foto JPG, PNG ou WebP.");
        input.value = "";
        return;
      }
      if (arquivo.size > 12 * 1024 * 1024) {
        mostrarErro("Imagem muito grande — escolha uma foto de até 12 MB.");
        input.value = "";
        return;
      }
      processando = true;
      function desenhar(fonte, largura, altura) {
        processando = false;
        var lado = Math.min(largura, altura);
        var sx = (largura - lado) / 2;
        var sy = (altura - lado) / 2;
        var tamanho = 512, qualidade = 0.85, dados = "";
        for (var tentativa = 0; tentativa < 6; tentativa++) {
          var canvas = document.createElement("canvas");
          canvas.width = canvas.height = tamanho;
          var ctx = canvas.getContext("2d");
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, tamanho, tamanho);
          ctx.drawImage(fonte, sx, sy, lado, lado, 0, 0, tamanho, tamanho);
          dados = canvas.toDataURL("image/webp", qualidade);
          if (dados.indexOf("data:image/webp") !== 0) {
            dados = canvas.toDataURL("image/jpeg", qualidade);
          }
          // base64 ≈ 4/3 do tamanho real; alvo: caber em 512 KB.
          if (dados.length * 0.75 <= 500 * 1024) break;
          qualidade -= 0.15;
          if (qualidade < 0.4) { tamanho = Math.round(tamanho * 0.75); qualidade = 0.7; }
        }
        oculto.value = dados.split(",")[1] || "";
        if (!oculto.value) {
          mostrarErro("Não consegui preparar essa imagem — tente outra foto.");
          input.value = "";
          return;
        }
        if (preview) { preview.src = dados; preview.hidden = false; }
      }
      function falhou() {
        processando = false;
        mostrarErro("Não consegui ler essa imagem neste aparelho. " +
          "Tente uma foto JPG ou PNG — ou tire um print da imagem e envie o print.");
        input.value = "";
      }
      // createImageBitmap respeita a orientação EXIF da foto do celular;
      // sem ele, o <img> dos navegadores atuais também orienta sozinho.
      if (window.createImageBitmap) {
        createImageBitmap(arquivo, {imageOrientation: "from-image"})
          .then(function (bitmap) { desenhar(bitmap, bitmap.width, bitmap.height); })
          .catch(function () {
            createImageBitmap(arquivo)
              .then(function (bitmap) { desenhar(bitmap, bitmap.width, bitmap.height); })
              .catch(falhou);
          });
      } else {
        var url = URL.createObjectURL(arquivo);
        var img = new Image();
        img.onload = function () {
          URL.revokeObjectURL(url);
          desenhar(img, img.naturalWidth, img.naturalHeight);
        };
        img.onerror = function () { URL.revokeObjectURL(url); falhou(); };
        img.src = url;
      }
    });
  });

  // EU VOU: evita clique duplo enquanto envia.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (e.defaultPrevented) return;
      var botao = form.querySelector("button[type=submit]");
      if (botao) { botao.disabled = true; botao.style.opacity = ".65"; }
    });
  });
})();

// PWA: service worker, instalar no telefone, sino e push.
(function () {
  var csrfMeta = document.querySelector("meta[name=csrf]");
  var csrf = csrfMeta ? csrfMeta.content : "";

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(function () {});
  }

  // Instalar: botão aparece quando o navegador oferece (Android/Chrome);
  // no iPhone, instrução curta (Compartilhar -> Adicionar à Tela de Início).
  var promptInstalar = null;
  var botoes = document.querySelectorAll("[data-instalar]");
  var dicasIos = document.querySelectorAll("[data-instalar-ios]");
  var ehIos = /iphone|ipad|ipod/i.test(navigator.userAgent);
  var instalado = window.matchMedia("(display-mode: standalone)").matches ||
    window.navigator.standalone === true;
  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault();
    promptInstalar = e;
    botoes.forEach(function (b) { b.hidden = false; });
  });
  botoes.forEach(function (b) {
    b.addEventListener("click", function () {
      if (!promptInstalar) return;
      promptInstalar.prompt();
      promptInstalar.userChoice.then(function () {
        promptInstalar = null;
        botoes.forEach(function (x) { x.hidden = true; });
      });
    });
  });
  if (ehIos && !instalado) {
    dicasIos.forEach(function (d) { d.hidden = false; });
  }

  // Sino: contador de avisos sem recarregar (polling leve, pausa oculto).
  var badge = document.querySelector("[data-avisos-badge]");
  if (badge && csrf) {
    function atualizarSino() {
      if (document.hidden) return;
      fetch("/api/avisos/contador", {credentials: "same-origin"})
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          if (!d) return;
          badge.textContent = d.nao_lidas;
          badge.hidden = !d.nao_lidas;
        }).catch(function () {});
    }
    setInterval(atualizarSino, 30000);
    document.addEventListener("visibilitychange", atualizarSino);
  }

  // Push: botão de ativar com estados (ativado/negado/não suportado).
  var bloco = document.querySelector("[data-push-bloco]");
  if (!bloco) return;
  var estado = bloco.querySelector("[data-push-estado]");
  var botao = bloco.querySelector("[data-push-ativar]");
  function dizer(texto) { if (estado) estado.textContent = texto; }
  if (!("serviceWorker" in navigator) || !("PushManager" in window) ||
      !("Notification" in window)) {
    dizer(ehIos && !instalado
      ? "No iPhone, instale o app na Tela de Início para ativar as notificações."
      : "Este navegador não suporta notificações push. Os avisos continuam aqui no app, no sino.");
    return;
  }
  if (Notification.permission === "denied") {
    dizer("Notificações bloqueadas neste aparelho. Libere nas configurações do navegador para ativar.");
    return;
  }
  function b64ParaBytes(b64) {
    var pad = "=".repeat((4 - b64.length % 4) % 4);
    var bruto = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var bytes = new Uint8Array(bruto.length);
    for (var i = 0; i < bruto.length; i++) bytes[i] = bruto.charCodeAt(i);
    return bytes;
  }
  navigator.serviceWorker.ready.then(function (reg) {
    return reg.pushManager.getSubscription();
  }).then(function (assinatura) {
    if (assinatura) {
      dizer("✅ Notificações ativadas neste aparelho. Você é avisado quando chegar um novo freelancer ou uma confirmação.");
      botao.hidden = true;
    } else {
      dizer("Ative para ser avisado no telefone quando chegar um novo freelancer interessado ou uma confirmação.");
      botao.hidden = false;
    }
  }).catch(function () { dizer("Não consegui verificar este aparelho agora."); });

  botao.addEventListener("click", function () {
    botao.disabled = true;
    Notification.requestPermission().then(function (permissao) {
      if (permissao !== "granted") {
        dizer("Permissão negada — os avisos continuam no sino do app.");
        botao.disabled = false;
        return null;
      }
      return fetch("/api/push/chave-publica", {credentials: "same-origin"})
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (!d.configurado || !d.chave_publica) {
            dizer("Não foi possível ligar o push agora. Os avisos continuam no sino do app.");
            botao.disabled = false;
            return null;
          }
          return navigator.serviceWorker.ready.then(function (reg) {
            return reg.pushManager.subscribe({
              userVisibleOnly: true,
              applicationServerKey: b64ParaBytes(d.chave_publica)
            });
          });
        });
    }).then(function (assinatura) {
      if (!assinatura) return;
      var chaves = assinatura.toJSON().keys || {};
      var corpo = new URLSearchParams({
        csrf: csrf, endpoint: assinatura.endpoint,
        p256dh: chaves.p256dh || "", auth: chaves.auth || ""
      });
      return fetch("/api/push/assinar", {
        method: "POST", credentials: "same-origin", body: corpo
      }).then(function (r) {
        if (!r.ok) throw new Error("falhou");
        dizer("✅ Notificações ativadas neste aparelho.");
        botao.hidden = true;
      });
    }).catch(function () {
      dizer("Algo falhou ao ativar — tente de novo em instantes.");
      botao.disabled = false;
    });
  });
})();

// Dashboard do admin: count-up, gráfico de área, abas de gestão e
// polling leve (30s) dos KPIs — sem recarregar a página.
(function () {
  var dash = document.querySelector("[data-dashboard]");
  if (!dash) return;
  var periodo = dash.getAttribute("data-periodo") || "30";

  function formatar(valor, formato) {
    if (valor === null || valor === undefined || valor === "") return "—";
    var n = Number(valor);
    if (formato === "moeda") {
      return "R$ " + (n / 100).toLocaleString("pt-BR",
        {minimumFractionDigits: 2, maximumFractionDigits: 2});
    }
    if (formato === "percentual") {
      return n.toFixed(1).replace(".", ",") + "%";
    }
    if (formato === "nota") return n.toFixed(2).replace(".", ",") + " ★";
    if (formato === "dias") return n.toFixed(1).replace(".", ",") + " dias";
    return Math.round(n).toLocaleString("pt-BR");
  }

  // Count-up dos KPI cards (padrão stats cards), respeitando o formato.
  dash.querySelectorAll("[data-kpi]").forEach(function (el) {
    var alvo = parseFloat(el.getAttribute("data-valor"));
    var formato = el.getAttribute("data-formato");
    if (isNaN(alvo) || alvo === 0) return;
    var inicio = null;
    function passo(t) {
      if (!inicio) inicio = t;
      var p = Math.min(1, (t - inicio) / 700);
      var suave = 1 - Math.pow(1 - p, 3);
      el.textContent = formatar(alvo * suave, formato);
      if (p < 1) requestAnimationFrame(passo);
      else el.textContent = formatar(alvo, formato);
    }
    requestAnimationFrame(passo);
  });

  // Gráfico de área: redesenha a partir da série (métrica selecionada).
  var serie = [];
  try {
    serie = JSON.parse(document.getElementById("dash-dados").textContent).serie;
  } catch (e) { serie = []; }
  var metricaAtual = "cadastros";
  function desenharGrafico() {
    var svg = dash.querySelector("[data-dash-grafico]");
    if (!svg || !serie.length) return;
    var valores = serie.map(function (d) {
      return metricaAtual === "cadastros"
        ? d.empresas + d.freelancers : (d[metricaAtual] || 0);
    });
    var maximo = Math.max.apply(null, valores.concat([0]));
    var teto = maximo > 0 ? maximo : 1;
    var largura = 640, altura = 220, margem = 14;
    var passoX = (largura - 2 * margem) / Math.max(1, valores.length - 1);
    var pontos = valores.map(function (v, i) {
      return [+(margem + i * passoX).toFixed(1),
              +(altura - margem - (v / teto) * (altura - 2 * margem)).toFixed(1)];
    });
    var linha = "M" + pontos.map(function (p) { return p.join(","); }).join(" L");
    svg.querySelector("[data-dash-linha]").setAttribute("d", linha);
    svg.querySelector("[data-dash-area]").setAttribute("d",
      linha + " L" + pontos[pontos.length - 1][0] + ",206 L" +
      pontos[0][0] + ",206 Z");
    svg.querySelector("[data-dash-pontos]").innerHTML = pontos.map(
      function (p) {
        return '<circle cx="' + p[0] + '" cy="' + p[1] +
               '" r="3" class="dash-ponto"/>';
      }).join("");
    var rotuloMax = svg.querySelector("[data-dash-max]");
    if (rotuloMax) rotuloMax.textContent = "máx. " + maximo + "/dia";
  }
  dash.querySelectorAll("[data-dash-metrica]").forEach(function (botao) {
    botao.addEventListener("click", function () {
      dash.querySelectorAll("[data-dash-metrica]").forEach(function (b) {
        b.classList.toggle("ativo", b === botao);
      });
      metricaAtual = botao.getAttribute("data-dash-metrica");
      desenharGrafico();
    });
  });

  // Abas de gestão (usuários/diárias/avaliações/categorias).
  document.querySelectorAll("[data-dash-aba]").forEach(function (botao) {
    botao.addEventListener("click", function () {
      document.querySelectorAll("[data-dash-aba]").forEach(function (b) {
        b.classList.toggle("ativo", b === botao);
      });
      document.querySelectorAll("[data-dash-painel]").forEach(function (p) {
        p.hidden = p.getAttribute("data-dash-painel") !==
          botao.getAttribute("data-dash-aba");
      });
    });
  });

  // Polling: KPIs, funil, saúde e gráfico atualizam sem recarregar.
  function aplicar(dados) {
    var k = dados.kpis || {};
    dash.querySelectorAll("[data-kpi]").forEach(function (el) {
      var chave = el.getAttribute("data-kpi");
      if (chave in k) {
        el.setAttribute("data-valor", k[chave] === null ? "" : k[chave]);
        el.textContent = formatar(k[chave], el.getAttribute("data-formato"));
      }
    });
    var detalheOnline = dash.querySelector('[data-kpi-detalhe="online_total"]');
    if (detalheOnline) {
      detalheOnline.textContent = k.online_empresas + " empresa(s) · " +
        k.online_freelancers + " freelancer(s) · " + k.online_admin + " admin";
    }
    (dados.funil || []).forEach(function (etapa, i) {
      var barra = dash.querySelector('[data-funil-barra="' + i + '"]');
      var qtd = dash.querySelector('[data-funil-qtd="' + i + '"]');
      var pct = dash.querySelector('[data-funil-pct="' + i + '"]');
      if (barra) barra.style.width = etapa.pct + "%";
      if (qtd) qtd.textContent = etapa.qtd.toLocaleString("pt-BR");
      if (pct) pct.textContent = etapa.pct.toFixed(1).replace(".", ",") + "%";
    });
    var saude = dados.saude || {};
    saude.sessoes_validas = k.sessoes_validas;
    saude.bloqueados = k.bloqueados;
    saude.avaliacoes_ocultas = k.avaliacoes_ocultas;
    dash.querySelectorAll("[data-saude]").forEach(function (el) {
      var chave = el.getAttribute("data-saude");
      if (chave === "configurado") {
        el.textContent = saude.configurado ? "sim" : "não";
      } else if (chave in saude) {
        el.textContent = typeof saude[chave] === "number"
          ? saude[chave].toLocaleString("pt-BR") : saude[chave];
      }
    });
    if (dados.serie) { serie = dados.serie; desenharGrafico(); }
    var atualizado = dash.querySelector("[data-dash-atualizado]");
    if (atualizado && dados.gerado_em) {
      atualizado.textContent = "atualizado às " + dados.gerado_em.slice(11, 16);
    }
  }
  function atualizar() {
    if (document.hidden) return;
    fetch("/admin/api/dashboard?periodo=" + periodo,
          {credentials: "same-origin"})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) aplicar(d); })
      .catch(function () {});
  }
  setInterval(atualizar, 30000);
  document.addEventListener("visibilitychange", atualizar);
})();

// Abertura de marca (intro com a logo): cortina curta (~2s) só na
// primeira visita da sessão — o script inline já a removeu se repetida
// ou com movimento reduzido. Pular por botão, toque/clique ou Esc;
// timeout de segurança garante que nunca prende ninguém. Ao sair,
// avisa o hero para começar os estágios de entrada.
(function () {
  var abertura = document.querySelector("[data-abertura]");
  if (!abertura) return;
  var saiu = false;
  function sair() {
    if (saiu) return;
    saiu = true;
    abertura.classList.add("abertura-saindo");
    document.dispatchEvent(new CustomEvent("layon:abertura-fim"));
    setTimeout(function () { abertura.remove(); }, 500);
  }
  abertura.addEventListener("click", sair);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") sair();
  });
  setTimeout(sair, 2050);
})();

// Botão "Copiar chave" (chave Pix do freelancer confirmado): copia e
// confirma no próprio botão. Sem Clipboard API (http antigo), cai
// para textarea temporário + execCommand.
(function () {
  document.querySelectorAll("[data-copiar-chave]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var chave = btn.getAttribute("data-copiar-chave") || "";
      function confirmar() {
        var original = btn.textContent;
        btn.textContent = "Copiado ✓";
        setTimeout(function () { btn.textContent = original; }, 2000);
      }
      function fallback() {
        var area = document.createElement("textarea");
        area.value = chave;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        try { document.execCommand("copy"); confirmar(); }
        catch (e) { /* chave continua visível para copiar na mão */ }
        area.remove();
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(chave).then(confirmar, fallback);
      } else {
        fallback();
      }
    });
  });
})();

// Hero cinematográfico da landing: estágios de entrada, reveal no
// scroll e parallax leve das formas. Só roda sem prefers-reduced-motion;
// sem JS (ou com movimento reduzido) o conteúdo já nasce visível e o CTA
// nunca espera animação. Com a abertura de marca na tela, os estágios
// esperam a cortina sair para serem vistos.
(function () {
  var intro = document.querySelector("[data-intro]");
  if (!intro) return;
  var reduzido = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduzido) return;
  if (document.querySelector("[data-abertura]")) {
    var comecou = false;
    var comecar = function () {
      if (comecou) return;
      comecou = true;
      intro.classList.add("intro-animando");
    };
    document.addEventListener("layon:abertura-fim", comecar);
    setTimeout(comecar, 2600);  // segurança: nunca espera para sempre
  } else {
    intro.classList.add("intro-animando");
  }

  var alvos = document.querySelectorAll("[data-revelar]");
  if ("IntersectionObserver" in window && alvos.length) {
    alvos.forEach(function (el) { el.classList.add("revelar-pendente"); });
    var observador = new IntersectionObserver(function (entradas) {
      entradas.forEach(function (entrada) {
        if (entrada.isIntersecting) {
          entrada.target.classList.add("revelado");
          observador.unobserve(entrada.target);
        }
      });
    }, {threshold: 0.18});
    alvos.forEach(function (el) { observador.observe(el); });
  }

  var formas = intro.querySelectorAll("[data-parallax]");
  if (!formas.length) return;
  var agendado = false;
  function parallax() {
    agendado = false;
    var caixa = intro.getBoundingClientRect();
    if (caixa.bottom < 0 || caixa.top > window.innerHeight) return;
    var progresso = Math.max(-1, Math.min(1, -caixa.top / caixa.height));
    formas.forEach(function (forma) {
      var forca = parseFloat(forma.getAttribute("data-parallax")) || 0;
      forma.style.translate = "0 " + (progresso * forca).toFixed(1) + "px";
    });
  }
  window.addEventListener("scroll", function () {
    if (!agendado) { agendado = true; requestAnimationFrame(parallax); }
  }, {passive: true});
  parallax();
})();
