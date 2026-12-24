// Toca os áudios e grifa o que está sendo falado.
(function () {
  "use strict";
  var PLAY = "M4 2.5v11l9-5.5z", PARA = "M3.5 2.5h3v11h-3zM9.5 2.5h3v11h-3z";
  var todos = [].slice.call(document.querySelectorAll("audio"));

  function relogio(s) { s = Math.max(0, Math.round(s || 0)); return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2); }

  // Cada trecho tem data-de (segundos); vale até o começo do próximo do mesmo grupo, ou até data-ate.
  function grifa(trechos, t, tocando, parado) {
    var atual = -1;
    trechos.forEach(function (el, i) {
      var de = +el.dataset.de, ate = el.dataset.ate ? +el.dataset.ate : (trechos[i + 1] ? +trechos[i + 1].dataset.de : 1e9);
      if (t >= de - 0.05 && t < ate - 0.05) { atual = i; }
    });
    if (!tocando) { atual = parado; }
    trechos.forEach(function (el, i) { el.classList.toggle("agora", i === atual); });
  }

  function acompanha(audio, desenha) {
    function quadro() { desenha(); if (!audio.paused) { requestAnimationFrame(quadro); } }
    audio.addEventListener("play", function () {
      todos.forEach(function (outro) { if (outro !== audio) { outro.pause(); } });
      quadro();
    });
    ["pause", "ended", "seeked", "loadedmetadata"].forEach(function (nome) { audio.addEventListener(nome, desenha); });
  }

  var capa = document.getElementById("audio-capa"), versos = document.getElementById("versos"), ouvir = document.getElementById("ouvir");
  var linhas = [].slice.call(versos.children), meio = Math.floor(linhas.length / 2);
  function alterna() { if (capa.paused) { capa.currentTime = 0; capa.play(); } else { capa.pause(); } }
  versos.addEventListener("click", alterna);
  ouvir.addEventListener("click", alterna);
  acompanha(capa, function () {
    var tocando = !capa.paused && !capa.ended;
    grifa(linhas, capa.currentTime, tocando, meio);
    ouvir.querySelector("path").setAttribute("d", tocando ? PARA : PLAY);
    ouvir.querySelector("span").textContent = tocando ? ouvir.dataset.parar : ouvir.dataset.ouvir;
  });

  var audio = document.getElementById("audio-exemplo"), botao = document.getElementById("tocar"), barra = document.getElementById("barra"),
      tempo = document.getElementById("tempo"), frases = [].slice.call(document.querySelectorAll(".fala span")),
      marcos = [].slice.call(document.querySelectorAll(".marcos li"));
  botao.addEventListener("click", function () { if (audio.paused) { audio.play(); } else { audio.pause(); } });
  barra.addEventListener("input", function () { audio.currentTime = +barra.value; });
  frases.forEach(function (f) { f.addEventListener("click", function () { audio.currentTime = +f.dataset.de; audio.play(); }); });
  acompanha(audio, function () {
    var tocando = !audio.paused && !audio.ended, total = audio.duration || +barra.max;
    barra.max = total; barra.value = audio.currentTime;
    tempo.textContent = relogio(audio.currentTime) + " / " + relogio(total);
    barra.setAttribute("aria-valuetext", tempo.textContent);
    grifa(frases, audio.currentTime, tocando || audio.currentTime > 0.1, -1);
    grifa(marcos, audio.currentTime, tocando || audio.currentTime > 0.1, -1);
    botao.setAttribute("aria-label", tocando ? botao.dataset.parar : botao.dataset.ouvir);
    botao.querySelector("path").setAttribute("d", tocando ? PARA : PLAY);
  });

  [].forEach.call(document.querySelectorAll(".comando button"), function (b) {
    var antes = b.textContent;
    b.addEventListener("click", function () {
      var codigo = b.parentNode.querySelector("code");
      function feito() { b.textContent = b.dataset.feito; setTimeout(function () { b.textContent = antes; }, 1600); }
      function marca() { getSelection().selectAllChildren(codigo); }
      if (navigator.clipboard) { navigator.clipboard.writeText(codigo.textContent).then(feito, marca); } else { marca(); }
    });
  });
})();
