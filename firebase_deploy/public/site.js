// Commun a la carte et aux pages : formulaires "ta ville", calculateur, mesure d'audience.
(function () {
  "use strict";
  // --- formulaires vers la carte : tout passe apres le #, rien n'est envoye a un serveur
  document.querySelectorAll("form[data-find]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var q = f.elements.ville.value.trim();
      if (q.length > 1) location.href = "/#trouve=" + encodeURIComponent(q) + "&" + f.dataset.find;
    });
  });
  var calc = document.getElementById("calc");
  if (calc) {
    var show = function () {
      var goal = +calc.elements.goal.value, hill = +calc.elements.hill.value, out = calc.querySelector("output");
      if (!(goal > 0 && hill > 0)) { out.textContent = "Indique deux dénivelés."; return; }
      var n = Math.ceil(goal / hill);
      out.textContent = n.toLocaleString("fr-FR") + (n > 1 ? " montées" : " montée") + ", soit " + (n * hill).toLocaleString("fr-FR") + " m de D+";
    };
    calc.addEventListener("input", show);
    calc.addEventListener("submit", function (e) { e.preventDefault(); show(); });
    show();
  }

  // --- mesure d'audience (Google Analytics) : rien n'est charge ni ecrit avant un accord explicite
  var ID = "G-EB5Q0VFR0V", KEY = "mesure", MONTHS_6 = 182 * 864e5, on = false;
  // Etiquettes des liens partages (?utm_source=strava) : seules gardees, puis retirees de l'adresse
  // pour qu'un lien copie ensuite ne les transporte pas.
  var tags = new URLSearchParams(), rest = new URLSearchParams(location.search);
  ["utm_source", "utm_medium", "utm_campaign"].forEach(function (k) {
    var v = rest.get(k);
    if (v && /^[\w.-]{1,60}$/.test(v)) tags.set(k, v);
    rest.delete(k);
  });
  if (/[?&]utm_/.test(location.search)) history.replaceState(history.state, "", location.pathname + (String(rest) ? "?" + rest : "") + location.hash);
  // adresse sans le reste du ? ni le #, titre sans nom de cote : ni la cote ouverte ni la ville cherchee ne partent.
  var PAGE = { page_location: location.origin + location.pathname + (String(tags) ? "?" + tags : ""), page_title: document.title.split(" - ").pop() };
  window.mesure = function (name, data) { if (on) window.gtag("event", name, Object.assign({}, data, PAGE)); };
  var links = document.querySelectorAll("[data-mesure]");
  if (!/^G-[A-Z0-9]+$/.test(ID)) { links.forEach(function (a) { a.hidden = true; }); return; }

  function read() {
    try { var c = JSON.parse(localStorage.getItem(KEY)); return c && Date.now() - c.t < MONTHS_6 ? c.ok : null; } catch (e) { return null; }
  }
  function save(ok) { try { localStorage.setItem(KEY, JSON.stringify({ ok: ok, t: Date.now() })); } catch (e) { /* stockage indisponible : on redemandera */ } }
  function start() {
    if (on) return;
    on = true;
    window["ga-disable-" + ID] = false;
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    window.gtag("consent", "default", { analytics_storage: "granted", ad_storage: "denied", ad_user_data: "denied", ad_personalization: "denied" });
    // "set" avant "js" : Google demarre avec sa propre configuration et ignore les options d'un "config" tardif
    window.gtag("set", Object.assign({ allow_google_signals: false, allow_ad_personalization_signals: false, cookie_expires: 33696000, cookie_update: false }, PAGE));
    window.gtag("js", new Date());
    window.gtag("config", ID);
    var s = document.createElement("script");
    s.async = true;
    s.src = "https://www.googletagmanager.com/gtag/js?id=" + ID;
    document.head.appendChild(s);
  }
  function stop() {
    on = false;
    window["ga-disable-" + ID] = true;
    document.cookie.split(";").forEach(function (c) {
      var n = c.split("=")[0].trim();
      if (n.indexOf("_ga") !== 0) return;
      ["", "; domain=" + location.hostname, "; domain=." + location.hostname].forEach(function (d) { document.cookie = n + "=; max-age=0; path=/" + d; });
    });
  }
  function ask() {
    var old = document.getElementById("consent");
    if (old) { old.querySelector("button").focus(); return; }
    var box = document.createElement("section");
    box.id = "consent";
    box.setAttribute("aria-label", "Mesure d'audience");
    box.innerHTML = '<style>#consent{position:fixed;z-index:60;left:16px;right:16px;bottom:calc(16px + env(safe-area-inset-bottom,0px));max-width:460px;margin:0 auto;padding:18px;background:#fff;color:#16221d;border-radius:18px;box-shadow:0 4px 28px rgba(22,34,29,.3);font:500 16px/1.4 Barlow,"Helvetica Neue",Arial,sans-serif}#consent p{margin:0 0 14px}#consent a{color:#17473a}#consent div{display:flex;gap:10px}#consent button{flex:1;min-height:48px;border:0;border-radius:12px;background:#17473a;color:#fff;font:inherit;font-weight:600;text-align:center;cursor:pointer}#consent button:focus-visible{outline:3px solid #1f5fd0;outline-offset:2px}</style>' +
      '<p>Acceptes-tu que Google Analytics compte les visites ? Ça aide à savoir quelles pages sont utiles. Le site marche pareil si tu refuses. <a href="/confidentialite/">En savoir plus</a></p>' +
      '<div><button type="button" data-ok="0">Refuser</button><button type="button" data-ok="1">Accepter</button></div>';
    box.addEventListener("click", function (e) {
      var v = e.target.getAttribute && e.target.getAttribute("data-ok");
      if (v === null || v === undefined) return;
      save(v === "1");
      if (v === "1") start(); else stop();
      box.remove();
    });
    document.body.appendChild(box);
  }
  links.forEach(function (a) { a.hidden = false; a.addEventListener("click", function (e) { e.preventDefault(); ask(); }); });
  var choice = read();
  if (choice === true) start(); else if (choice === null) ask();
})();
