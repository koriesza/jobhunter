/* JobHunter : surcouche clavier / panneau latéral / dates locales.
   Tout reste utilisable sans ce script (liens et formulaires classiques).
   Inclus par base.html via Jinja : ne jamais écrire deux accolades ouvrantes collées dans ce fichier. */
(function () {
  "use strict";

  /* ── Dates : heure locale + relatif ── */
  var rtf = window.Intl && Intl.RelativeTimeFormat ? new Intl.RelativeTimeFormat("fr", { numeric: "auto", style: "short" }) : null;
  var full = new Intl.DateTimeFormat("fr-FR", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  var short = new Intl.DateTimeFormat("fr-FR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  var DAY = 864e5;

  function parse(iso) {
    // Les dates SQLite arrivent sans fuseau : ce sont des dates UTC
    if (iso && !/[zZ]|[+-]\d\d:?\d\d$/.test(iso)) iso += "Z";
    var d = new Date(iso);
    return isNaN(d) ? null : d;
  }
  function relative(d) {
    var diff = d - Date.now(), abs = Math.abs(diff);
    if (!rtf) return short.format(d);
    if (abs < 36e5) return rtf.format(Math.round(diff / 6e4), "minute");
    if (abs < DAY) return rtf.format(Math.round(diff / 36e5), "hour");
    if (abs < 30 * DAY) return rtf.format(Math.round(diff / DAY), "day");
    return short.format(d).slice(0, 5);
  }
  function hydrateTimes(root) {
    root.querySelectorAll("time[data-rel], time[data-local]").forEach(function (t) {
      var d = parse(t.getAttribute("datetime"));
      if (!d) return;
      t.title = full.format(d);
      if (t.hasAttribute("data-rel")) {
        t.textContent = relative(d);
        if (Date.now() - d < DAY) t.classList.add("is-new");
      } else {
        t.textContent = full.format(d);
      }
    });
  }
  /* Champs date d'entretien : la base stocke en UTC, le champ s'affiche en heure locale */
  function pad(n) { return String(n).padStart(2, "0"); }
  function hydrateForms(root) {
    root.querySelectorAll("input[type=datetime-local][data-utc]").forEach(function (i) {
      var d = parse(i.dataset.utc);
      if (d && !i.value) i.value = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
    });
  }
  hydrateTimes(document);
  hydrateForms(document);

  /* ── Liste : sélection, recherche, filtres ── */
  var table = document.getElementById("offers");
  var rows = table ? Array.prototype.slice.call(table.tBodies[0].rows) : [];
  var q = document.getElementById("q");
  var countEl = document.getElementById("visible-count");
  var noMatch = document.getElementById("no-match");
  var fNew = document.getElementById("f-new");
  var fErr = document.getElementById("f-err");
  var sel = -1;

  rows.forEach(function (r) {
    var t = r.querySelector("time[datetime]");
    var d = t && parse(t.getAttribute("datetime"));
    if (d && Date.now() - d < DAY) r.dataset.new = "1";
  });
  var newCount = rows.filter(function (r) { return r.dataset.new; }).length;
  if (fNew && newCount) {
    fNew.querySelector("[data-count]").textContent = newCount;
    fNew.hidden = false;
  }

  function visible() { return rows.filter(function (r) { return !r.hidden; }); }

  function applyFilters() {
    var term = q ? q.value.trim().toLowerCase() : "";
    var onlyNew = fNew && fNew.getAttribute("aria-pressed") === "true";
    var onlyErr = fErr && fErr.getAttribute("aria-pressed") === "true";
    rows.forEach(function (r) {
      var ok = (!term || r.dataset.search.indexOf(term) !== -1) &&
               (!onlyNew || r.dataset.new) &&
               (!onlyErr || r.hasAttribute("data-error"));
      r.hidden = !ok;
    });
    var n = visible().length;
    if (countEl) countEl.textContent = n + " offre" + (n > 1 ? "s" : "");
    if (noMatch) noMatch.hidden = n !== 0;
    if (table) table.hidden = n === 0;
    if (sel >= 0 && rows[sel] && rows[sel].hidden) select(-1);
  }
  if (q) q.addEventListener("input", applyFilters);
  [fNew, fErr].forEach(function (b) {
    if (!b) return;
    b.addEventListener("click", function () {
      b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") === "true" ? "false" : "true");
      applyFilters();
    });
  });

  function select(i, focus) {
    if (sel >= 0 && rows[sel]) rows[sel].classList.remove("is-selected");
    sel = i;
    if (i < 0 || !rows[i]) return;
    var r = rows[i];
    r.classList.add("is-selected");
    if (focus !== false) r.querySelector(".row-link").focus({ preventScroll: true });
    r.scrollIntoView({ block: "nearest" });
  }
  function step(dir) {
    var vis = visible();
    if (!vis.length) return null;
    var cur = vis.indexOf(rows[sel]);
    var next = cur === -1 ? (dir > 0 ? 0 : vis.length - 1) : Math.min(vis.length - 1, Math.max(0, cur + dir));
    select(rows.indexOf(vis[next]), !drawer || !drawer.open);
    return vis[next];
  }

  /* ── Panneau latéral ── */
  var drawer = document.getElementById("drawer");
  var body = document.getElementById("drawer-body");
  var fullLink = document.getElementById("drawer-full");
  var pos = document.getElementById("drawer-pos");
  var wide = window.matchMedia("(min-width: 900px)");
  var loadToken = 0;

  function openDrawer(row) {
    if (!drawer || !row) return;
    var href = row.querySelector(".row-link").getAttribute("href");
    var token = ++loadToken;
    fullLink.href = href;
    var vis = visible();
    pos.textContent = (vis.indexOf(row) + 1) + " sur " + vis.length;
    body.innerHTML = '<p class="drawer-loading">Chargement de l’offre…</p>';
    if (!drawer.open) drawer.showModal();
    fetch(href, { headers: { Accept: "text/html" }, credentials: "same-origin" })
      .then(function (res) { if (!res.ok) throw new Error(res.status); return res.text(); })
      .then(function (html) {
        if (token !== loadToken) return;
        var doc = new DOMParser().parseFromString(html, "text/html");
        var art = doc.getElementById("offer");
        if (!art) throw new Error("fiche introuvable");
        art.querySelectorAll(".backlink").forEach(function (b) { b.remove(); });
        body.replaceChildren(document.importNode(art, true));
        body.scrollTop = 0;
        hydrateTimes(body);
        hydrateForms(body);
        var h = body.querySelector("h1");
        if (h) document.getElementById("drawer-title").textContent = h.textContent;
      })
      .catch(function () {
        if (token !== loadToken) return;
        body.innerHTML = '<p class="drawer-loading">Impossible de charger l’offre ici. Ouvre-la en pleine page.</p>';
      });
  }
  if (drawer) {
    drawer.addEventListener("click", function (e) {
      if (e.target === drawer) drawer.close();                       // clic sur le fond
      if (e.target.closest("[data-close]")) drawer.close();
      var nav = e.target.closest("[data-nav]");
      if (nav) { var r = step(+nav.dataset.nav); if (r) openDrawer(r); }
    });
    drawer.addEventListener("close", function () {
      if (sel >= 0 && rows[sel]) rows[sel].querySelector(".row-link").focus({ preventScroll: true });
    });
  }

  if (table) {
    table.addEventListener("click", function (e) {
      var row = e.target.closest("tbody tr");
      if (!row) return;
      var link = e.target.closest("a, button, form");
      if (link && !link.classList.contains("row-link")) return;     // actions rapides : comportement normal
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return; // nouvel onglet
      select(rows.indexOf(row), false);
      if (!wide.matches) { if (!link) location.href = row.querySelector(".row-link").href; return; }
      e.preventDefault();
      openDrawer(row);
    });
    table.addEventListener("focusin", function (e) {
      var row = e.target.closest("tbody tr");
      if (row && rows.indexOf(row) !== sel) select(rows.indexOf(row), false);
    });
  }

  /* Double-clic / double frappe : on désactive le bouton une fois le formulaire parti */
  document.addEventListener("submit", function (e) {
    // fuseau du navigateur à la date saisie (heure d'été / d'hiver)
    var dt = e.target.querySelector("input[type=datetime-local]"), tz = e.target.querySelector("input[name=tz]");
    if (tz) tz.value = String((dt && dt.value ? new Date(dt.value) : new Date()).getTimezoneOffset());
    var b = e.submitter;
    if (b && !b.disabled) setTimeout(function () { b.disabled = true; }, 0);
  });
  window.addEventListener("pageshow", function (e) {           // retour arrière : réactiver les boutons
    if (e.persisted) document.querySelectorAll("button:disabled").forEach(function (b) { b.disabled = false; });
  });

  /* ── Aperçu PDF dans la fiche (panneau ou pleine page) ── */
  document.addEventListener("click", function (e) {
    var link = e.target.closest("a[data-preview]");
    var close = e.target.closest("[data-preview-close]");
    if (!link && !close) return;
    var panel = (link || close).closest(".panel");
    var box = panel && panel.querySelector("[data-preview-box]");
    if (!box) return;
    var frame = box.querySelector("[data-preview-frame]");
    function reset() { panel.querySelectorAll("a[data-preview]").forEach(function (l) { l.setAttribute("aria-pressed", "false"); }); }
    if (close) { reset(); box.hidden = true; frame.removeAttribute("src"); return; }
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button === 1) return;   // nouvel onglet demandé
    e.preventDefault();
    if (link.getAttribute("aria-pressed") === "true") { reset(); box.hidden = true; frame.removeAttribute("src"); return; }
    reset();
    link.setAttribute("aria-pressed", "true");
    var href = link.getAttribute("href");
    box.querySelector("[data-preview-name]").textContent = link.dataset.preview;
    box.querySelector("[data-preview-dl]").href = href.replace(/[?&]inline=1/, "");
    box.querySelector("[data-preview-tab]").href = href;
    frame.src = href;
    box.hidden = false;
    box.scrollIntoView({ block: "nearest", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  });

  /* ── Liens externes : dans ton navigateur habituel (où tu es connecté), pas dans la fenêtre JobHunter ── */
  function openOutside(url) {
    fetch("/ouvrir", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: url }) })
      .then(function (r) { if (!r.ok) throw new Error(r.status); })
      .catch(function () { window.open(url, "_blank", "noopener"); });
  }
  window.jhOpenOutside = openOutside;
  document.addEventListener("click", function (e) {
    var a = e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button !== 0) return;
    var url;
    try { url = new URL(a.getAttribute("href"), location.href); } catch (err) { return; }
    if (!/^https?:$/.test(url.protocol) || url.host === location.host) return;
    e.preventDefault();
    openOutside(url.href);
  });

  /* ── Raccourcis clavier ── */
  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
    var t = e.target;
    var typing = t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName);
    if (typing) {
      if (e.key === "Escape" && t === q) { q.value = ""; applyFilters(); q.blur(); }
      if (e.key === "Enter" && t === q) { e.preventDefault(); var r0 = visible()[0]; if (r0) { select(rows.indexOf(r0)); } }
      return;
    }
    if (!table) return;
    var inDrawer = drawer && drawer.open;
    var row = rows[sel];
    switch (e.key) {
      case "/":
        if (inDrawer || !q) return;
        e.preventDefault(); q.focus(); q.select(); break;
      case "j": case "ArrowDown":
        if (e.key === "ArrowDown" && inDrawer) return;               // laisser défiler le panneau
        e.preventDefault(); var n = step(1); if (inDrawer && n) openDrawer(n); break;
      case "k": case "ArrowUp":
        if (e.key === "ArrowUp" && inDrawer) return;
        e.preventDefault(); var p = step(-1); if (inDrawer && p) openDrawer(p); break;
      case "o":
        if (row && !inDrawer) { e.preventDefault(); openDrawer(row); } break;
      case "u":
        if (row) { e.preventDefault(); openOutside(row.dataset.source); } break;
      case "x":
        if (row) {
          var f = row.querySelector("form[data-reject]");
          if (f) { e.preventDefault(); f.requestSubmit(); }
        }
        break;
    }
  });
})();

