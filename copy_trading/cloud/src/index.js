// Astro Copy Trading — version Cloudflare (tourne 24 h/24, PC eteint).
//
// Worker  : recoit les clics Telegram (webhook) et les signaux du watcher.
// Copieur : un objet durable unique qui garde l'etat, parle a Bitunix et
//           rafraichit en direct les cartes (alarme toutes les ~4 s tant
//           qu'une proposition ou une position est ouverte).
//
// Deux sujets dans le groupe : 📈 Trades d'Astro / 💼 Mes trades.
import { DurableObject } from "cloudflare:workers";
import * as L from "./lib.js";

const { h, px, qt, pct, baseDe, symboleDe, bouton, g } = L;
// Tous les montants affichés en USDT.
const usd = (x, signe = false) => L.usd(x, signe).replace(" $", " USDT");
function avecVersion(url, init = {}) {
  return new Request(url, { ...init, headers: { ...(init.headers || {}), "x-version": VERSION } });
}

// Version du code : le Worker l'envoie à l'objet durable, qui se relance s'il tourne
// encore sur une version précédente (sinon il peut garder l'ancien code des minutes).
const VERSION = "2026-12-19.1";
const ACTIVES = ["proposee", "montant", "confirmation"];

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const stub = env.COPIEUR.get(env.COPIEUR.idFromName("copieur-3"));
    if (req.method === "POST" && url.pathname === "/telegram") {
      if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.COPY_SECRET) return new Response("non", { status: 403 });
      return stub.fetch(avecVersion("https://do/telegram", { method: "POST", body: await req.text() }));
    }
    if (req.method === "POST" && url.pathname === "/signal") {
      if (req.headers.get("Authorization") !== "Bearer " + env.COPY_SECRET) return new Response("non", { status: 403 });
      return stub.fetch(avecVersion("https://do/signal", { method: "POST", body: await req.text() }));
    }
    if (url.pathname === "/sante") return stub.fetch(avecVersion("https://do/sante"));
    if (url.pathname === "/adopter" && url.searchParams.get("cle") === env.COPY_SECRET)
      return stub.fetch(avecVersion("https://do/adopter", { method: "POST", body: JSON.stringify(Object.fromEntries(url.searchParams)) }));
    if (url.pathname === "/nettoyer" && url.searchParams.get("cle") === env.COPY_SECRET)
      return stub.fetch(avecVersion("https://do/nettoyer", { method: "POST" }));
    if (url.pathname === "/installer" && url.searchParams.get("cle") === env.COPY_SECRET) {
      // Branche le webhook Telegram sur ce Worker.
      const r = await fetch("https://api.telegram.org/bot" + env.TELEGRAM_BOT_TOKEN + "/setWebhook", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url.origin + "/telegram", secret_token: env.COPY_SECRET,
                               allowed_updates: ["message", "callback_query"], drop_pending_updates: true }) });
      const webhook = await r.json();
      // Installe aussi le groupe tout de suite (sujets + messages d'accueil).
      const chat = url.searchParams.get("chat");
      let groupe = null;
      if (chat) groupe = await (await stub.fetch(avecVersion("https://do/installer", { method: "POST", body: chat }))).text();
      return Response.json({ webhook, groupe });
    }
    return new Response("Astro Copy Trading");
  },
};

// ── Bitunix ──────────────────────────────────────────────────
class Bitunix {
  constructor(env, simulation) {
    this.k = env.BITUNIX_API_KEY; this.s = env.BITUNIX_API_SECRET;
    this.base = (env.BITUNIX_BASE_URL || "https://fapi.bitunix.com").replace(/\/$/, "");
    this.simulation = !!simulation;
  }
  async appel(methode, chemin, query = {}, body = null, signe = true) {
    const q = Object.fromEntries(Object.entries(query).map(([k, v]) => [k, String(v)]));
    const cles = Object.keys(q).sort();
    let url = this.base + chemin;
    if (cles.length) url += "?" + cles.map(k => k + "=" + encodeURIComponent(q[k])).join("&");
    const corps = body === null ? "" : JSON.stringify(body);
    const entetes = { language: "en-US", "Content-Type": "application/json" };
    if (signe) {
      const nonce = crypto.randomUUID().replace(/-/g, "");
      const ts = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14);
      entetes["api-key"] = this.k; entetes.nonce = nonce; entetes.timestamp = ts;
      entetes.sign = await L.signer(this.k, this.s, cles.map(k => k + q[k]).join(""), corps, nonce, ts);
    }
    let r;
    try { r = await fetch(url, { method: methode, headers: entetes, body: body === null ? undefined : corps }); }
    catch (e) { throw new Error("réseau Bitunix : " + e.message); }
    const texte = await r.text();
    if (!r.ok) throw new Error("Bitunix HTTP " + r.status + " : " + texte.slice(0, 200));
    let env;
    try { env = JSON.parse(texte); } catch { throw new Error("réponse Bitunix illisible"); }
    if (env.code !== 0) throw new Error((env.msg || "erreur") + " (code " + env.code + ")");
    return env.data;
  }
  async ecrire(chemin, body) {
    if (this.simulation) { console.log("[SIMULATION]", chemin, JSON.stringify(body)); return { orderId: "SIMU-" + crypto.randomUUID().slice(0, 8) }; }
    return this.appel("POST", chemin, {}, body);
  }
  async solde() {
    let d = await this.appel("GET", "/api/v1/futures/account", { marginCoin: "USDT" });
    if (Array.isArray(d)) d = d[0] || {};
    return Number(d.available || 0);
  }
  async paire(sym, cache) {
    const c = cache[sym];
    if (c && Date.now() - c.t < 3600e3) return c;
    const lst = await this.appel("GET", "/api/v1/futures/market/trading_pairs", { symbols: sym }, null, false) || [];
    const b = lst.find(x => x.symbol === sym);
    if (!b) throw new Error("paire " + sym + " introuvable sur Bitunix");
    const p = { pas: 10 ** -Number(b.basePrecision || 0), tick: 10 ** -Number(b.quotePrecision || 0),
                min: Number(b.minTradeVolume || 0), levMax: Number(b.maxLeverage || 1), t: Date.now() };
    cache[sym] = p;
    return p;
  }
  async prix(sym) {
    const lst = await this.appel("GET", "/api/v1/futures/market/tickers", { symbols: sym }, null, false) || [];
    const t = lst.find(x => x.symbol === sym);
    if (!t) throw new Error("pas de prix pour " + sym);
    return Number(t.markPrice || 0);
  }
  positions() { return this.appel("GET", "/api/v1/futures/position/get_pending_positions"); }
  async ordres() {
    const d = await this.appel("GET", "/api/v1/futures/trade/get_pending_orders", { limit: 100 });
    return Array.isArray(d) ? d : (d?.orderList || []);
  }
  async tpsl(sym) {
    const d = await this.appel("GET", "/api/v1/futures/tpsl/get_pending_orders", sym ? { symbol: sym, limit: 100 } : { limit: 100 });
    return Array.isArray(d) ? d : (d?.orderList || d?.list || []);
  }
  async margeIsolee(sym) {
    try { await this.ecrire("/api/v1/futures/account/change_margin_mode", { symbol: sym, marginCoin: "USDT", marginMode: "ISOLATION" }); } catch {}
  }
  levier(sym, lev) { return this.ecrire("/api/v1/futures/account/change_leverage", { symbol: sym, leverage: lev, marginCoin: "USDT" }); }
  async marche(sym, cote, qte, stop = null, reduce = false) {
    const b = { symbol: sym, side: cote, orderType: "MARKET", qty: L.txt(qte), reduceOnly: reduce };
    if (stop) Object.assign(b, { slPrice: L.txt(stop), slStopType: "MARK_PRICE", slOrderType: "MARKET" });
    return (await this.ecrire("/api/v1/futures/trade/place_order", b))?.orderId || "";
  }
  async limiteReduce(sym, cote, qte, prix) {
    return (await this.ecrire("/api/v1/futures/trade/place_order",
      { symbol: sym, side: cote, orderType: "LIMIT", qty: L.txt(qte), price: L.txt(prix), reduceOnly: true, effect: "GTC" }))?.orderId || "";
  }
  annuler(sym, id) { return this.ecrire("/api/v1/futures/trade/cancel_orders", { symbol: sym, orderList: [{ orderId: String(id) }] }); }
  fermer(pid) { return this.ecrire("/api/v1/futures/trade/flash_close_position", { positionId: String(pid) }); }
  // Stop unique sur TOUTE la position (après un ajout, l'ancien stop ne couvre que
  // la première quantité) : on annule les stops existants et on pose un stop de position.
  async stopPosition(sym, pid, prix) {
    const ordres = (await this.tpsl(sym)).filter(o => String(o.positionId) === String(pid) && o.slPrice && o.slPrice !== "0");
    for (const o of ordres) {
      try { await this.ecrire("/api/v1/futures/tpsl/cancel_order", { symbol: sym, orderId: String(o.id) }); } catch {}
    }
    return this.ecrire("/api/v1/futures/tpsl/position/place_order", { symbol: sym, positionId: String(pid), slPrice: L.txt(prix), slStopType: "MARK_PRICE" });
  }

  async deplacerStop(sym, pid, prix) {
    // Le stop pose a l'entree vit dans les ordres TP/SL de la position.
    const ordres = (await this.tpsl(sym)).filter(o => String(o.positionId) === String(pid) && o.slPrice);
    if (!ordres.length)
      return this.ecrire("/api/v1/futures/tpsl/position/place_order", { symbol: sym, positionId: String(pid), slPrice: L.txt(prix), slStopType: "MARK_PRICE" });
    for (const o of ordres) {
      const b = { orderId: String(o.id), slPrice: L.txt(prix), slStopType: "MARK_PRICE" };
      for (const k of ["slQty", "slOrderType", "tpPrice", "tpStopType", "tpOrderType", "tpOrderPrice", "tpQty"])
        if (o[k] !== undefined && o[k] !== null && o[k] !== "" && o[k] !== "0") b[k] = String(o[k]);
      b.slOrderType = b.slOrderType || "MARKET";
      await this.ecrire("/api/v1/futures/tpsl/modify_order", b);
    }
  }
}