/* ── Réglages : onglets, modifications non enregistrées, total des poids, listes éditables ── */
(function () {
  "use strict";
  var root = document.querySelector(".reglages");
  if (!root) return;
  root.setAttribute("data-js", "");
  var tabs = Array.prototype.slice.call(root.querySelectorAll("[data-tab]"));
  var panels = Array.prototype.slice.call(root.querySelectorAll(".tab-panel"));

  function show(id, focus) {
    if (!panels.some(function (p) { return p.id === id; })) id = panels[0].id;
    panels.forEach(function (p) { p.classList.toggle("is-active", p.id === id); });
    tabs.forEach(function (t) {
      if (t.dataset.tab === id) t.setAttribute("aria-current", "true"); else t.removeAttribute("aria-current");
    });
    if (focus) window.scrollTo(0, 0);
  }
  var start = (location.hash || "").slice(1) || root.dataset.active;
  show(start, false);
  /* le navigateur saute à l'ancre #onglet au chargement : on remet le haut de page */
  window.scrollTo(0, 0);
  window.addEventListener("load", function () { setTimeout(function () { window.scrollTo(0, 0); }, 0); });
  tabs.forEach(function (t) {
    t.addEventListener("click", function (e) {
      e.preventDefault();
      history.replaceState(null, "", "#" + t.dataset.tab);
      show(t.dataset.tab, true);
    });
  });
  window.addEventListener("hashchange", function () { show(location.hash.slice(1), true); });
  /* liens internes « onglet Profil », « onglet Avancé » */
  root.addEventListener("click", function (e) {
    var a = e.target.closest("a[href^='#']");
    if (!a || a.hasAttribute("data-tab")) return;
    var id = a.getAttribute("href").slice(1);
    if (!panels.some(function (p) { return p.id === id; })) return;
    e.preventDefault();
    history.replaceState(null, "", "#" + id);
    show(id, true);
  });

  /* Modifications non enregistrées */
  var submitting = null;
  function tabOf(form) { var p = form.closest(".tab-panel"); return p && root.querySelector("[data-tab='" + p.id + "']"); }
  function refreshTab(tab) {
    if (!tab) return;
    var p = document.getElementById(tab.dataset.tab);
    var dirty = p && p.querySelector("form[data-dirty]");
    if (dirty) tab.setAttribute("data-dirty", ""); else tab.removeAttribute("data-dirty");
    var sr = tab.querySelector("[data-dirty-sr]");
    if (sr) sr.textContent = dirty ? " (modifications non enregistrées)" : "";
  }
  function markDirty(form) {
    if (form.hasAttribute("data-dirty")) return;
    form.setAttribute("data-dirty", "");
    form.querySelectorAll("[data-save-state]").forEach(function (s) { s.textContent = "Modifications non enregistrées"; });
    refreshTab(tabOf(form));
  }
  root.querySelectorAll("form[data-dirty-form]").forEach(function (f) {
    f.addEventListener("input", function (e) { if (e.target.form === f) markDirty(f); });
    f.addEventListener("change", function (e) { if (e.target.form === f) markDirty(f); });
    f.addEventListener("submit", function () { submitting = f; });
  });
  window.addEventListener("beforeunload", function (e) {
    var other = Array.prototype.some.call(root.querySelectorAll("form[data-dirty]"), function (f) { return f !== submitting; });
    if (other) { e.preventDefault(); e.returnValue = ""; }
  });
  window.addEventListener("pageshow", function () { submitting = null; });

  /* Total des poids de notation */
  var pf = root.querySelector("[data-poids-form]");
  if (pf) {
    var total = pf.querySelector("[data-poids-total]"), warn = pf.querySelector("[data-poids-warn]");
    var btn = pf.querySelector("button[type=submit]");
    var sum = function () {
      var t = 0;
      pf.querySelectorAll("input[name^=poids_]").forEach(function (i) { t += parseInt(i.value, 10) || 0; });
      total.textContent = t;
      if (t === 100) total.removeAttribute("data-bad"); else total.setAttribute("data-bad", "");
      warn.hidden = t === 100;
      btn.disabled = t !== 100;
    };
    pf.addEventListener("input", sum);
    sum();
  }

  /* Listes éditables du profil : ajouter, retirer, déplacer */
  var uid = 0;
  function nextId() { uid += 1; return "n" + Date.now().toString(36) + uid; }
  function fromTpl(name, map) {
    var tpl = root.querySelector("template[data-tpl='" + name + "']");
    if (!tpl) return null;
    var html = tpl.innerHTML;
    Object.keys(map).forEach(function (k) { html = html.split(k).join(map[k]); });
    var box = document.createElement("div");
    box.innerHTML = html.trim();
    return box.firstElementChild;
  }
  root.addEventListener("click", function (e) {
    var add = e.target.closest("[data-add]");
    var rm = e.target.closest("[data-remove]");
    var mv = e.target.closest("[data-move]");
    if (add) {
      var kind = add.dataset.add, list, node;
      if (kind === "real") {
        list = add.parentElement.querySelector("[data-list=real]");
        node = fromTpl("real", { "__I__": list.dataset.expIndex, "__J__": nextId() });
      } else {
        list = add.parentElement.querySelector("[data-list='" + kind + "']") || add.previousElementSibling;
        node = fromTpl(kind, { "__I__": nextId() });
      }
      if (!list || !node) return;
      list.appendChild(node);
      node.setAttribute("data-flash", "");
      var first = node.querySelector("input[type=text], textarea");
      if (first) first.focus();
      markDirty(add.closest("form"));
      return;
    }
    if (rm) {
      var item = rm.closest("[data-item]"), form = rm.closest("form");
      if (item) item.remove();
      if (form) markDirty(form);
      return;
    }
    if (mv) {
      var card = mv.closest("[data-item]");
      var sib = mv.dataset.move === "-1" ? card.previousElementSibling : card.nextElementSibling;
      if (!sib) return;
      if (mv.dataset.move === "-1") card.parentNode.insertBefore(card, sib); else card.parentNode.insertBefore(sib, card);
      mv.focus();
      markDirty(mv.closest("form"));
    }
  });
  /* Le titre d'une carte suit le poste saisi */
  root.addEventListener("input", function (e) {
    var t = e.target;
    if (!t.name || !/^exp-[^-]+-(poste|entreprise)$/.test(t.name)) return;
    var card = t.closest(".card"), title = card && card.querySelector(".card-title");
    if (!title) return;
    var poste = card.querySelector("input[name$='-poste']").value.trim();
    var ent = card.querySelector("input[name$='-entreprise']").value.trim();
    title.textContent = (poste || "Nouvelle expérience") + (ent ? " — " + ent : "");
  });
})();

/* Réglages → Fonctionnalités : l'effet « Coupée : … » suit l'interrupteur avant même l'enregistrement */
(function () {
  document.querySelectorAll(".feature input[type=checkbox]").forEach(function (box) {
    box.addEventListener("change", function () {
      box.closest(".feature").dataset.on = box.checked ? "true" : "false";
    });
  });
})();

/* Assistant : un formulaire long (lecture du CV par l'IA) affiche ce qu'il fait pendant l'attente */
document.addEventListener("submit", function (e) {
  var f = e.target, label = f.dataset ? f.dataset.busy : null, b = e.submitter;
  if (label && b) { b.textContent = label; f.setAttribute("aria-busy", "true"); }
});

/* Assistant, étape IA : la clé devient obligatoire si aucune n'est enregistrée pour le fournisseur choisi */
(function () {
  var key = document.getElementById("wz-key");
  if (!key) return;
  var saved = JSON.parse(key.dataset.saved || "{}"), tag = document.querySelector("[data-key-saved]");
  document.querySelectorAll("input[name=provider]").forEach(function (r) {
    r.addEventListener("change", function () {
      var has = !!saved[r.value];
      key.required = !has;
      key.placeholder = has ? "Laisse vide pour garder la clé enregistrée" : "Colle ta clé ici";
      if (tag) tag.hidden = !has;
    });
  });
})();