// ── Copieur (objet durable) ──────────────────────────────────
export class Copieur extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.env = env;
    this.cfg = {
      proprio: String(env.PROPRIETAIRE || ""),
      risques: String(env.COPY_RISQUES || "10,20,30,50,100").split(",").map(Number).filter(x => x > 0),
      fraisInclus: env.COPY_FRAIS_INCLUS !== "0",
      bePart: Number(env.COPY_BE_PART || 50) / 100,
      offreMin: Number(env.COPY_OFFRE_MIN || 30),
      simulation: env.COPY_SIMULATION === "1",
      budget: Number(env.COPY_EDITIONS_MIN || 17),
      // Entrée partielle (sans vrai stop d'Astro) : stop à 3 % du prix, levier plafonné
      // pour que la liquidation reste loin et que les ajouts suivants tiennent.
      partielPct: Number(env.COPY_PARTIEL_PCT || 3) / 100,
      partielLev: Number(env.COPY_PARTIEL_LEV || 10),
    };
    this.bx = new Bitunix(env, this.cfg.simulation);
    // L'état est chargé AVANT tout évènement : deux requêtes arrivant en même temps sur un
    // objet endormi chargeaient chacune leur copie, et la seconde écrasait la première
    // (cartes de position envoyées en double).
    ctx.blockConcurrencyWhile(() => this.charger());
    this.prixCache = {};
    this.paires = {};
    this.editions = [];
    this.soldeCache = { t: 0, v: null };
  }

  async charger() {
    if (!this.e) {
      this.e = (await this.ctx.storage.get("e")) || {};
      for (const [k, v] of [["chat", ""], ["sujets", {}], ["offres", {}], ["copies", {}], ["cartes", {}],
                            ["tests", {}], ["saisies", {}], ["compteur", 0], ["vus", []]])
        if (this.e[k] === undefined) this.e[k] = v;
    }
  }
  sauver() { return this.ctx.storage.put("e", this.e); }
  id() { this.e.compteur += 1; return String(this.e.compteur); }

  // Un seul traitement à la fois : l'alarme (suivi des positions) et un clic sur un bouton
  // ne s'entremêlent plus, donc plus de carte réécrite par un état périmé.
  verrou(fn) {
    const avant = this.file || Promise.resolve();
    let fin; this.file = new Promise(r => { fin = r; });
    return avant.then(fn).finally(fin);
  }

  async fetch(req) {
    const v = req.headers.get("x-version");
    if (v && v !== VERSION) { this.ctx.abort("nouvelle version"); }
    return this.verrou(() => this.requete(req));
  }

  async requete(req) {
    await this.charger();
    const url = new URL(req.url);
    try {
      if (url.pathname === "/telegram") await this.traiter(JSON.parse(await req.text()));
      else if (url.pathname === "/signal") await this.signal(JSON.parse(await req.text()));
      else if (url.pathname === "/adopter") {
        // Reprend un groupe déjà installé (sujets existants), sans rien recréer.
        const q = JSON.parse(await req.text());
        this.e.chat = String(q.chat);
        this.e.sujets = { astro: Number(q.astro), trades: Number(q.trades) };
        await this.sauver(); await this.planifier();
        return Response.json(this.e.sujets);
      }
      else if (url.pathname === "/nettoyer") {
        // Efface toutes les offres et les positions de test du groupe.
        for (const o of Object.values(this.e.offres)) await this.effacer(o.message_id);
        this.e.offres = {};
        for (const [pid, c] of Object.entries(this.e.cartes)) if (c.test || pid.startsWith("TEST-")) { await this.effacer(c.message_id); delete this.e.cartes[pid]; }
        for (const [cid, c] of Object.entries(this.e.copies)) if (c.test) delete this.e.copies[cid];
        this.e.tests = {};
        await this.sauver();
        return new Response("ok");
      }
      else if (url.pathname === "/installer") {
        await this.installer(String(await req.text()).trim());
        await this.sauver(); await this.planifier();
        return new Response(JSON.stringify(this.e.sujets));
      }
      else if (url.pathname === "/sante") {
        let solde = null, err = null;
        try { solde = await this.bx.solde(); } catch (e) { err = e.message; }
        return Response.json({ ok: true, code: VERSION, groupe: !!this.e.chat, sujets: Object.keys(this.e.sujets),
                               bitunix: err ? "ERREUR : " + err : "ok", solde, simulation: this.cfg.simulation,
                               offres: Object.values(this.e.offres).filter(o => ACTIVES.includes(o.etape)).length,
                               positions: Object.keys(this.e.cartes).length });
      }
    } catch (e) { console.log("[erreur]", e.stack || e.message); }
    await this.sauver();
    await this.planifier();
    return new Response("ok");
  }

  async alarm() { return this.verrou(() => this.tic()); }

  async tic() {
    await this.charger();
    try {
      await this.rafraichirOffres();
      if (this.e.chat) await this.suivre();
    } catch (e) { console.log("[alarme]", e.stack || e.message); }
    await this.sauver();
    await this.planifier();
  }

  async planifier() {
    const actif = Object.values(this.e.offres).some(o => ACTIVES.includes(o.etape)) || Object.keys(this.e.cartes).length;
    // Rien d'ouvert : un coup d'oeil par minute suffit (positions prises dans l'app).
    await this.ctx.storage.setAlarm(Date.now() + (actif ? 4000 : (this.e.chat ? 60000 : 3600e3)));
  }

  // ── utilitaires ──
  heure() { return new Date().toLocaleTimeString("fr-FR", { timeZone: "Europe/Paris" }); }
  async prix(sym) {
    const c = this.prixCache[sym];
    if (c && Date.now() - c.t < 1500) return c.v;
    try { const v = await this.bx.prix(sym); this.prixCache[sym] = { t: Date.now(), v }; return v; }
    catch (e) { console.log("[prix]", e.message); return c?.v || null; }
  }
  async solde(frais = false) {
    if (this.soldeCache.v === null || Date.now() - this.soldeCache.t > (frais ? 2000 : 20000)) {
      try { this.soldeCache = { t: Date.now(), v: await this.bx.solde() }; } catch (e) { console.log("[solde]", e.message); }
    }
    return this.soldeCache.v;
  }
  paire(sym) { return this.bx.paire(sym, this.paires); }
  bxPour(test) { return test && !this.bx.simulation ? new Bitunix(this.env, true) : this.bx; }

  async tg(methode, params) {
    const r = await fetch("https://api.telegram.org/bot" + this.env.TELEGRAM_BOT_TOKEN + "/" + methode, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(params) });
    const j = await r.json().catch(() => ({}));
    if (!j.ok && !String(j.description || "").includes("not modified")) {
      if (j.parameters?.retry_after) this.pause = Date.now() + j.parameters.retry_after * 1000;
      console.log("[telegram]", methode, j.description);
    }
    return j.ok ? j.result : null;
  }
  budget() {
    const now = Date.now();
    this.editions = this.editions.filter(t => now - t < 60000);
    return this.editions.length < this.cfg.budget && !(this.pause > now);
  }
  async editer(mid, texte, boutons = [], photo = false, force = false) {
    if (!mid || (!force && !this.budget())) return;
    this.editions.push(Date.now());
    const p = { chat_id: this.e.chat, message_id: mid, parse_mode: "HTML", reply_markup: { inline_keyboard: boutons || [] } };
    if (photo) await this.tg("editMessageCaption", { ...p, caption: texte });
    else await this.tg("editMessageText", { ...p, text: texte, disable_web_page_preview: true });
  }
  async envoyer(sujet, texte, { boutons, photo, reponseA, saisie } = {}) {
    if (!this.e.chat) return null;
    const p = { chat_id: this.e.chat, parse_mode: "HTML" };
    if (this.e.sujets[sujet]) p.message_thread_id = this.e.sujets[sujet];
    if (saisie) p.reply_markup = { force_reply: true, selective: true };
    else if (boutons) p.reply_markup = { inline_keyboard: boutons };
    if (reponseA) p.reply_parameters = { message_id: reponseA, allow_sending_without_reply: true };
    this.editions.push(Date.now());
    if (photo) {
      const r = await this.tg("sendPhoto", { ...p, photo, caption: texte });
      if (r) return r.message_id;
    }
    const r = await this.tg("sendMessage", { ...p, text: texte, disable_web_page_preview: true });
    return r ? r.message_id : null;
  }
  effacer(...mids) { return Promise.all(mids.filter(Boolean).map(m => this.tg("deleteMessage", { chat_id: this.e.chat, message_id: m }))); }
  async demander(sujet, question, saisie) {
    const mid = await this.envoyer(sujet, question, { saisie: true });
    if (mid) this.e.saisies[String(mid)] = { ...saisie, cree: Date.now() };
  }

  // ── installation ──
  async installer(chat) {
    this.e.chat = chat;
    let sujets = this.e.chatSujets === chat ? { ...this.e.sujets } : {};
    let forum = true;
    for (const [cle, nom, couleur] of [["astro", "Trades d'Astro", 0x6FB9F0], ["trades", "Mes trades", 0x8EEE98]]) {
      if (sujets[cle]) continue;
      const r = await this.tg("createForumTopic", { chat_id: chat, name: nom, icon_color: couleur });
      if (r?.message_thread_id) sujets[cle] = r.message_thread_id; else forum = false;
    }
    if (!forum) sujets = {};
    this.e.sujets = sujets; this.e.chatSujets = chat;
    const sol = await this.solde(true);
    const intro = "<b>Astro Copy Trading</b> est branché.\n\nSolde futures disponible   <b>" + (sol === null ? "illisible" : usd(sol)) + "</b>"
      + (this.cfg.simulation ? "\n🧪 Mode simulation : aucun ordre réel." : "");
    if (forum) {
      await this.tg("sendMessage", { chat_id: chat, parse_mode: "HTML", text: intro
        + "\n\n📈 <b>Trades d'Astro</b> : ses trades, avec le bouton pour entrer.\n💼 <b>Mes trades</b> : tes positions en direct, et de quoi les gérer."
        + "\n\n/test — essai sur son dernier trade, sans ordre réel" });
      await this.envoyer("astro", "Ici arrivent les trades d'Astro. Tu choisis d'entrer ou non, et combien tu risques.");
      await this.envoyer("trades", "Ici, une carte par position ouverte sur Bitunix, mise à jour en direct.\nSL, TP, break-even, clôture : tout se fait avec les boutons.");
    } else {
      await this.tg("sendMessage", { chat_id: chat, parse_mode: "HTML", text: intro
        + "\n\nPour séparer Trades d'Astro et Mes trades : active les <b>Sujets</b> du groupe, mets-moi <b>administrateur</b> (droit « Gérer les sujets »), puis renvoie /start." });
    }
  }

  // ── signaux du watcher ──
  async signal(s) {
    if (s.test) { delete s.test; return this.proposer({ ...s, recu: Date.now() }, true); }   // essai, rien d'enregistré
    const tid = String(s.tweet_id || "");
    if (!tid || this.e.vus.includes(tid)) return;
    this.e.vus = [...this.e.vus, tid].slice(-300);
    s.recu = Date.now();
    // Entrée sans SL lisible (Astro n'a donné ni SL ni prix d'entrée chiffré) : SL estimé
    // à 0,9 % du prix actuel, affiché « ~ » comme les autres SL estimés.
    if (s.statut === "ouverture" && !Number(s.stop) && ["long", "short"].includes(s.sens)) {
      const live = await this.prix(symboleDe(s.ticker));
      if (live) {
        const p = await this.paire(symboleDe(s.ticker)).catch(() => null);
        const brut = live * (1 + (s.sens === "long" ? -1 : 1) * 0.009);
        s.stop = p ? L.calerLoin(brut, p.tick, s.sens) : Math.round(brut);
        s.stop_source = "estime";
        if (!Number(s.entree)) s.entree = live;
      }
    }
    // Seules les vraies entrées (Astro est rentré) sont proposées ; « à venir » et prédictions ignorés.
    this.e.dernier = s.stop && s.statut === "ouverture" ? s : (this.e.dernier || null);
    if (s.statut === "ouverture" && s.stop) await this.proposer(s);
    else if (["en_cours", "cloture"].includes(s.statut)) await this.clotureAstro(s);
  }

  // ══ 📈 TRADES D'ASTRO ═════════════════════════════════════
  async proposer(s, test = false) {
    if (!this.e.chat) return;
    const o = { id: this.id(), signal: s, etape: "proposee", cree: Date.now(), risque: null,
                frais: this.cfg.fraisInclus, photo: !!s.image, test, message_id: null };
    const [texte, boutons] = await this.carteOffre(o);
    o.message_id = await this.envoyer("astro", texte, { boutons, photo: s.image || null });
    this.e.offres[o.id] = o;
  }

  // Titre + échelle de prix triée du plus haut au plus bas, comme sur le graphique :
  // short → stop, entrée, TP ; long → TP, entrée, stop. Le prix actuel se place à son rang.
  titre(sens, sym, extra = "") {
    return (sens === "long" ? "🟢" : "🔴") + " <b>" + h(baseDe(sym)) + "  " + String(sens || "").toUpperCase() + "</b>" + extra;
  }

  // Montant d'une quantité en USDT (taille notionnelle au prix donné).
  usdt(qte, prix) { const v = Number(qte) * Number(prix); return (v >= 100 ? L.usd(v).replace(/,\d\d \$$/, "") : L.usd(v).replace(" $", "")) + " USDT"; }

  echelle(niveaux) {
    const n = niveaux.filter(x => x && x.prix > 0);
    n.sort((a, b) => b.prix - a.prix);
    return n.map(x => x.nom + " : <b>" + x.texte + " $</b>" + (x.note ? "  <i>(" + x.note + ")</i>" : "")).join("\n");
  }

  resumeDe(s) {
    const a = String(s.alerte || "").trim().split("\n\n");
    if (a.length >= 3) return a.slice(1, -1).join("\n\n");
    return h(s.resume || "");
  }

  // Parenthèse de l'alerte Astro Alerts pour une ligne ("Entry : 48 828 (chart)" → "chart").
  sourceDe(s, libelle) {
    const tete = String(s.alerte || "").split("\n\n")[0].replace(/<[^>]+>/g, "");
    const l = tete.split("\n").find(x => x.trim().toLowerCase().startsWith(libelle.toLowerCase()));
    const m = l && l.match(/\(([^)]+)\)\s*$/);
    return m ? m[1].replace(/^est\./, "estimé") : "";
  }

  niveauxOffre(s, live) {
    const n = [];
    const e = Number(s.entree) || Number(String(s.zone_entree || "").replace(/[^0-9.]+/g, " ").trim().split(" ")[0]);
    if (s.stop) n.push({ nom: "SL", prix: Number(s.stop), texte: (s.stop_source === "estime" ? "~" : "") + px(s.stop),
                         note: this.sourceDe(s, "Stop") || ({ estime: "estimé 0,9 %", chart: "chart" }[s.stop_source] || "") });
    if (e) n.push({ nom: "Entry", prix: e, texte: s.entree ? px(s.entree) : h(s.zone_entree), note: this.sourceDe(s, "Entry") });
    return n;
  }

  soldeOffre(o, sol) { return o.test && (sol || 0) < 1 ? 100 : sol; }

  // Position déjà ouverte sur ce ticker et ce sens (l'offre devient un ajout).
  positionOuverte(o) {
    const sym = symboleDe(o.signal.ticker), sens = o.signal.sens;
    for (const [pid, c] of Object.entries(this.e.cartes))
      if (c.dernier && c.symbole === sym && c.sens === sens && !!c.test === !!o.test && c.dernier.qte > 0) return { ...c.dernier, pid };
    return null;
  }

  // Stop utilisé pour cette entrée : celui d'Astro, ou 3 % du prix en entrée partielle
  // (jamais plus près que le stop déjà en place sur la position).
  stopOffre(o, live) {
    const s = o.signal;
    // SL choisi par toi : prix exact, ou % du prix actuel.
    if (o.sl?.prix > 0) return o.sl.prix;
    if (o.sl?.pct > 0 && live) return live * (1 + (s.sens === "long" ? -1 : 1) * o.sl.pct / 100);
    if (o.mode !== "partiel") return Number(s.stop);
    const sg = s.sens === "long" ? -1 : 1;
    let st = live * (1 + sg * this.cfg.partielPct);
    const pos = this.positionOuverte(o);
    if (pos?.stop) st = s.sens === "long" ? Math.min(st, pos.stop) : Math.max(st, pos.stop);
    return st;
  }

  async devisOffre(o, live) {
    const s = o.signal, sym = symboleDe(s.ticker), sens = s.sens;
    if (!live) return [null, "prix Bitunix indisponible"];
    const pos = this.positionOuverte(o);
    let p, d, stop;
    try {
      p = await this.paire(sym);
      stop = L.caler(this.stopOffre(o, live), p.tick);
      const levMax = pos ? (Number(pos.levier) || p.levMax) : o.mode === "partiel" ? Math.min(p.levMax, this.cfg.partielLev) : p.levMax;
      d = L.devis(sens, live, stop, Number(o.risque), this.soldeOffre(o, await this.solde()) || 0, levMax, o.frais);
      if (pos) d.levier = levMax;
    } catch (e) { return [null, e.message]; }
    const q = L.caler(d.qte, p.pas);
    if (q < p.min || q <= 0) return [null, "risque trop petit : quantité minimale " + qt(p.min) + " " + baseDe(sym)];
    d.qte = q; d.stop = stop;
    if (pos) {
      // Ajout : même levier que la position, liquidation de l'ensemble au-delà du stop.
      const qT = pos.qte + q, avg = (pos.qte * pos.entree + q * live) / qT;
      const liq = L.liquidation(sens, avg, d.levier);
      if (sens === "long" ? liq >= stop : liq <= stop)
        return [null, "avec ton levier actuel (" + d.levier + "x), la liquidation tomberait avant le SL"];
      const risqueTotal = Math.max(0, qT * (sens === "long" ? avg - stop : stop - avg) + qT * L.TAKER * (avg + stop));
      d.ajout = { pid: pos.pid, qT, avg, risqueTotal };
      d.marge = q * live / d.levier;
    }
    // TP break-even : toujours calculé depuis l'entrée réelle et le SL de CETTE entrée
    // (0,9 % ou chart, ou 3 % en partielle). Sur un ajout : recalculé sur la position
    // entière (entry moyenne, quantité totale, nouveau SL).
    let be = null;
    if (o.mode !== "partiel" || pos) {
      const [e0, q0] = pos ? [d.ajout.avg, d.ajout.qT] : [live, q];
      be = L.breakEven(sens, e0, stop, q0, this.cfg.bePart, true);
      if (be) { be.prix = L.calerLoin(be.prix, p.tick, sens); be.qte = L.caler(q0 * this.cfg.bePart, p.pas); }
    }
    d.be = be;
    return [d, null];
  }

  // Carte simple : image d'Astro, son titre et sa description, puis Stop / Entry / TP,
  // le prix actuel et la question.
  async carteOffre(o) {
    const s = o.signal, sens = s.sens, sym = symboleDe(s.ticker);
    const live = o.etape === "prise" ? null : await this.prix(sym);
    const tete = this.titre(sens, sym, (s.statut === "intention" ? "   <i>à venir</i>" : "") + (o.test ? "   🧪 <i>TEST</i>" : ""));
    let resume = this.resumeDe(s);
    // Le seul TP posé à l'entrée : le TP break-even (50 % fermés), calculé depuis le prix
    // d'entrée réel (au marché) et le stop d'Astro.
    const niveaux = this.niveauxOffre(s, live);
    const posOuv = this.positionOuverte(o);
    const partiel = (o.mode === "partiel" || o.sl) && live && ["montant", "confirmation"].includes(o.etape);
    if (partiel) {
      const st = this.stopOffre(o, live);
      const k = niveaux.findIndex(x => x.nom === "SL");
      const note = o.sl ? (o.sl.pct ? "choisi, " + g(o.sl.pct) + " % du prix" : "choisi") : "entrée partielle " + g(this.cfg.partielPct * 100) + " %";
      const item = { nom: "SL", prix: st, texte: px(st), note };
      if (k >= 0) niveaux[k] = item; else niveaux.push(item);
    }
    // TP break-even qui correspond au choix en cours : SL d'Astro (Oui) ou SL à 3 %
    // (Entrée partielle) ; sur un ajout, calculé sur toute la position une fois le montant choisi.
    if (live && s.stop) {
      let bp = null;
      if (o.etape === "confirmation") { const [dv] = await this.devisOffre(o, live); bp = dv?.be?.prix || null; }
      if (!bp) {
        const be = L.breakEven(sens, live, this.stopOffre(o, live), 1, this.cfg.bePart, true);
        if (be) { const p = await this.paire(sym).catch(() => null); bp = p ? L.calerLoin(be.prix, p.tick, sens) : be.prix; }
      }
      if (bp) niveaux.push({ nom: "TP break-even (" + g(this.cfg.bePart * 100) + " %)", prix: bp, texte: px(bp) });
    }
    const eA = Number(s.entree) || null;
    const prix = this.echelle(niveaux) + (live ? "\n\nPrix actuel : <b>" + px(live) + " $</b>"
      + (eA ? "  <i>(" + pct((live - eA) / eA * 100) + " vs son entry)</i>" : "") : "");
    const bas = []; let boutons = [];
    const id = o.id;
    if (o.menuSl) {
      bas.push("<b>Où mets-tu ton SL ?</b>  <i>(% du prix actuel, ou prix exact)</i>");
      boutons = [[1, 2, 3, 5].map(v => bouton(v + " %", "i:" + id + ":" + v)),
                 [bouton("Autre %", "i:" + id + ":autre"), bouton("Prix exact", "i:" + id + ":prix")],
                 [bouton(o.sl ? "Reprendre le SL d'origine" : "Retour", "i:" + id + ":" + (o.sl ? "auto" : "retour")),
                  ...(o.sl ? [bouton("Retour", "i:" + id + ":retour")] : [])]];
    } else if (o.sur) {
      // « Non » demande d'abord confirmation : une carte supprimée ne se récupère pas.
      bas.push("<b>Tu es sûr de ne pas entrer ?</b>  <i>(la carte sera supprimée)</i>");
      boutons = [[bouton("Oui, supprimer", "d:" + id), bouton("Retour", "g:" + id)]];
    } else switch (o.etape) {
      case "proposee":
        if (posOuv) bas.push("<i>Tu as déjà un " + sens.toUpperCase() + " " + h(baseDe(sym)) + " ouvert : ça s'ajoutera à ta position.</i>");
        bas.push("<b>Tu entres ?</b>");
        boutons = [[bouton("Oui", "o:" + id), bouton("Entrée partielle", "p:" + id)], [bouton("Non", "n:" + id)]];
        break;
      case "montant": {
        const sol = this.soldeOffre(o, await this.solde());
        const p = await this.paire(sym).catch(() => ({ levMax: 100 }));
        const plafond = Math.min(live ? L.risqueMax(sens, live, this.stopOffre(o, live), sol || 0,
          o.mode === "partiel" ? Math.min(p.levMax, this.cfg.partielLev) : p.levMax) : 0, sol || 0);
        if (o.mode === "partiel" && !o.sl) bas.push("<b>Entrée partielle</b>  <i>(SL à " + g(this.cfg.partielPct * 100) + " % du prix)</i>");
        if (posOuv) bas.push("<i>Ajout à ta position " + sens.toUpperCase() + " " + h(baseDe(sym)) + ".</i>");
        const fictif = o.test && sol === 100 ? "  <i>(fictif, pour le test)</i>" : "";
        const n2 = x => (Math.floor((x || 0) * 100) / 100).toLocaleString("fr-FR", { maximumFractionDigits: 2 }).replace(/\u202f|\u00a0/g, " ");
        bas.push("Solde : <b>" + n2(sol) + " USDT</b>" + fictif + "\nRisque max sur ce trade : <b>" + n2(plafond) + " USDT</b>");
        bas.push(plafond > 0 ? "<b>Combien tu risques ?</b>" : "<b>Pas assez de solde pour entrer.</b> Dépose des USDT sur ton compte futures Bitunix.");
        const choix = this.cfg.risques.filter(r => r <= plafond).map(r => bouton(g(r) + " USDT", "r:" + id + ":" + g(r)));
        for (let i = 0; i < choix.length; i += 3) boutons.push(choix.slice(i, i + 3));
        boutons.push([bouton("Autre montant", "a:" + id), bouton(o.frais ? "Frais inclus ✓" : "Frais non inclus", "f:" + id)]);
        boutons.push([bouton("Changer le SL", "h:" + id)]);
        boutons.push([bouton("Retour", "b:" + id), bouton("Non", "n:" + id)]);
        break;
      }
      case "confirmation": {
        const [d, err] = await this.devisOffre(o, live);
        if (err) {
          bas.push("<b>Impossible :</b> " + h(err.charAt(0).toUpperCase() + err.slice(1)) + ".");
          boutons = [[bouton("Autre montant", "o:" + id), bouton("Changer le SL", "h:" + id)], [bouton("Non", "n:" + id)]];
        } else {
          bas.push((o.mode === "partiel" ? "<b>Entrée partielle</b>\n" : "") + "Risque : <b>" + g(o.risque) + " USDT</b>"
            + (d.ajout ? "\n\nAprès cet ajout :\nSL de la position : <b>" + px(d.stop) + " $</b>\nRisque total : <b>" + usd(d.ajout.risqueTotal) + "</b>" : ""));
          boutons = [[bouton("Entrer", "c:" + id)], [bouton("Changer le montant", "o:" + id), bouton("Changer le SL", "h:" + id)], [bouton("Non", "n:" + id)]];
        }
        break;
      }
      case "envoi": bas.push("<i>Envoi de l'ordre…</i>"); break;
      case "prise": bas.push("<b>" + (o.ajout ? "Ajouté à ta position" : "Entré") + "</b>  ·  risque " + g(o.risque || 0) + " USDT"); break;
      case "echec": bas.push("<b>Ordre refusé :</b> " + h(o.erreur || "")); break;
    }
    const limite = o.photo ? 1024 : 4000;
    const blocs = r => [tete, r, prix, bas.join("\n")].filter(Boolean).join("\n\n");
    const place = limite - blocs("").length - 4;
    if (resume && place < resume.length) {
      if (place > 60) {
        let c = resume.replace(/<[^>]+>/g, "").slice(0, place - 1);
        c = c.slice(0, c.lastIndexOf(" ") > 0 ? c.lastIndexOf(" ") : c.length);
        const amp = c.lastIndexOf("&");
        if (amp > c.length - 8) c = c.slice(0, amp);
        resume = c + "…";
      } else resume = "";
    }
    return [blocs(resume).slice(0, limite), boutons];
  }

  async majOffre(o, force = false) {
    const [t, b] = await this.carteOffre(o);
    await this.editer(o.message_id, t, b, o.photo, force);
  }

  async entrer(o) {
    const s = o.signal, sym = symboleDe(s.ticker), sens = s.sens;
    const live = await this.prix(sym);
    await this.solde(true);
    const [d, err] = await this.devisOffre(o, live);
    if (err) return err;
    const bx = this.bxPour(o.test);
    const [cote, oppose] = sens === "long" ? ["BUY", "SELL"] : ["SELL", "BUY"];
    const stop = d.stop;
    if (d.ajout) return this.ajouter(o, d, live, bx, cote, oppose);
    try {
      await bx.margeIsolee(sym);
      await bx.levier(sym, d.levier);
      await bx.marche(sym, cote, d.qte, stop);
    } catch (e) { return e.message; }
    let beId = "", beErr = "";
    if (d.be && d.be.qte > 0) {
      await new Promise(r => setTimeout(r, 300));
      try { beId = await bx.limiteReduce(sym, oppose, d.be.qte, d.be.prix); } catch (e) { beErr = e.message; }
    }
    const c = { id: this.id(), symbole: sym, sens, qteInit: d.qte, stopInit: stop, risque: d.perte_au_stop, beId, entrees: 1,
                bePrix: d.be?.prix || null, bePris: false, url: s.url, test: !!o.test, position: null, ouvertA: Date.now() };
    if (o.test) {
      const pid = "TEST-" + c.id;
      this.e.tests[pid] = { positionId: pid, symbol: sym, side: sens === "long" ? "LONG" : "SHORT", qty: d.qte,
                            avgOpenPrice: live, leverage: d.levier, margin: d.marge, liqPrice: d.liquidation, sl: stop,
                            tps: d.be ? [{ id: beId, prix: d.be.prix, qte: d.be.qte }] : [], cree: Date.now() };
      c.position = pid;
    }
    this.e.copies[c.id] = c;
    if (beErr) await this.envoyer("trades", "Entré sur " + h(baseDe(sym)) + ", mais le TP break-even a été refusé : " + h(beErr) + "\nAjoute-le avec le bouton « TP break-even ».");
    return null;
  }

  // Ajout à une position ouverte : ordre au marché sans stop attaché, puis un seul stop
  // pour toute la position. Entrée normale (stop d'Astro) : le TP break-even est recalculé
  // sur la position entière.
  async ajouter(o, d, live, bx, cote, oppose) {
    const sym = symboleDe(o.signal.ticker), sens = o.signal.sens, pid = d.ajout.pid;
    try { await bx.marche(sym, cote, d.qte, null); } catch (e) { return e.message; }
    let stopErr = "";
    if (o.test) {
      const t = this.e.tests[pid];
      if (t) { t.qty = d.ajout.qT; t.avgOpenPrice = d.ajout.avg; t.sl = d.stop; t.margin = (t.margin || 0) + d.marge;
               t.liqPrice = L.liquidation(sens, d.ajout.avg, d.levier); }
    } else {
      await new Promise(r => setTimeout(r, 400));
      try { await bx.stopPosition(sym, pid, d.stop); } catch (e) { stopErr = e.message; }
    }
    let c = Object.values(this.e.copies).find(x => x.position === pid);
    if (!c) { c = { id: this.id(), symbole: sym, sens, position: pid, test: !!o.test, entrees: 1, bePris: false, ouvertA: Date.now() }; this.e.copies[c.id] = c; }
    c.entrees = (c.entrees || 1) + 1; c.qteInit = d.ajout.qT; c.stopInit = d.stop; c.risque = d.ajout.risqueTotal;
    // Entrée normale : TP break-even posé/recalculé. Entrée partielle : recalculé seulement
    // s'il y en avait déjà un (sinon on n'en ajoute pas, comme à la première partielle).
    const beActif = !!c.beId && (o.test ? (this.e.tests[pid]?.tps || []).some(x => x.id === c.beId) : true);
    if (d.be && d.be.qte > 0 && (o.mode !== "partiel" || beActif)) {
      // Ancien TP break-even remplacé par celui de la position entière.
      if (c.beId) {
        if (o.test) { const t = this.e.tests[pid]; if (t) t.tps = (t.tps || []).filter(x => x.id !== c.beId); }
        else { try { await bx.annuler(sym, c.beId); } catch {} }
      }
      try {
        c.beId = await bx.limiteReduce(sym, oppose, d.be.qte, d.be.prix); c.bePrix = d.be.prix; c.bePris = false;
        if (o.test && this.e.tests[pid]) (this.e.tests[pid].tps ||= []).push({ id: c.beId, prix: d.be.prix, qte: d.be.qte });
      } catch {}
    }
    o.ajout = true;
    if (stopErr) await this.envoyer("trades", "<b>Attention :</b> ajout fait sur " + h(baseDe(sym)) + ", mais le SL de la position n'a pas pu être posé : "
      + h(stopErr) + "\nPose-le à " + px(d.stop) + " $ dans Bitunix.");
    return null;
  }

  // ══ 💼 MES TRADES ═════════════════════════════════════════
  async lirePositions() {
    let reelles = [], tpsl = [], ordres = [];
    try { [reelles, tpsl, ordres] = await Promise.all([this.bx.positions(), this.bx.tpsl(), this.bx.ordres()]); }
    catch (e) { console.log("[suivi]", e.message); return null; }
    const lst = [];
    for (const p of reelles || []) {
      const pid = String(p.positionId), sym = p.symbol;
      const fermeture = ["LONG", "BUY"].includes(String(p.side).toUpperCase()) ? "SELL" : "BUY";
      const stops = tpsl.filter(o => String(o.positionId) === pid && o.slPrice && o.slPrice !== "0").map(o => Number(o.slPrice));
      const tps = ordres.filter(o => o.symbol === sym && o.reduceOnly && String(o.side).toUpperCase() === fermeture && String(o.orderType).toUpperCase() === "LIMIT")
        .map(o => ({ id: String(o.orderId), prix: Number(o.price || 0), qte: Number(o.qty || 0) }))
        .concat(tpsl.filter(o => String(o.positionId) === pid && o.tpPrice && o.tpPrice !== "0")
          .map(o => ({ id: "tpsl-" + o.id, prix: Number(o.tpPrice), qte: Number(o.tpQty || 0) })));
      lst.push(this.normaliser(p, stops, tps, false));
    }
    for (const t of Object.values(this.e.tests)) {
      const live = await this.prix(t.symbol);
      const s = t.side === "LONG" ? 1 : -1;
      lst.push(this.normaliser({ ...t, unrealizedPNL: s * ((live || t.avgOpenPrice) - t.avgOpenPrice) * t.qty },
                               t.sl ? [t.sl] : [], t.tps || [], true));
    }
    return lst;
  }

  normaliser(p, stops, tps, test) {
    const sens = ["LONG", "BUY"].includes(String(p.side).toUpperCase()) ? "long" : "short";
    const f = k => Number(p[k] || 0) || 0;
    return { pid: String(p.positionId), symbole: p.symbol, sens, qte: f("qty"), entree: f("avgOpenPrice"),
             pnl: f("unrealizedPNL"), marge: f("margin"), levier: p.leverage, liq: f("liqPrice"),
             stop: stops.length ? (sens === "long" ? Math.max(...stops) : Math.min(...stops)) : null,
             tps: [...tps].sort((a, b) => sens === "long" ? a.prix - b.prix : b.prix - a.prix), test };
  }

  copieDe(pos) {
    const cs = Object.values(this.e.copies);
    let c = cs.find(c => c.position === pos.pid);
    if (c) return c;
    c = cs.find(c => !c.position && !c.test && c.symbole === pos.symbole && c.sens === pos.sens && Date.now() - c.ouvertA < 600e3);
    if (c) c.position = pos.pid;
    return c || null;
  }

  // Perte si le stop est touché, frais d'entrée et de sortie inclus (0 si le stop est déjà en gain).
  risqueRestant(pos) {
    if (!pos.stop || !pos.entree) return null;
    const perte = pos.qte * (pos.sens === "long" ? pos.entree - pos.stop : pos.stop - pos.entree) + pos.qte * (pos.entree + pos.stop) * L.TAKER;
    return Math.max(0, perte);
  }

  async cartePosition(pos, carte) {
    const live = await this.prix(pos.symbole);
    const l = [this.titre(pos.sens, pos.symbole, pos.test ? "   🧪 <i>TEST</i>" : "")];
    const n = [];
    // Distance du stop au prix actuel, en % (négatif si le prix a déjà passé le stop).
    const dStop = pos.stop && live ? (pos.sens === "long" ? live - pos.stop : pos.stop - live) / live * 100 : null;
    if (pos.stop) n.push({ nom: "SL", prix: pos.stop, texte: px(pos.stop),
                           note: dStop === null ? "" : pct(dStop, false) + " du prix actuel" });
    const nE = this.copieDe(pos)?.entrees || 1;
    if (pos.entree) n.push({ nom: nE > 1 ? "Entry moyenne (" + nE + " entrées)" : "Entry", prix: pos.entree, texte: px(pos.entree) });
    // TP : le break-even porte son nom, les autres sont numérotés TP1, TP2… du plus
    // proche au plus loin de l'entrée. Entre parenthèses : ce que ce TP rapporte (frais déduits).
    const bePrix = this.copieDe(pos)?.bePrix || carte.bePrix;
    const sg = pos.sens === "long" ? 1 : -1;
    const estBe = t => bePrix && Math.abs(t.prix - bePrix) < 1e-9 * bePrix + 1e-9;
    const gainTp = t => t.qte * sg * (t.prix - pos.entree) - t.qte * pos.entree * L.TAKER - t.qte * t.prix * L.MAKER;
    // Part fermée : la quantité est arrondie au pas de Bitunix (0,0001 BTC), donc une moitié
    // peut faire 49 %. On affiche la part ronde visée quand l'écart tient dans un pas.
    const pas = (await this.paire(pos.symbole).catch(() => ({ pas: 0 }))).pas || 0;
    const part = t => {
      if (!t.qte || !pos.qte) return "";
      const rond = [25, 50, 75, 100].find(c => Math.abs(c / 100 * pos.qte - t.qte) <= pas + 1e-12);
      return " (" + g(rond || Math.round(t.qte / pos.qte * 100)) + " %)";
    };
    // Les TP vont tout en bas de la carte, numérotés du plus proche au plus loin de l'entrée.
    let k = 0;
    const lignesTp = [...pos.tps].sort((a, b) => sg * (a.prix - b.prix)).slice(0, 5).map(t => {
      const note = [estBe(t) ? "break-even" : "", pos.entree && t.qte ? L.usd(gainTp(t), true) : ""].filter(Boolean).join(", ");
      return "TP" + (++k) + part(t) + " : <b>" + px(t.prix) + " $</b>" + (note ? "  <i>(" + note + ")</i>" : "");
    });
    l.push("\n" + this.echelle(n));
    const ligneP = [];
    if (live) ligneP.push("Prix actuel : <b>" + px(live) + " $</b>"
      + (pos.entree ? "  <i>(" + pct(sg * (live - pos.entree) / pos.entree * 100) + ")</i>" : ""));
    ligneP.push("PnL : <b>" + L.usd(pos.pnl, true) + "</b>");
    l.push("\n" + ligneP.join("\n"));
    const r = this.risqueRestant(pos);
    l.push("\nRisque : <b>" + (r === null ? "aucun SL" : r === 0 ? "0 $</b>  <i>(SL en gain)</i><b>" : L.usd(r)) + "</b>");
    if (lignesTp.length) l.push("\n" + lignesTp.join("\n"));
    const a = carte.action || {}, pid = pos.pid;
    let boutons;
    if (a.type === "fermer") {
      const p = await this.paire(pos.symbole).catch(() => ({ pas: 0 }));
      const q = a.part >= 100 ? pos.qte : L.caler(pos.qte * a.part / 100, p.pas);
      l.push("\n<b>" + (a.part >= 100 ? "Tout fermer" : "Fermer " + g(a.part) + " % de la position") + " ?</b>\n" + this.bilan(pos, q, live).split("\n").slice(1).join("\n"));
      boutons = [[bouton("Confirmer", "y:" + pid), bouton("Annuler", "z:" + pid)]];
    } else if (a.type === "tp") {
      l.push("\nTP à <b>" + px(a.prix) + " $</b> : quelle part fermer à ce prix ?");
      boutons = [[["25 %", "25"], ["50 %", "50"], ["Tout", "100"]].map(([t, v]) => bouton(t, "q:" + pid + ":" + v)),
                 [bouton("Autre %", "v:" + pid), bouton("Annuler", "z:" + pid)]];
    } else if (a.type === "sl") {
      l.push("\n<b>Nouveau SL ?</b>  <i>(% du prix actuel, ou prix exact)</i>");
      boutons = [[1, 2, 3, 5].map(v => bouton(v + " %", "S:" + pid + ":" + v)),
                 [bouton("Autre %", "A:" + pid), bouton("Prix exact", "P:" + pid)],
                 [bouton("Retour", "z:" + pid)]];
    } else if (a.type === "annulerTp") {
      // Un bouton par TP (même numérotation que la carte), plus « Tous ».
      l.push("\nQuel TP annuler ?");
      const nums = lignesTp.map((_, i) => bouton("TP" + (i + 1), "x:" + pid + ":" + i));
      boutons = [];
      for (let i = 0; i < nums.length; i += 3) boutons.push(nums.slice(i, i + 3));
      boutons.push([bouton("Tous", "x:" + pid + ":tous"), bouton("Retour", "z:" + pid)]);
    } else {
      boutons = [[bouton("Modifier le SL", "s:" + pid), bouton(this.aBe(pos, carte) ? "TP break-even ✓" : "TP break-even", "e:" + pid)],
                 [bouton("Ajouter un TP", "t:" + pid), ...(pos.tps.length ? [bouton("Annuler un TP", "w:" + pid)] : [])],
                 [bouton("Fermer 25 %", "k:" + pid + ":25"), bouton("Fermer 50 %", "k:" + pid + ":50"), bouton("Fermer … %", "m:" + pid)],
                 [bouton("Tout fermer", "k:" + pid + ":100")]];
    }
    if (a.note) l.push("\n" + a.note);
    return [l.join("\n"), boutons];
  }


  async suivre(forcePid = null) {
    const lst = await this.lirePositions();
    if (!lst) return;
    const presentes = new Set();
    for (const pos of lst) {
      presentes.add(pos.pid);
      let carte = this.e.cartes[pos.pid];
      if (!carte) {
        carte = { symbole: pos.symbole, sens: pos.sens, message_id: null, qte: pos.qte, action: null, test: pos.test, dernier: pos };
        this.e.cartes[pos.pid] = carte;
        const [t, b] = await this.cartePosition(pos, carte);
        carte.message_id = await this.envoyer("trades", t, { boutons: b });
        continue;
      }
      const copie = this.copieDe(pos);
      if (copie?.beId && !copie.bePris && pos.qte < carte.qte - 1e-12 && pos.tps.every(t => t.id !== copie.beId)) {
        copie.bePris = true;
        await this.envoyer("trades", "<b>Break-even pris</b> sur " + h(baseDe(pos.symbole)) + " : " + g(this.cfg.bePart * 100)
          + " % fermés à " + px(copie.bePrix) + ". Le reste ne peut plus te faire perdre.", { reponseA: carte.message_id });
      }
      carte.qte = pos.qte; carte.dernier = pos;
      const [t, b] = await this.cartePosition(pos, carte);
      await this.editer(carte.message_id, t, b, false, pos.pid === forcePid);
    }
    for (const [pid, carte] of Object.entries(this.e.cartes)) if (!presentes.has(pid)) await this.fermee(pid, carte);
  }

  async fermee(pid, carte) {
    const d = carte.dernier || {};
    await this.editer(carte.message_id, this.titre(carte.sens, carte.symbole, "   <i>fermée</i>") + "\n" + (d.entree ? "\nEntry : " + px(d.entree) : "") + "\nDernier PnL : " + usd(d.pnl || 0, true)
      + "\n<i>Résultat exact dans l'app Bitunix.</i>", [], false, true);
    for (const [cid, c] of Object.entries(this.e.copies)) {
      if (c.position !== pid) continue;
      if (c.beId && !c.bePris && !c.test) { try { await this.bx.annuler(c.symbole, c.beId); } catch {} }
      delete this.e.copies[cid];
    }
    delete this.e.tests[pid];
    delete this.e.cartes[pid];
  }

  pos(pid) { const c = this.e.cartes[pid]; return [c, c?.dernier]; }

  // Bilan d'une fermeture (partielle ou totale) : part de la position, profit de cette part,
  // et ce que le reste gagne ou perd si le SL est touché.
  bilan(pos, q, live) {
    const sg = pos.sens === "long" ? 1 : -1, p = live || pos.entree;
    const part = pos.qte > 0 ? q / pos.qte * 100 : 100;
    const gain = sg * (p - pos.entree) * q;
    const reste = Math.max(0, pos.qte - q);
    const l = ["<b>" + (part >= 99.5 ? "Position fermée" : "Fermé " + g(Math.round(part * 10) / 10) + " % de la position") + "</b>",
               "Profit : <b>" + L.usd(gain, true) + "</b>"];
    if (reste > 1e-12 && pos.stop) l.push("Reste ouvert : " + g(Math.round((100 - part) * 10) / 10) + " %\nSi le SL est touché : <b>" + L.usd(sg * (pos.stop - pos.entree) * reste, true) + "</b>");
    else if (reste > 1e-12) l.push("Reste ouvert : " + g(Math.round((100 - part) * 10) / 10) + " %  <i>(aucun SL)</i>");
    return l.join("\n");
  }

  async actFermer(pid, part, raison = "") {
    const [carte, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    const bx = this.bxPour(pos.test);
    let q;
    try {
      if (part >= 100) {
        q = pos.qte;
        if (pos.test) delete this.e.tests[pid];
        else {
          // « Flash close » de Bitunix ; s'il refuse, plan B éprouvé : ordre de fermeture au marché de toute la quantité.
          try { await bx.fermer(pid); }
          catch (e1) {
            console.log("[fermer] flash close refusé :", e1.message);
            await bx.marche(pos.symbole, pos.sens === "long" ? "SELL" : "BUY", pos.qte, null, true);
          }
        }
      } else {
        const p = await this.paire(pos.symbole);
        q = L.caler(pos.qte * part / 100, p.pas);
        if (q <= 0) return "quantité trop petite pour fermer " + g(part) + " %";
        await bx.marche(pos.symbole, pos.sens === "long" ? "SELL" : "BUY", q, null, true);
        if (pos.test && this.e.tests[pid]) this.e.tests[pid].qty = Number((pos.qte - q).toFixed(10));
      }
    } catch (e) { return e.message; }
    await this.envoyer("trades", (raison ? raison + "\n\n" : "") + this.bilan(pos, q, await this.prix(pos.symbole)),
                       { reponseA: carte.message_id });
    return null;
  }

  // SL à X % du prix actuel (sous le prix pour un long, au-dessus pour un short).
  async actStopPct(pid, pctv) {
    const [, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    if (!(pctv > 0 && pctv <= 50)) return "le pourcentage doit être entre 0 et 50";
    const live = await this.prix(pos.symbole);
    if (!live) return "prix Bitunix indisponible";
    return this.actStop(pid, live * (1 + (pos.sens === "long" ? -1 : 1) * pctv / 100));
  }

  async actStop(pid, prix) {
    const [carte, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    const live = await this.prix(pos.symbole);
    if (live && ((pos.sens === "long" && prix >= live) || (pos.sens === "short" && prix <= live)))
      return "un SL de " + pos.sens + " doit être " + (pos.sens === "long" ? "sous le" : "au-dessus du") + " prix actuel (" + px(live) + ")";
    if (pos.liq > 0 && (pos.sens === "long" ? prix <= pos.liq : prix >= pos.liq))
      return "ce SL est au-delà de ta liquidation (" + px(pos.liq) + " $) : tu serais liquidé avant qu'il se déclenche";
    try {
      const p = await this.paire(pos.symbole);
      prix = L.caler(prix, p.tick);
      if (pos.test) this.e.tests[pid].sl = prix; else await this.bx.deplacerStop(pos.symbole, pid, prix);
    } catch (e) { return e.message; }
    carte.action = null;
    const copie = this.copieDe(pos);
    if (copie) copie.stopInit = prix;
    // Le TP break-even suit le nouveau SL (s'il était posé et que le SL reste en perte).
    if (this.aBe(pos, carte) && L.breakEven(pos.sens, pos.entree, prix, pos.qte, this.cfg.bePart, true)) {
      try {
        await this.retirerBe(pid, carte, pos);
        const err = await this.poserBe(pid, carte, { ...pos, stop: prix }, prix);
        if (err) carte.action = { note: "<b>TP break-even non recalculé :</b> " + h(err) };
      } catch (e) { carte.action = { note: "<b>TP break-even non recalculé :</b> " + h(e.message) }; }
    }
    return null;
  }

  async actBe(pid) {
    const [, pos] = this.pos(pid);
    if (!pos?.entree) return "position introuvable";
    const e = pos.entree;
    const brut = pos.sens === "long" ? e * (1 + L.TAKER) / (1 - L.TAKER) : e * (1 - L.TAKER) / (1 + L.TAKER);
    try { const p = await this.paire(pos.symbole); return this.actStop(pid, L.calerLoin(brut, p.tick, pos.sens)); }
    catch (er) { return er.message; }
  }

  // TP break-even : ferme une part (50 %) au prix où le gain couvre la perte du reste
  // si le stop initial est touché (calcul de Bitunix Assistant, frais inclus).
  aBe(pos, carte) {
    const b = this.copieDe(pos)?.bePrix || carte.bePrix;
    return !!b && pos.tps.some(t => Math.abs(t.prix - b) < 1e-9 * b + 1e-9);
  }

  // TP break-even calculé sur le SL ACTUEL de la position, son entry et sa quantité :
  // il suit donc chaque ajout et chaque déplacement du SL.
  async poserBe(pid, carte, pos, stop) {
    if (!stop) return "pas de SL : impossible de calculer le break-even";
    const be = L.breakEven(pos.sens, pos.entree, stop, pos.qte, this.cfg.bePart, true);
    if (!be) return "le SL est déjà en gain : pas besoin de TP break-even";
    const p = await this.paire(pos.symbole);
    const prix = L.calerLoin(be.prix, p.tick, pos.sens);
    const live = await this.prix(pos.symbole);
    if (live && ((pos.sens === "long" && live >= prix) || (pos.sens === "short" && live <= prix)))
      return "le prix a déjà passé le break-even (" + px(prix) + ") : ferme 50 % directement";
    const q = L.caler(pos.qte * this.cfg.bePart, p.pas);
    if (q <= 0) return "quantité trop petite";
    const id = await this.bxPour(pos.test).limiteReduce(pos.symbole, pos.sens === "long" ? "SELL" : "BUY", q, prix);
    if (pos.test) (this.e.tests[pid].tps ||= []).push({ id, prix, qte: q });
    const copie = this.copieDe(pos);
    if (copie) { copie.beId = id; copie.bePrix = prix; copie.bePris = false; } else carte.bePrix = prix;
    return null;
  }

  async retirerBe(pid, carte, pos) {
    const copie = this.copieDe(pos);
    const b = copie?.bePrix || carte.bePrix;
    const deja = b ? pos.tps.find(t => Math.abs(t.prix - b) < 1e-9 * b + 1e-9) : null;
    if (!deja) return false;
    if (pos.test) this.e.tests[pid].tps = (this.e.tests[pid].tps || []).filter(t => t.id !== deja.id);
    else await this.bx.annuler(pos.symbole, deja.id);
    if (copie) { copie.beId = ""; copie.bePrix = null; } else carte.bePrix = null;
    return true;
  }

  async actTpBe(pid) {
    const [carte, pos] = this.pos(pid);
    if (!pos?.entree) return "position introuvable";
    try {
      // Interrupteur : posé → on l'enlève ; absent → on le pose sur le SL actuel.
      if (await this.retirerBe(pid, carte, pos)) { carte.action = null; return null; }
      const err = await this.poserBe(pid, carte, pos, pos.stop || this.copieDe(pos)?.stopInit);
      carte.action = null;
      return err;
    } catch (e) { return e.message; }
  }


  async actTp(pid, prix, part) {
    const [carte, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    const live = await this.prix(pos.symbole);
    if (live && ((pos.sens === "long" && prix <= live) || (pos.sens === "short" && prix >= live)))
      return "un TP de " + pos.sens + " doit être " + (pos.sens === "long" ? "au-dessus du" : "sous le") + " prix actuel (" + px(live) + ")";
    try {
      const p = await this.paire(pos.symbole);
      const q = L.caler(part >= 100 ? pos.qte : pos.qte * part / 100, p.pas);
      if (q <= 0) return "quantité trop petite";
      prix = L.calerLoin(prix, p.tick, pos.sens);
      const id = await this.bxPour(pos.test).limiteReduce(pos.symbole, pos.sens === "long" ? "SELL" : "BUY", q, prix);
      if (pos.test) (this.e.tests[pid].tps ||= []).push({ id, prix, qte: q });
      carte.action = null;
    } catch (e) { return e.message; }
    return null;
  }

  async actAnnulerTp(pid) {
    const [carte, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    let n = 0;
    for (const t of pos.tps) {
      if (String(t.id).startsWith("tpsl-")) continue;
      try { if (!pos.test) await this.bx.annuler(pos.symbole, t.id); n++; } catch {}
    }
    if (pos.test && this.e.tests[pid]) this.e.tests[pid].tps = [];
    carte.action = null;
    return null;
  }

  // Annule le TP n° i (même tri que la carte : du plus proche au plus loin de l'entrée).
  async actAnnulerUnTp(pid, i) {
    const [carte, pos] = this.pos(pid);
    if (!pos) return "position introuvable";
    const sg = pos.sens === "long" ? 1 : -1;
    const t = [...pos.tps].sort((a, b) => sg * (a.prix - b.prix))[i];
    if (!t) return "ce TP n'existe plus";
    try {
      if (pos.test) this.e.tests[pid].tps = (this.e.tests[pid].tps || []).filter(x => x.id !== t.id);
      else await this.bx.annuler(pos.symbole, t.id);
    } catch (e) { return e.message; }
    const copie = this.copieDe(pos);
    const b = copie?.bePrix || carte.bePrix;
    if (b && Math.abs(t.prix - b) < 1e-9 * b + 1e-9) { if (copie) { copie.beId = ""; copie.bePrix = null; } else carte.bePrix = null; }
    return null;
  }

  async clotureAstro(s) {
    const sym = symboleDe(s.ticker);
    let part = s.cloture_pct;
    if (!part && s.statut === "cloture") part = 100;
    const lien = s.url ? '  <a href="' + h(s.url) + '">post</a>' : "";
    for (const c of Object.values(this.e.copies)) {
      if (c.symbole !== sym || c.sens !== s.sens || !c.position) continue;
      const [carte, pos] = this.pos(c.position);
      if (!pos) continue;
      if (part) {
        let err;
        if (part >= 100) err = await this.actFermer(c.position, 100, "Astro ferme tout" + lien);
        else {
          // Fermeture partielle : on demande (le TP break-even a peut-être déjà fermé une partie).
          const pc = Math.round(part);
          await this.envoyer("trades", "Astro ferme <b>" + pc + " %</b> de son " + c.sens.toUpperCase() + " " + h(baseDe(sym)) + "." + lien
            + "\n\n<b>Tu fermes autant ?</b>  <i>(" + pc + " % de ta position)</i>",
            { boutons: [[bouton("Oui", "j:" + c.position + ":" + pc), bouton("Non", "l:" + c.position)]], reponseA: carte.message_id });
          continue;
        }
        if (err) await this.envoyer("trades", "Astro ferme une partie, mais ma fermeture a échoué : " + h(err) + "\nFerme avec les boutons de la carte.", { reponseA: carte.message_id });
      } else {
        await this.envoyer("trades", "Astro prend des profits sur " + h(baseDe(sym)) + " sans dire combien." + lien
          + "\n<i>" + h(String(s.resume || "").slice(0, 220)) + "</i>\n\n<b>Tu fermes une partie ?</b>",
          { boutons: [[["Fermer 25 %", "25"], ["Fermer 50 %", "50"], ["Tout fermer", "100"]].map(([t, v]) => bouton(t, "k:" + c.position + ":" + v))], reponseA: carte.message_id });
      }
    }
  }

  // ── Telegram entrant ──
  proprio(u) { return String(u?.id) === this.cfg.proprio; }

  async traiter(maj) {
    if (maj.callback_query) return this.clic(maj.callback_query);
    const m = maj.message;
    if (!m || !this.proprio(m.from)) return;
    const texte = String(m.text || "").trim();
    const cmd = texte.split("@")[0].split(" ")[0].toLowerCase();
    const chat = String(m.chat.id);
    if (cmd === "/start" || cmd === "/copy") return this.installer(chat);
    if (chat !== String(this.e.chat)) return;
    if (cmd === "/test") {
      if (this.e.dernier) await this.proposer({ ...this.e.dernier }, true);
      else await this.envoyer("astro", "Aucun trade d'Astro reçu pour l'instant : /test marchera dès le prochain.");
      return this.effacer(m.message_id);
    }
    // La réponse peut arriver sans « Répondre » : on prend alors la dernière question
    // en attente dans ce sujet (moins de 15 min).
    let rep = m.reply_to_message?.message_id;
    if (!rep || !this.e.saisies[String(rep)]) {
      const fil = m.message_thread_id;
      const enAttente = Object.entries(this.e.saisies)
        .filter(([, x]) => Date.now() - (x.cree || 0) < 15 * 60e3 && (!fil || this.e.sujets[x.sujet || "trades"] === fil))
        .sort((a, b) => (b[1].cree || 0) - (a[1].cree || 0));
      rep = enAttente.length ? Number(enAttente[0][0]) : null;
    }
    const saisie = rep ? this.e.saisies[String(rep)] : null;
    if (!saisie) return;
    delete this.e.saisies[String(rep)];
    await this.effacer(rep, m.message_id);
    const v = L.nombreSaisi(texte);
    if (!(v > 0)) return this.envoyer(saisie.sujet || "trades", "Nombre illisible : « " + h(texte.slice(0, 40)) + " ». Réessaie avec le bouton.");
    if (saisie.type === "slPct" || saisie.type === "slPrix") {
      const o = this.e.offres[saisie.offre];
      if (!o || !ACTIVES.includes(o.etape)) return;
      const sym = symboleDe(o.signal.ticker), live = await this.prix(sym), long = o.signal.sens === "long";
      if (saisie.type === "slPct" && v > 50) return this.envoyer("astro", "Un SL à plus de 50 % n'a pas de sens : réessaie avec « Changer le SL ».");
      if (saisie.type === "slPrix" && live && (long ? v >= live : v <= live))
        return this.envoyer("astro", "Un SL de " + o.signal.sens + " doit être " + (long ? "sous le" : "au-dessus du") + " prix actuel (" + px(live) + " $). Réessaie avec « Changer le SL ».");
      o.sl = saisie.type === "slPct" ? { pct: v } : { prix: v };
      o.menuSl = false;
      await this.majOffre(o, true);
      return;
    }
    if (saisie.type === "montant") {
      const o = this.e.offres[saisie.offre];
      if (o && ["montant", "confirmation"].includes(o.etape)) { o.risque = v; o.etape = "confirmation"; await this.majOffre(o, true); }
      return;
    }
    const [carte] = this.pos(saisie.pid);
    if (!carte) return;
    let err = null;
    if (saisie.type === "stop") err = await this.actStop(saisie.pid, v);
    else if (saisie.type === "stopPct") err = await this.actStopPct(saisie.pid, v);
    else if (saisie.type === "fermer" || saisie.type === "partTp") {
      if (v > 100) err = "le pourcentage doit être entre 1 et 100";
      else if (saisie.type === "fermer") carte.action = { type: "fermer", part: v };
      else err = await this.actTp(saisie.pid, saisie.prix, v);
    }
    else carte.action = { type: "tp", prix: v };
    if (err) carte.action = { note: "<b>Erreur :</b> " + h(err) };
    await this.suivre(saisie.pid);
  }

  repondre(cb, texte = "", alerte = false) {
    return this.tg("answerCallbackQuery", { callback_query_id: cb.id, text: texte.slice(0, 190) || undefined, show_alert: alerte });
  }

  async clic(cb) {
    if (!this.proprio(cb.from)) return this.repondre(cb, "Réservé au propriétaire du compte.", true);
    const parts = String(cb.data || "").split(":");
    const [action, ident] = parts;
    if ("kyzsetquwxmvjlSPA".includes(action) && action.length === 1) return this.clicPosition(cb, action, ident, parts);
    const o = this.e.offres[ident];
    if (!o || !ACTIVES.includes(o.etape)) return this.repondre(cb, "Cette offre est terminée.");
    if (action !== "h" && action !== "i") o.menuSl = false;     // le menu du SL se referme dès qu'on fait autre chose
    if (action === "n") { o.sur = true; }
    else if (action === "g") { o.sur = false; }
    else if (action === "d") {
      await this.repondre(cb);
      await this.effacer(o.message_id);
      delete this.e.offres[ident];
      return;
    }
    else if (action === "p") { o.mode = "partiel"; o.etape = "montant"; await this.solde(true); }
    else if (action === "o" || action === "b") {
      if (action === "o" && o.etape === "proposee") o.mode = "normal";
      if (action === "b") o.mode = null;
      o.etape = action === "o" ? "montant" : "proposee"; await this.solde(true);
    }
    else if (action === "f") o.frais = !o.frais;
    else if (action === "h") o.menuSl = true;
    else if (action === "i") {
      const c = parts[2];
      if (c === "autre" || c === "prix") {
        await this.repondre(cb);
        return this.demander("astro", c === "autre" ? "Quel % de SL (par rapport au prix actuel) ? <i>Réponds avec un nombre, ex : 2,5</i>"
          : "À quel prix exact mets-tu ton SL ? <i>Réponds avec le prix, ex : 46800</i>", { type: c === "autre" ? "slPct" : "slPrix", offre: o.id, sujet: "astro" });
      }
      if (c === "auto") o.sl = null;
      else if (c !== "retour" && Number(c) > 0) o.sl = { pct: Number(c) };
      o.menuSl = false;
    }
    else if (action === "r") { o.risque = Number(parts[2]); o.etape = "confirmation"; }
    else if (action === "a") {
      await this.repondre(cb);
      return this.demander("astro", "Combien d'USDT risques-tu ? <i>Réponds à ce message, ex : 25</i>", { type: "montant", offre: o.id, sujet: "astro" });
    } else if (action === "c") {
      if (o.etape !== "confirmation") return this.repondre(cb, "Choisis d'abord le montant.");
      o.etape = "envoi";
      await this.repondre(cb, "Envoi de l'ordre…");
      await this.majOffre(o, true);
      await this.sauver();
      const err = await this.entrer(o);
      o.etape = err ? "echec" : "prise"; o.erreur = err || "";
      await this.majOffre(o, true);
      return this.suivre();
    }
    await this.repondre(cb);
    await this.majOffre(o, true);
  }

  async clicPosition(cb, action, pid, parts) {
    const [carte, pos] = this.pos(pid);
    if (!carte || !pos) return this.repondre(cb, "Position introuvable ou déjà fermée.");
    // Si plusieurs cartes existent pour cette position, celle où tu appuies devient LA carte
    // suivie (les autres sont supprimées) : le résultat s'affiche toujours là où tu cliques.
    const mid = cb.message?.message_id;
    if (mid && carte.message_id !== mid) { const ancien = carte.message_id; carte.message_id = mid; if (ancien) await this.effacer(ancien); }
    let err = null, info = "";
    if (action === "k") carte.action = { type: "fermer", part: Number(parts[2]) };
    else if (action === "y") {
      const a = carte.action || {};
      if (a.type === "fermer") { carte.action = null; err = await this.actFermer(pid, a.part); info = "Ordre envoyé"; }
    } else if (action === "z") carte.action = null;
    else if (action === "s") carte.action = { type: "sl" };
    else if (action === "S") { carte.action = null; err = await this.actStopPct(pid, Number(parts[2])); }
    else if (action === "A") {
      await this.repondre(cb);
      return this.demander("trades", "Quel % de SL (par rapport au prix actuel) ? <i>Réponds avec un nombre, ex : 2,5</i>", { type: "stopPct", pid, sujet: "trades" });
    }
    else if (action === "P") {
      await this.repondre(cb);
      return this.demander("trades", "Nouveau SL pour " + h(baseDe(pos.symbole)) + " " + pos.sens.toUpperCase()
        + " ? <i>Réponds avec le prix (actuel " + px(await this.prix(pos.symbole)) + ")</i>", { type: "stop", pid, sujet: "trades" });
    } else if (action === "t") {
      await this.repondre(cb);
      return this.demander("trades", "À quel prix, le TP sur " + h(baseDe(pos.symbole)) + " ? <i>Réponds avec le prix</i>", { type: "tp", pid, sujet: "trades" });
    } else if (action === "q") {
      const a = carte.action || {};
      if (a.type === "tp") { carte.action = null; err = await this.actTp(pid, a.prix, Number(parts[2])); }
    } else if (action === "e") err = await this.actTpBe(pid);
    else if (action === "u") err = await this.actAnnulerTp(pid);
    else if (action === "w") carte.action = { type: "annulerTp" };
    else if (action === "j" || action === "l") {
      // Réponse à « Astro ferme X % : tu fermes autant ? » : la question s'efface.
      if (cb.message?.message_id) await this.effacer(cb.message.message_id);
      if (action === "j") { err = await this.actFermer(pid, Math.min(100, Number(parts[2]) || 0)); info = err ? "" : "Ordre envoyé"; }
    }
    else if (action === "x") { carte.action = null; err = parts[2] === "tous" ? await this.actAnnulerTp(pid) : await this.actAnnulerUnTp(pid, Number(parts[2])); }
    else if (action === "m") {
      await this.repondre(cb);
      return this.demander("trades", "Quel pourcentage de " + h(baseDe(pos.symbole)) + " " + pos.sens.toUpperCase()
        + " fermer ? <i>Réponds avec un nombre entre 1 et 100</i>", { type: "fermer", pid, sujet: "trades" });
    } else if (action === "v") {
      const a = carte.action || {};
      if (a.type !== "tp") return this.repondre(cb);
      await this.repondre(cb);
      return this.demander("trades", "Quelle part fermer au TP de " + px(a.prix) + " $ ? <i>Réponds avec un nombre entre 1 et 100</i>",
        { type: "partTp", pid, prix: a.prix, sujet: "trades" });
    }
    if (err) carte.action = { note: "<b>Erreur :</b> " + h(err) };
    await this.repondre(cb, err ? "Erreur : " + err : info, !!err);
    await this.suivre(pid);
  }

  async rafraichirOffres() {
    const now = Date.now();
    for (const o of Object.values(this.e.offres)) {
      if (!ACTIVES.includes(o.etape)) continue;
      // Plus d'expiration : la carte reste jusqu'à Oui/Non. Le prix n'est rafraîchi que les
      // premières heures (au clic, tout est recalculé au prix du moment de toute façon).
      if (now - o.cree > this.cfg.offreMin * 60e3 * 12) continue;
      else await this.majOffre(o);
    }
    for (const [k, o] of Object.entries(this.e.offres))
      if (!ACTIVES.includes(o.etape) && o.etape !== "envoi" && now - o.cree > 86400e3) delete this.e.offres[k];
    for (const [pid, t] of Object.entries(this.e.tests))
      if (now - (t.cree || now) > this.cfg.offreMin * 60e3) delete this.e.tests[pid];
  }
}