/* Fenêtres de confirmation : [data-open-dialog="id"] ouvre, [data-close-dialog] referme */
(function () {
  document.querySelectorAll("[data-open-dialog]").forEach(function (b) {
    b.addEventListener("click", function () {
      var d = document.getElementById(b.dataset.openDialog);
      if (d && !d.open) d.showModal();
    });
  });
  document.querySelectorAll("[data-close-dialog]").forEach(function (b) {
    b.addEventListener("click", function () { var d = b.closest("dialog"); if (d) d.close(); });
  });
})();

/* Menu du profil : se ferme au clic ailleurs ou avec Échap */
(function () {
  var menu = document.querySelector("[data-menu]");
  if (!menu) return;
  document.addEventListener("click", function (e) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
  });
})();

/* Photo de profil : envoyée dès qu'elle est choisie */
(function () {
  document.querySelectorAll("[data-photo-input]").forEach(function (input) {
    input.addEventListener("change", function () { if (input.files && input.files.length) input.form.submit(); });
  });
})();

/* Anciennes adresses /reglages#profil et /reglages#recherche : ces onglets ont leur propre page */
(function () {
  var root = document.querySelector(".reglages[data-page=reglages]");
  var h = (location.hash || "").slice(1);
  if (root && (h === "profil" || h === "recherche")) location.replace("/" + h);
})();

/* Bouton « Lancer le sourcing » : pourcentage d'avancement en direct (collecte, annonces complètes, notation). */
(function () {
  var forms = Array.prototype.slice.call(document.querySelectorAll("[data-sourcing]"));
  if (!forms.length || !window.fetch) return;
  var timer = null, doneTimer = null;

  function render(st) {
    forms.forEach(function (f) {
      var btn = f.querySelector("[data-sourcing-btn]");
      var text = f.querySelector("[data-sourcing-text]");
      var live = f.querySelector("[data-sourcing-live]");
      if (st.running) {
        f.dataset.state = "running";
        btn.style.setProperty("--p", st.percent);
        text.innerHTML = "";
        var b = document.createElement("b");
        b.textContent = st.percent + " %";
        text.appendChild(document.createTextNode(st.label + " · "));
        text.appendChild(b);
        btn.title = st.detail || "";
        btn.setAttribute("aria-label", st.label + ", " + st.percent + " %. " + (st.detail || ""));
        if (live && Math.floor(st.percent / 25) !== Number(f.dataset.lastQuarter || -1)) {
          f.dataset.lastQuarter = Math.floor(st.percent / 25);
          live.textContent = "Recherche d'offres : " + st.percent + " %";
        }
      } else if (st.done) {
        f.dataset.state = "done";
        btn.style.setProperty("--p", 100);
        text.textContent = "✓ " + (st.detail || "Terminé");
        btn.title = st.long || "";
        btn.setAttribute("aria-label", "Recherche terminée : " + (st.long || st.detail || "") + ". Relancer une recherche");
        if (live) live.textContent = "Recherche terminée. " + (st.long || st.detail || "");
      } else {
        delete f.dataset.state;
        delete f.dataset.lastQuarter;
        btn.style.setProperty("--p", 0);
        text.textContent = f.dataset.idle;
        btn.title = "";
        btn.removeAttribute("aria-label");
      }
    });
  }

  function poll() {
    fetch("/sourcing/progress", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (st) {
        render(st);
        clearTimeout(timer);
        if (st.running) timer = setTimeout(poll, document.hidden ? 10000 : 2000);
        else if (st.done && !doneTimer) doneTimer = setTimeout(function () { doneTimer = null; poll(); }, 20000);
      })
      .catch(function () { clearTimeout(timer); timer = setTimeout(poll, 10000); });
  }

  forms.forEach(function (f) {
    f.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (f.dataset.state === "running") return;
      render({ running: true, percent: 0, label: "Démarrage", detail: "" });
      fetch(f.action, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function () { setTimeout(poll, 800); })
        .catch(function () { f.submit(); });
    });
  });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) poll(); });
  poll();   // une recherche déjà en cours (celle de 7 h 40, ou lancée depuis l'autre page) s'affiche aussi
})();

/* Villes et rayon : ajouter ou retirer une ligne (Ma recherche, assistant de démarrage) */
(function () {
  "use strict";
  document.querySelectorAll("[data-villes]").forEach(function (box) {
    var list = box.querySelector("[data-villes-list]"), tpl = box.querySelector("template[data-villes-tpl]");
    var add = box.querySelector("[data-villes-add]");
    if (!list || !tpl || !add) return;
    add.hidden = false;
    box.querySelectorAll("[data-ville-remove]").forEach(function (b) { b.hidden = false; });
    function changed(el) { el.dispatchEvent(new Event("input", { bubbles: true })); }
    add.addEventListener("click", function () {
      var holder = document.createElement("ul");
      holder.innerHTML = tpl.innerHTML.trim();
      var row = holder.firstElementChild;
      row.querySelector("[data-ville-remove]").hidden = false;
      list.appendChild(row);
      var input = row.querySelector("input[name=ville]");
      input.focus();
      changed(input);
    });
    list.addEventListener("click", function (e) {
      var rm = e.target.closest("[data-ville-remove]");
      if (!rm) return;
      var row = rm.closest("[data-ville-row]");
      var rows = list.querySelectorAll("[data-ville-row]");
      if (rows.length > 1) {
        var next = row.nextElementSibling || row.previousElementSibling;
        row.remove();
        (next.querySelector("input[name=ville]") || add).focus();
        changed(list);
      } else {
        var v = row.querySelector("input[name=ville]");
        v.value = "";
        v.focus();
        changed(v);
      }
    });
  });
})();

/* Assistant, « Ta boîte mail » : seuls les champs du fournisseur choisi (sans JavaScript, tout est visible) */
(function () {
  "use strict";
  var form = document.querySelector("[data-mail-form]");
  if (!form) return;
  var exemples = { gmail: "prenom.nom@gmail.com", outlook: "prenom.nom@outlook.fr", autre: "prenom.nom@orange.fr" };
  function maj() {
    var c = form.querySelector("input[name=provider]:checked");
    var v = c ? c.value : "gmail";
    form.querySelectorAll("[data-pour]").forEach(function (el) {
      el.hidden = el.getAttribute("data-pour").split(" ").indexOf(v) < 0;
    });
    var mail = form.querySelector("input[name=mail_address]");
    if (mail) mail.placeholder = exemples[v] || "";

    var lbl = form.querySelector("[data-mpwd-label]");
    if (lbl) lbl.textContent = v === "gmail" ? "Mot de passe d’application" : "Mot de passe";
  }
  form.addEventListener("change", function (e) { if (e.target.name === "provider") maj(); });
  maj();
})();

/* Assistant, étape « Tes sources d'offres » : les pays acceptés du VIE ne s'affichent que si l'interrupteur
   est coché (sans JavaScript, le bloc reste visible) */
(function () {
  "use strict";
  var bloc = document.querySelector("[data-vie-pays]");
  if (!bloc) return;
  var form = bloc.closest("form");
  var caseVie = form && form.querySelector("input[name=vie_actif]");
  if (!caseVie) return;
  function maj() { bloc.hidden = !caseVie.checked; }
  caseVie.addEventListener("change", maj);
  maj();
})();

/* Pastille des notifications non lues : rafraîchie toutes les minutes */
(function () {
  "use strict";
  var badge = document.querySelector("[data-notif-badge]");
  if (!badge || !window.fetch) return;
  function maj() {
    if (document.hidden) return;
    fetch("/notifications/compte", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        var n = d.non_lues || 0;
        badge.hidden = n === 0;
        badge.lastChild.textContent = n < 100 ? String(n) : "99+";
      })
      .catch(function () {});
  }
  setInterval(maj, 60000);
  document.addEventListener("visibilitychange", maj);
})();

/* Fiche de l'offre : envoi de la candidature suivi en direct (étapes, durée, puis résultat) */
(function () {
  "use strict";
  var box = document.querySelector("[data-envoi]");
  if (!box || !window.fetch) return;
  var id = box.getAttribute("data-envoi");
  var list = box.querySelector("[data-envoi-etapes]"), texte = box.querySelector("[data-envoi-texte]");
  var duree = box.querySelector("[data-envoi-duree]"), live = box.querySelector("[data-envoi-live]");
  var titre = document.title, timer = null, dernier = "", fini = false;

  function rendre(st) {
    duree.textContent = st.secondes != null ? "· " + (st.secondes < 60 ? st.secondes + " s" :
      Math.floor(st.secondes / 60) + " min " + String(st.secondes % 60).padStart(2, "0")) : "";
    if (st.etapes.length) {
      list.hidden = false;
      list.innerHTML = "";
      st.etapes.forEach(function (t, i) {
        var li = document.createElement("li");
        var enCours = i === st.etapes.length - 1 && st.en_cours;
        li.className = enCours ? "is-now" : "is-done";
        if (enCours) li.setAttribute("aria-current", "step");
        li.textContent = t;
        list.appendChild(li);
      });
      texte.textContent = st.en_cours ? "Cette fiche se met à jour toute seule. Tu peux changer d’onglet : tu seras prévenu."
                                      : "Enregistrement du résultat…";
      var derniere = st.etapes[st.etapes.length - 1];
      if (derniere !== dernier) { dernier = derniere; live.textContent = derniere; }
    }
  }

  function terminer(st) {
    fini = true;
    var msg = st.envoyee ? "Candidature envoyée" : st.bloque ? "L’envoi n’est pas parti" : "Envoi terminé : à vérifier";
    live.textContent = msg + (st.compte_rendu ? ". " + st.compte_rendu : "");
    if (document.hidden) {
      document.title = (st.envoyee ? "✓ " : "⚠ ") + msg + " · " + titre;   // visible dans l'onglet
      document.addEventListener("visibilitychange", function () { if (!document.hidden) location.reload(); });
    } else {
      setTimeout(function () { location.reload(); }, 600);
    }
  }

  function suivre() {
    fetch("/offers/" + id + "/envoi", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function (st) {
        rendre(st);
        if (st.fini || st.bloque) return terminer(st);
        timer = setTimeout(suivre, document.hidden ? 5000 : 2000);
      })
      .catch(function () { timer = setTimeout(suivre, 8000); });
  }
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && !fini) { clearTimeout(timer); suivre(); }
  });
  suivre();
})();
