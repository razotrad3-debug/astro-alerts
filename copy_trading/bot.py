"""Astro Copy Trading — bot Telegram relie a Bitunix.

Un groupe Telegram a deux sujets :

  📈 Trades d'Astro — chaque trade d'Astro, presente comme l'alerte du
     watcher (image, entree, stop, TP, ce qu'il explique), avec le prix
     Bitunix en direct. Dessous : "Tu rentres ?", puis "Combien ?". A la
     confirmation, il entre comme Bitunix Assistant : marge isolee, levier
     max sur, ordre au marche avec le stop attache, puis le TP break-even
     (50 % fermes la ou le trade ne peut plus perdre, frais compris).

  💼 Mes trades — une carte par position ouverte sur Bitunix (copiee ou
     prise a la main), mise a jour en direct, avec ses boutons : deplacer
     le stop, stop au break-even, ajouter un TP, annuler les TP, fermer
     25 % / 50 % / tout. Les clotures annoncees par Astro y sont copiees.

Lancement : python -m copy_trading.bot   (depuis le dossier x-short-watcher)
"""
import html
import json
import os
import sys
import time
from collections import deque
from datetime import datetime

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "copy_trading"

from copy_trading import calcul, signaux
from copy_trading.bitunix import Bitunix, ErreurBitunix, lire_env
from copy_trading.tg import Telegram

ICI = os.path.dirname(os.path.abspath(__file__))
DEPOT = os.path.dirname(ICI)
FICHIER_ETAT = os.path.join(ICI, "etat_copy.json")
ACTIVES = ("proposee", "montant", "confirmation")


# ── configuration ─────────────────────────────────────────────
def _config():
    env = {}
    for chemin in (os.path.join(DEPOT, ".env"), os.path.join(ICI, ".env")):
        if os.path.exists(chemin):
            env.update(lire_env(chemin))
    env.update({k: v for k, v in os.environ.items() if k.startswith(("COPY_", "BITUNIX_"))})

    def nb(nom, defaut):
        try:
            return float(env.get(nom, defaut))
        except ValueError:
            return float(defaut)

    defaut_bitunix = os.path.join(os.path.dirname(DEPOT), "blofin-assistant (Bitunix+BloFin)",
                                  "secrets", "bitunix.env")
    return {
        "bitunix_env": env.get("BITUNIX_ENV") or defaut_bitunix,
        "token": env.get("COPY_TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_BOT_TOKEN", ""),
        "chat": env.get("COPY_CHAT_ID", ""),
        "proprietaire": env.get("COPY_PROPRIETAIRE") or env.get("TELEGRAM_CHAT_ID", ""),
        "risques": [float(x) for x in env.get("COPY_RISQUES", "10,20,30,50,100").split(",") if x.strip()],
        "frais_inclus": env.get("COPY_FRAIS_INCLUS", "1") not in ("0", "false", "non"),
        "be_part": nb("COPY_BE_PART", 50) / 100.0,
        "be_maker": env.get("COPY_BE_MAKER", "1") not in ("0", "false", "non"),
        "offre_min": nb("COPY_OFFRE_MIN", 30),
        "age_max_min": nb("COPY_SIGNAL_AGE_MAX_MIN", 20),
        "signaux_s": max(10.0, nb("COPY_SIGNAUX_S", 20)),
        # Telegram limite a ~20 messages/minute par groupe, modifications
        # comprises : le direct se partage ce budget, actions en priorite.
        "budget_min": int(nb("COPY_EDITIONS_MIN", 17)),
        "simulation": env.get("COPY_SIMULATION", "0") in ("1", "true", "oui"),
    }


CFG = _config()


# ── memoire locale ────────────────────────────────────────────
def charger():
    try:
        with open(FICHIER_ETAT, encoding="utf-8") as f:
            e = json.load(f)
    except (OSError, ValueError):
        e = {}
    for k, v in (("offset", 0), ("chat", ""), ("sujets", {}), ("vus", []), ("offres", {}),
                 ("copies", {}), ("cartes", {}), ("tests", {}), ("saisies", {}), ("compteur", 0)):
        e.setdefault(k, v)
    return e


def sauver(e):
    tmp = FICHIER_ETAT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(e, f, ensure_ascii=False, indent=1)
    os.replace(tmp, FICHIER_ETAT)


# ── mise en forme ─────────────────────────────────────────────
def h(x):
    return html.escape(str(x), quote=False)


def px(x):
    """Prix au format de l'alerte du watcher : 48 206,5."""
    if x is None:
        return "?"
    x = float(x)
    if x >= 1000:
        t = "{:,.1f}".format(x)
        t = t[:-2] if t.endswith(".0") else t
    elif x >= 1:
        t = "{:.4f}".format(x).rstrip("0").rstrip(".")
    else:
        t = "{:.6f}".format(x).rstrip("0").rstrip(".")
    return t.replace(",", " ").replace(".", ",")


def qt(x):
    return ("{:.6f}".format(float(x)).rstrip("0").rstrip(".") or "0").replace(".", ",")


def usd(x, signe=False):
    t = ("{:+,.2f}" if signe else "{:,.2f}").format(float(x))
    return t.replace(",", " ").replace(".", ",") + " $"


def pct(x, signe=True):
    return ("{:+.2f} %" if signe else "{:.2f} %").format(float(x)).replace(".", ",")


def base_de(sym):
    return sym[:-4] if sym and sym.endswith("USDT") else (sym or "?")


def symbole_de(ticker):
    t = (ticker or "BTC").upper().replace("$", "").replace("USDT", "").replace("/", "")
    return t + "USDT"


def heure():
    return datetime.now().strftime("%H:%M:%S")


def nombre_saisi(texte):
    t = (texte or "").strip().lower().replace("$", "").replace(" ", "").replace(",", ".")
    mult = 1000 if t.endswith("k") else 1
    try:
        return float(t.rstrip("k")) * mult
    except ValueError:
        return None


def bouton(texte, data):
    return {"text": texte, "callback_data": data}


# ── le bot ────────────────────────────────────────────────────
class Bot:
    def __init__(self):
        if not CFG["token"]:
            sys.exit("Token Telegram manquant (COPY_TELEGRAM_BOT_TOKEN ou TELEGRAM_BOT_TOKEN).")
        if not CFG["proprietaire"]:
            sys.exit("Proprietaire inconnu (COPY_PROPRIETAIRE ou TELEGRAM_CHAT_ID).")
        self.tg = Telegram(CFG["token"])
        self.bx = Bitunix.depuis_fichier(CFG["bitunix_env"], CFG["simulation"])
        self.e = charger()
        self.chat = CFG["chat"] or self.e.get("chat") or ""
        self._prix = {}
        self._solde = (0.0, None)
        self._editions = deque()
        self._modifie = False

    # ── utilitaires ──
    def prix(self, symbole):
        t, p = self._prix.get(symbole, (0, None))
        if time.time() - t < 1.5 and p:
            return p
        try:
            p = self.bx.prix(symbole)["mark"]
            self._prix[symbole] = (time.time(), p)
        except ErreurBitunix as ex:
            print("[prix] " + symbole + " : " + str(ex)[:120])
        return p

    def solde(self, frais=False):
        t, s = self._solde
        if s is None or time.time() - t > (2 if frais else 20):
            try:
                s = self.bx.solde()["disponible"]
                self._solde = (time.time(), s)
            except ErreurBitunix as ex:
                print("[solde] " + str(ex)[:160])
        return s

    def nouvel_id(self):
        self.e["compteur"] += 1
        self._modifie = True
        return str(self.e["compteur"])

    def bx_pour(self, test):
        if test and not self.bx.simulation:
            return Bitunix(self.bx.k, self.bx.s, self.bx.base, simulation=True)
        return self.bx

    def budget(self):
        """Peut-on encore modifier un message cette minute-ci ?"""
        now = time.time()
        while self._editions and now - self._editions[0] > 60:
            self._editions.popleft()
        return len(self._editions) < CFG["budget_min"] and self.tg.peut_editer()

    def editer(self, mid, texte, boutons=None, photo=False, force=False):
        if not mid or (not force and not self.budget()):
            return False
        self._editions.append(time.time())
        return self.tg.editer(self.chat, mid, texte, boutons, photo=photo)

    def envoyer(self, sujet, texte, boutons=None, photo=None, reponse_a=None, saisie=False):
        if not self.chat:
            return None
        params = {"chat_id": self.chat, "parse_mode": "HTML",
                  "message_thread_id": self.e["sujets"].get(sujet)}
        if saisie:
            params["reply_markup"] = {"force_reply": True, "selective": True}
        elif boutons:
            params["reply_markup"] = {"inline_keyboard": boutons}
        if reponse_a:
            params["reply_parameters"] = {"message_id": reponse_a, "allow_sending_without_reply": True}
        self._editions.append(time.time())
        if photo:
            r = self.tg.appel("sendPhoto", timeout=40, photo=photo, caption=texte, **params)
            if isinstance(r, dict):
                return r.get("message_id")
        r = self.tg.appel("sendMessage", text=texte, disable_web_page_preview=True, **params)
        return r.get("message_id") if isinstance(r, dict) else None

    def effacer(self, *mids):
        for mid in mids:
            if mid:
                self.tg.appel("deleteMessage", chat_id=self.chat, message_id=mid)

    def demander(self, sujet, question, saisie):
        mid = self.envoyer(sujet, question, saisie=True)
        if mid:
            self.e["saisies"][str(mid)] = saisie
            self._modifie = True

    # ── installation dans le groupe ──
    def installer(self, chat):
        self.chat = chat
        self.e["chat"] = chat
        self._modifie = True
        sujets = dict(self.e["sujets"]) if self.e.get("chat_sujets") == chat else {}
        forum = True
        for cle, nom, couleur in (("astro", "📈 Trades d'Astro", 0x6FB9F0),
                                  ("trades", "💼 Mes trades", 0x8EEE98)):
            if sujets.get(cle):
                continue
            r = self.tg.appel("createForumTopic", chat_id=chat, name=nom, icon_color=couleur)
            if isinstance(r, dict) and r.get("message_thread_id"):
                sujets[cle] = r["message_thread_id"]
            else:
                forum = False
        if not forum:
            sujets = {}
        self.e["sujets"], self.e["chat_sujets"] = sujets, chat
        sol = self.solde(frais=True)
        intro = ("✅ <b>Astro Copy Trading</b> est branché.\n\n"
                 "💰 Solde futures dispo : <b>" + (usd(sol) if sol is not None else "illisible") + "</b>"
                 + ("\n🧪 Mode simulation : aucun ordre réel." if CFG["simulation"] else ""))
        if forum:
            self.tg.appel("sendMessage", chat_id=chat, parse_mode="HTML", text=intro
                          + "\n\n📈 <b>Trades d'Astro</b> : ses trades, avec le bouton pour entrer."
                          "\n💼 <b>Mes trades</b> : tes positions en direct, et de quoi les gérer."
                          "\n\n/test — essai sur son dernier trade, sans ordre réel")
            self.envoyer("astro", "📈 Ici arrivent les trades d'Astro. Tu choisis d'entrer ou non, et combien tu risques.")
            self.envoyer("trades", "💼 Ici, une carte par position ouverte sur Bitunix, mise à jour en direct."
                                   "\nStop, TP, break-even, clôture : tout se fait avec les boutons.")
        else:
            self.tg.appel("sendMessage", chat_id=chat, parse_mode="HTML", text=intro
                          + "\n\nPour avoir les deux espaces séparés (Trades d'Astro / Mes trades) : "
                          "active les <b>Sujets</b> dans les réglages du groupe, mets-moi "
                          "<b>administrateur</b> (droit « Gérer les sujets »), puis renvoie /start."
                          "\nEn attendant, tout arrive ici.")

    # ── signaux du watcher ──
    def verifier_signaux(self, premier=False):
        lst = signaux.lire()
        vus = set(self.e["vus"])
        maintenant = time.time()
        for s in lst:
            tid = str(s.get("tweet_id") or "")
            if not tid or tid in vus:
                continue
            vus.add(tid)
            self.e["vus"] = (self.e["vus"] + [tid])[-300:]
            self._modifie = True
            if premier or maintenant - float(s.get("vu") or 0) > CFG["age_max_min"] * 60:
                continue          # deja ancien : on ne propose pas un trade perime
            statut = s.get("statut")
            if statut in ("ouverture", "intention") and s.get("stop"):
                self.proposer(s)
            elif statut in ("en_cours", "cloture"):
                self.cloture_astro(s)

    # ══ 📈 TRADES D'ASTRO ═════════════════════════════════════
    def proposer(self, s, test=False):
        if not self.chat:
            print("[offre] pas de groupe enregistre : envoie /start dans le groupe")
            return
        oid = self.nouvel_id()
        o = {"id": oid, "signal": s, "etape": "proposee", "cree": time.time(), "risque": None,
             "frais": CFG["frais_inclus"], "photo": bool(s.get("image")), "test": test,
             "message_id": None}
        texte, boutons = self.carte_offre(o)
        o["message_id"] = self.envoyer("astro", texte, boutons, photo=s.get("image") or None)
        self.e["offres"][oid] = o
        self._modifie = True
        print("[offre " + oid + "] " + str(s.get("sens")) + " " + str(s.get("ticker"))
              + (" (test)" if test else ""))

    def _alerte(self, s):
        """L'alerte du watcher, decoupee en (en-tete, resume, pied)."""
        a = (s.get("alerte") or "").strip()
        if a:
            blocs = a.split("\n\n")
            if len(blocs) >= 2:
                return blocs[0], "\n\n".join(blocs[1:-1]), blocs[-1]
        # Signal sans alerte (ancien format) : on la reconstruit a l'identique.
        sens = s.get("sens") or ""
        tete = [("🟢" if sens == "long" else "🔴") + " <b>" + h(base_de(symbole_de(s.get("ticker"))))
                + " : " + sens.upper() + "</b>" + (" — <i>a venir</i>" if s.get("statut") == "intention" else "")]
        if s.get("entree"):
            tete.append("Entry : <b>" + px(s["entree"]) + "</b>")
        elif s.get("zone_entree"):
            tete.append("Entry : <b>" + h(s["zone_entree"]) + "</b>")
        if s.get("stop"):
            note = {"estime": " <i>(est. 0,9 %)</i>", "chart": " <i>(chart)</i>"}.get(s.get("stop_source"), "")
            tete.append("Stop : <b>" + ("~" if s.get("stop_source") == "estime" else "") + px(s["stop"]) + "</b>" + note)
        if s.get("take_profits"):
            tete.append("TP : " + " · ".join(px(t) for t in s["take_profits"]))
        pied = '<a href="' + h(s.get("url", "")) + '">X</a>' if s.get("url") else ""
        return "\n".join(tete), h(s.get("resume") or ""), pied

    def carte_offre(self, o):
        s = o["signal"]
        sens = s.get("sens")
        sym = symbole_de(s.get("ticker"))
        live = self.prix(sym)
        stop = float(s["stop"])
        tete, resume, pied = self._alerte(s)
        if o.get("test"):
            tete = "🧪 <i>Test — aucun ordre réel</i>\n" + tete

        direct = ""
        if live:
            direct = "📡 <b>" + px(live) + "</b> sur Bitunix  <i>" + heure() + "</i>"
            if s.get("entree"):
                direct += "\n" + pct((live - float(s["entree"])) / float(s["entree"]) * 100) + " vs son entrée"
            dist = (live - stop) / live * 100 * (1 if sens == "long" else -1)
            direct += ("  ·  stop à " + pct(dist, False)) if dist > 0 else "\n⛔ <b>Le prix a déjà passé le stop</b>"

        bas, boutons = [], []
        et = o["etape"]
        if et == "proposee":
            bas.append("<b>Tu rentres dans ce trade ?</b>")
            boutons = [[bouton("✅ Oui, je rentre", "o:" + o["id"]), bouton("✖️ Non", "n:" + o["id"])]]
        elif et == "montant":
            sol = self.solde_offre(o)
            rmax = calcul.risque_max(sens, live, stop, sol or 0, self.levier_max(sym)) if live else 0
            plafond = min(rmax, sol or 0)
            bas.append("💰 Dispo <b>" + (usd(sol) if sol is not None else "?") + "</b>  ·  risque max ≈ "
                       + usd(plafond) + "\n<b>Combien tu risques ?</b> <i>(frais "
                       + ("inclus" if o["frais"] else "non inclus") + ")</i>")
            choix = [bouton("{:g} $".format(r), "r:" + o["id"] + ":" + "{:g}".format(r))
                     for r in CFG["risques"] if r <= plafond]
            boutons = [choix[i:i + 3] for i in range(0, len(choix), 3)]
            boutons.append([bouton("✏️ Autre montant", "a:" + o["id"]),
                            bouton(("☑️" if o["frais"] else "⬜") + " Frais inclus", "f:" + o["id"])])
            boutons.append([bouton("↩️ Retour", "b:" + o["id"]), bouton("✖️ Non", "n:" + o["id"])])
        elif et == "confirmation":
            d, err = self.devis(o, live)
            if err:
                bas.append("⚠️ " + h(err))
                boutons = [[bouton("💰 Autre montant", "o:" + o["id"]), bouton("✖️ Annuler", "n:" + o["id"])]]
            else:
                be = d.get("be")
                bas.append("<b>Risque " + "{:g}".format(o["risque"]) + " $</b> → perte au stop " + usd(d["perte_au_stop"])
                           + ("  <i>(frais inclus)</i>" if o["frais"] else "")
                           + "\n" + qt(d["qte"]) + " " + h(base_de(sym)) + "  ·  " + str(d["levier"]) + "x isolé"
                           + "  ·  marge " + usd(d["marge"])
                           + ("\n🎯 Break-even : " + "{:g}".format(CFG["be_part"] * 100) + " % fermés à "
                              + px(be["prix"]) + "  <i>(" + "{:.2f}".format(be["rr"]).replace(".", ",") + " R)</i>" if be else ""))
                boutons = [[bouton("✅ Entrer — risque " + "{:g}".format(o["risque"]) + " $", "c:" + o["id"])],
                           [bouton("💰 Autre montant", "o:" + o["id"]), bouton("✖️ Annuler", "n:" + o["id"])]]
        elif et == "envoi":
            bas.append("⏳ <b>Envoi de l'ordre…</b>")
        elif et == "prise":
            bas.append("✅ <b>Entré</b> — risque " + "{:g}".format(o.get("risque") or 0)
                       + " $. Suivi dans 💼 <b>Mes trades</b>.")
            direct = ""
        elif et == "refusee":
            bas.append("✖️ <i>Pas pris.</i>")
            direct = ""
        elif et == "expiree":
            bas.append("⌛ <i>Offre expirée.</i>")
            direct = ""
        elif et == "echec":
            bas.append("⚠️ <b>Ordre refusé</b> : " + h(o.get("erreur", "")))

        limite = 1024 if o["photo"] else 4000
        base = len("\n\n".join(x for x in (tete, direct, "\n".join(bas), pied) if x))
        # Une legende photo tient en 1024 caracteres : on raccourcit le
        # resume d'Astro, jamais les chiffres ni les boutons.
        place = limite - base - 4
        if resume and place < len(resume):
            if place > 60:
                coupe = resume[:place - 1].rsplit(" ", 1)[0]
                if "&" in coupe[-8:]:
                    coupe = coupe[:coupe.rfind("&")]
                resume = coupe + "…"
            else:
                resume = ""
        blocs = [tete, resume, direct, "\n".join(bas), pied]
        return "\n\n".join(b for b in blocs if b)[:limite], boutons

    def solde_offre(self, o):
        sol = self.solde()
        if o.get("test") and (sol or 0) < 1:
            return 1000.0        # test sans fonds : solde fictif pour voir le parcours
        return sol

    def levier_max(self, sym):
        try:
            return self.bx.paire(sym)["levier_max"]
        except ErreurBitunix:
            return 100

    def devis(self, o, live):
        s = o["signal"]
        sym = symbole_de(s.get("ticker"))
        if not live:
            return None, "prix Bitunix indisponible"
        try:
            p = self.bx.paire(sym)
            d = calcul.devis(s["sens"], live, float(s["stop"]), float(o["risque"]),
                             self.solde_offre(o) or 0, p["levier_max"], o["frais"])
        except (calcul.ErreurCalcul, ErreurBitunix) as ex:
            return None, str(ex)
        qte = calcul.caler(d["qte"], p["pas_qte"])
        if qte < p["qte_min"] or qte <= 0:
            return None, "risque trop petit : quantité minimale " + qt(p["qte_min"]) + " " + base_de(sym)
        d["qte"] = qte
        be = calcul.break_even(s["sens"], live, float(s["stop"]), qte, CFG["be_part"], CFG["be_maker"])
        if be:
            be["prix"] = calcul.caler_loin(be["prix"], p["tick"], s["sens"])
            be["qte"] = calcul.caler(qte * CFG["be_part"], p["pas_qte"])
        d["be"] = be
        return d, None

    def maj_offre(self, o, force=False):
        texte, boutons = self.carte_offre(o)
        self.editer(o.get("message_id"), texte, boutons, photo=o["photo"], force=force)

    # ── entree en position (miroir de enter_trade de l'app) ──
    def entrer(self, o):
        s = o["signal"]
        sym = symbole_de(s.get("ticker"))
        sens = s["sens"]
        live = self.prix(sym)
        self.solde(frais=True)
        d, err = self.devis(o, live)
        if err:
            return err
        p = self.bx.paire(sym)
        bx = self.bx_pour(o.get("test"))
        cote, oppose = ("BUY", "SELL") if sens == "long" else ("SELL", "BUY")
        stop = calcul.caler(float(s["stop"]), p["tick"])
        try:
            bx.marge_isolee(sym)
            bx.levier(sym, d["levier"])
            bx.ordre_marche(sym, cote, d["qte"], stop=stop)
        except ErreurBitunix as ex:
            return str(ex)
        be, be_id, be_err = d.get("be"), "", ""
        if be and be["qte"] > 0:
            time.sleep(0.3)
            try:
                be_id = bx.limite_reduce(sym, oppose, be["qte"], be["prix"])
            except ErreurBitunix as ex:
                be_err = str(ex)
        cid = self.nouvel_id()
        copie = {"id": cid, "symbole": sym, "sens": sens, "qte_init": d["qte"], "risque": d["perte_au_stop"],
                 "be_id": be_id, "be_prix": be["prix"] if be else None, "be_pris": False,
                 "url": s.get("url"), "offre": o["id"], "test": bool(o.get("test")),
                 "position": None, "ouvert_a": time.time()}
        if o.get("test"):
            pid = "TEST-" + cid
            self.e["tests"][pid] = {"positionId": pid, "symbol": sym, "side": "LONG" if sens == "long" else "SHORT",
                                    "qty": d["qte"], "avgOpenPrice": live, "leverage": d["levier"],
                                    "margin": d["marge"], "liqPrice": d["liquidation"], "sl": stop,
                                    "tps": ([{"id": be_id, "prix": be["prix"], "qte": be["qte"]}] if be else []),
                                    "cree": time.time()}
            copie["position"] = pid
        self.e["copies"][cid] = copie
        if be_err:
            self.envoyer("trades", "⚠️ Entré sur " + h(base_de(sym)) + ", mais le TP break-even a été refusé : "
                         + h(be_err) + "\nAjoute-le avec 🎯 sur la carte.")
        self._modifie = True
        return None

    # ══ 💼 MES TRADES ═════════════════════════════════════════
    def lire_positions(self):
        """Positions Bitunix + positions de test, au meme format."""
        reelles, tpsl, ordres = [], [], []
        ok = True
        try:
            reelles = self.bx.positions()
            tpsl = self.bx.tpsl_en_attente()
            ordres = self.bx.ordres_en_attente()
        except ErreurBitunix as ex:
            print("[suivi] " + str(ex)[:160])
            ok = False
        lst = []
        for p in reelles:
            pid = str(p.get("positionId"))
            sym = p.get("symbol")
            cote_fermeture = "SELL" if str(p.get("side")).upper() in ("LONG", "BUY") else "BUY"
            stops = [float(o["slPrice"]) for o in tpsl
                     if str(o.get("positionId")) == pid and o.get("slPrice") not in (None, "", "0")]
            tps = [{"id": str(o.get("orderId")), "prix": float(o.get("price") or 0), "qte": float(o.get("qty") or 0)}
                   for o in ordres if o.get("symbol") == sym and o.get("reduceOnly")
                   and str(o.get("side")).upper() == cote_fermeture and str(o.get("orderType")).upper() == "LIMIT"]
            tps += [{"id": "tpsl-" + str(o.get("id")), "prix": float(o["tpPrice"]), "qte": float(o.get("tpQty") or 0)}
                    for o in tpsl if str(o.get("positionId")) == pid and o.get("tpPrice") not in (None, "", "0")]
            lst.append(self._normaliser(p, stops, tps))
        for t in self.e["tests"].values():
            live = self.prix(t["symbol"])
            s = 1 if t["side"] == "LONG" else -1
            q = dict(t, unrealizedPNL=s * ((live or t["avgOpenPrice"]) - t["avgOpenPrice"]) * t["qty"])
            lst.append(self._normaliser(q, [t["sl"]] if t.get("sl") else [], t.get("tps", []), test=True))
        return lst, ok

    @staticmethod
    def _normaliser(p, stops, tps, test=False):
        sens = "long" if str(p.get("side")).upper() in ("LONG", "BUY") else "short"

        def f(k):
            try:
                return float(p.get(k) or 0)
            except (TypeError, ValueError):
                return 0.0
        stop = (max(stops) if sens == "long" else min(stops)) if stops else None
        return {"pid": str(p.get("positionId")), "symbole": p.get("symbol"), "sens": sens, "qte": f("qty"),
                "entree": f("avgOpenPrice"), "pnl": f("unrealizedPNL"), "marge": f("margin"),
                "levier": p.get("leverage"), "liq": f("liqPrice"), "stop": stop,
                "tps": sorted(tps, key=lambda t: t["prix"], reverse=(sens == "short")), "test": test}

    def copie_de(self, pos):
        for c in self.e["copies"].values():
            if c.get("position") == pos["pid"]:
                return c
        # Premiere apparition : on rattache la copie qui attend sa position.
        for c in self.e["copies"].values():
            if (not c.get("position") and c["symbole"] == pos["symbole"] and c["sens"] == pos["sens"]
                    and time.time() - c["ouvert_a"] < 600 and not c.get("test")):
                c["position"] = pos["pid"]
                self._modifie = True
                return c
        return None

    def carte_position(self, pos, carte):
        sym = base_de(pos["symbole"])
        live = self.prix(pos["symbole"])
        copie = self.copie_de(pos)
        l = [("🧪 <i>Test</i>  " if pos["test"] else "") + ("🟢" if pos["sens"] == "long" else "🔴")
             + " <b>" + h(sym) + " : " + pos["sens"].upper() + "</b>  ·  " + str(pos["levier"] or "?") + "x"
             + ("  ·  <i>copié d'Astro</i>" if copie else "")]
        if live and pos["entree"]:
            var = (live - pos["entree"]) / pos["entree"] * 100
            l.append("Entry <b>" + px(pos["entree"]) + "</b>  →  📡 <b>" + px(live) + "</b>  <i>(" + pct(var) + ")</i>")
        pnl = pos["pnl"]
        ligne = ("📈" if pnl >= 0 else "📉") + " PnL <b>" + usd(pnl, True) + "</b>"
        if copie and copie.get("risque"):
            ligne += "  ·  " + "{:+.2f}".format(pnl / copie["risque"]).replace(".", ",") + " R"
        elif pos["marge"]:
            ligne += "  ·  " + pct(pnl / pos["marge"] * 100) + " de la marge"
        l.append(ligne)
        l.append("🛑 Stop <b>" + (px(pos["stop"]) if pos["stop"] else "aucun ⚠️") + "</b>"
                 + ("  ·  liq " + px(pos["liq"]) if pos["liq"] else ""))
        if pos["tps"]:
            l.append("🎯 TP " + "  ·  ".join(px(t["prix"]) + (" <i>(" + qt(t["qte"]) + ")</i>" if t["qte"] else "")
                                            for t in pos["tps"][:3]))
        l.append(qt(pos["qte"]) + " " + h(sym) + ("  ·  marge " + usd(pos["marge"]) if pos["marge"] else "")
                 + "  ·  <i>" + heure() + "</i>")

        a = carte.get("action") or {}
        pid = pos["pid"]
        if a.get("type") == "fermer":
            part = a["part"]
            q = pos["qte"] if part >= 100 else calcul.caler(pos["qte"] * part / 100, self._pas(pos["symbole"]))
            l.append("\n❓ <b>" + ("Tout fermer" if part >= 100 else "Fermer " + "{:g}".format(part) + " %")
                     + "</b> (" + qt(q) + " " + h(sym) + ") au marché ?")
            boutons = [[bouton("✅ Confirmer", "y:" + pid), bouton("↩️ Annuler", "z:" + pid)]]
        elif a.get("type") == "tp":
            l.append("\n🎯 TP à <b>" + px(a["prix"]) + "</b> : quelle part fermer là ?")
            boutons = [[bouton(t, "q:" + pid + ":" + v) for t, v in (("25 %", "25"), ("50 %", "50"), ("Tout", "100"))],
                       [bouton("↩️ Annuler", "z:" + pid)]]
        else:
            boutons = [[bouton("🛑 Déplacer le stop", "s:" + pid), bouton("⚖️ Stop au BE", "e:" + pid)],
                       [bouton("🎯 Ajouter un TP", "t:" + pid)]
                       + ([bouton("🗑 Annuler les TP", "u:" + pid)] if pos["tps"] else []),
                       [bouton("✂️ 25 %", "k:" + pid + ":25"), bouton("✂️ 50 %", "k:" + pid + ":50"),
                        bouton("✖️ Tout fermer", "k:" + pid + ":100")]]
        if a.get("note"):
            l.append("\n" + a["note"])
        return "\n".join(l), boutons

    def _pas(self, sym):
        try:
            return self.bx.paire(sym)["pas_qte"]
        except ErreurBitunix:
            return 0

    def suivre(self, force_pid=None):
        lst, ok = self.lire_positions()
        if not ok:
            return
        presentes = set()
        for pos in lst:
            pid = pos["pid"]
            presentes.add(pid)
            carte = self.e["cartes"].get(pid)
            if carte is None:
                carte = {"symbole": pos["symbole"], "sens": pos["sens"], "message_id": None,
                         "qte": pos["qte"], "action": None, "test": pos["test"], "dernier": pos}
                self.e["cartes"][pid] = carte
                texte, boutons = self.carte_position(pos, carte)
                carte["message_id"] = self.envoyer("trades", texte, boutons)
                self._modifie = True
                continue
            copie = self.copie_de(pos)
            # La quantite a baisse : break-even rempli, ou cloture partielle ?
            # On tranche en regardant si l'ordre BE attend encore.
            if (copie and copie.get("be_id") and not copie["be_pris"] and pos["qte"] < carte["qte"] - 1e-12
                    and all(t["id"] != copie["be_id"] for t in pos["tps"])):
                copie["be_pris"] = True
                self.envoyer("trades", "🎯 <b>Break-even pris</b> sur " + h(base_de(pos["symbole"])) + " : "
                             + "{:g}".format(CFG["be_part"] * 100) + " % fermés à " + px(copie["be_prix"])
                             + ". Le reste ne peut plus te faire perdre.", reponse_a=carte["message_id"])
            carte["qte"] = pos["qte"]
            carte["dernier"] = pos
            texte, boutons = self.carte_position(pos, carte)
            self.editer(carte["message_id"], texte, boutons, force=(pid == force_pid))
            self._modifie = True
        for pid, carte in list(self.e["cartes"].items()):
            if pid not in presentes:
                self.fermee(pid, carte)

    def fermee(self, pid, carte):
        sym = base_de(carte["symbole"])
        der = carte.get("dernier") or {}
        texte = (("🧪 <i>Test</i>  " if carte.get("test") else "") + "🏁 <b>" + h(sym) + " : "
                 + carte["sens"].upper() + "</b> — position fermée"
                 + ("\nEntry " + px(der["entree"]) if der.get("entree") else "")
                 + ("\nDernier PnL affiché : " + usd(der.get("pnl", 0), True) if der else "")
                 + "\n<i>Résultat exact dans l'app Bitunix.</i>")
        self.editer(carte.get("message_id"), texte, [], force=True)
        for cid, c in list(self.e["copies"].items()):
            if c.get("position") == pid:
                if c.get("be_id") and not c["be_pris"] and not c.get("test"):
                    try:
                        self.bx.annuler(c["symbole"], c["be_id"])
                    except ErreurBitunix:
                        pass
                del self.e["copies"][cid]
        self.e["tests"].pop(pid, None)
        del self.e["cartes"][pid]
        self._modifie = True

    # ── actions sur une position ──
    def position(self, pid):
        carte = self.e["cartes"].get(pid)
        return carte, (carte or {}).get("dernier")

    def act_fermer(self, pid, part, raison=""):
        carte, pos = self.position(pid)
        if not pos:
            return "position introuvable"
        sym = pos["symbole"]
        test = pos["test"]
        bx = self.bx_pour(test)
        try:
            if part >= 100:
                q = pos["qte"]
                if test:
                    self.e["tests"].pop(pid, None)
                else:
                    bx.fermer_position(pid)
            else:
                q = calcul.caler(pos["qte"] * part / 100, self._pas(sym))
                if q <= 0:
                    return "quantité trop petite pour fermer " + "{:g}".format(part) + " %"
                bx.ordre_marche(sym, "SELL" if pos["sens"] == "long" else "BUY", q, reduce_only=True)
                if test and pid in self.e["tests"]:
                    self.e["tests"][pid]["qty"] = round(pos["qte"] - q, 10)
        except ErreurBitunix as ex:
            return str(ex)
        self.envoyer("trades", "✂️ " + (raison + "\n→ " if raison else "") + "Fermé <b>" + qt(q) + " "
                     + h(base_de(sym)) + "</b> au marché.", reponse_a=carte.get("message_id"))
        return None

    def act_stop(self, pid, prix):
        carte, pos = self.position(pid)
        if not pos:
            return "position introuvable"
        live = self.prix(pos["symbole"])
        if live and ((pos["sens"] == "long" and prix >= live) or (pos["sens"] == "short" and prix <= live)):
            return ("un stop de " + pos["sens"] + " doit être " + ("sous" if pos["sens"] == "long" else "au-dessus de")
                    + " le prix actuel (" + px(live) + ")").replace("de le", "du")
        try:
            tick = self.bx.paire(pos["symbole"])["tick"]
            prix = calcul.caler(prix, tick)
            if pos["test"]:
                self.e["tests"][pid]["sl"] = prix
            else:
                self.bx.deplacer_stop(pos["symbole"], pid, prix)
        except ErreurBitunix as ex:
            return str(ex)
        carte["action"] = {"note": "✅ Stop déplacé à <b>" + px(prix) + "</b>"}
        return None

    def act_be(self, pid):
        _, pos = self.position(pid)
        if not pos or not pos["entree"]:
            return "position introuvable"
        e = pos["entree"]
        # Prix ou sortir a zero, frais d'entree et de sortie (taker) payes.
        brut = e * (1 + calcul.TAKER) / (1 - calcul.TAKER) if pos["sens"] == "long" \
            else e * (1 - calcul.TAKER) / (1 + calcul.TAKER)
        try:
            tick = self.bx.paire(pos["symbole"])["tick"]
        except ErreurBitunix as ex:
            return str(ex)
        return self.act_stop(pid, calcul.caler_loin(brut, tick, pos["sens"]))

    def act_tp(self, pid, prix, part):
        carte, pos = self.position(pid)
        if not pos:
            return "position introuvable"
        live = self.prix(pos["symbole"])
        if live and ((pos["sens"] == "long" and prix <= live) or (pos["sens"] == "short" and prix >= live)):
            return ("un TP de " + pos["sens"] + " doit être " + ("au-dessus du" if pos["sens"] == "long" else "sous le")
                    + " prix actuel (" + px(live) + ")")
        try:
            p = self.bx.paire(pos["symbole"])
            q = pos["qte"] if part >= 100 else calcul.caler(pos["qte"] * part / 100, p["pas_qte"])
            q = calcul.caler(q, p["pas_qte"])
            if q <= 0:
                return "quantité trop petite"
            prix = calcul.caler_loin(prix, p["tick"], pos["sens"])
            oid = self.bx_pour(pos["test"]).limite_reduce(pos["symbole"], "SELL" if pos["sens"] == "long" else "BUY",
                                                          q, prix)
            if pos["test"]:
                self.e["tests"][pid].setdefault("tps", []).append({"id": oid, "prix": prix, "qte": q})
        except ErreurBitunix as ex:
            return str(ex)
        carte["action"] = {"note": "✅ TP posé : " + qt(q) + " à <b>" + px(prix) + "</b>"}
        return None

    def act_annuler_tp(self, pid):
        carte, pos = self.position(pid)
        if not pos:
            return "position introuvable"
        n = 0
        for t in pos["tps"]:
            if str(t["id"]).startswith("tpsl-"):
                continue      # TP attache a la position : se gere dans l'app
            try:
                if not pos["test"]:
                    self.bx.annuler(pos["symbole"], t["id"])
                n += 1
            except ErreurBitunix:
                pass
        if pos["test"] and pid in self.e["tests"]:
            self.e["tests"][pid]["tps"] = []
        carte["action"] = {"note": "🗑 " + str(n) + " TP annulé" + ("s" if n > 1 else "")}
        return None

    # ── clotures annoncees par Astro ──
    def cloture_astro(self, s):
        sym = symbole_de(s.get("ticker"))
        part = s.get("cloture_pct")
        if not part and s.get("statut") == "cloture":
            part = 100
        lien = '  <a href="' + h(s["url"]) + '">post</a>' if s.get("url") else ""
        for c in list(self.e["copies"].values()):
            if c["symbole"] != sym or c["sens"] != s.get("sens") or not c.get("position"):
                continue
            carte, pos = self.position(c["position"])
            if not pos:
                continue
            if part:
                part = float(part)
                if part >= 100:
                    err = self.act_fermer(c["position"], 100, "Astro ferme tout" + lien)
                else:
                    # Sa part se compte sur la position de depart, pas sur ce qu'il reste.
                    voulu = calcul.caler(c["qte_init"] * part / 100, self._pas(sym))
                    err = self.act_fermer(c["position"], min(100.0, voulu / pos["qte"] * 100) if pos["qte"] else 100,
                                          "Astro ferme " + "{:g}".format(part) + " %" + lien)
                if err:
                    self.envoyer("trades", "⚠️ Astro ferme une partie, mais ma fermeture a échoué : " + h(err)
                                 + "\nFerme avec les boutons de la carte.", reponse_a=carte.get("message_id"))
            else:
                boutons = [[bouton(t, "k:" + c["position"] + ":" + v) for t, v in
                            (("✂️ 25 %", "25"), ("✂️ 50 %", "50"), ("✖️ Tout", "100"))]]
                self.envoyer("trades", "💬 Astro prend des profits sur " + h(base_de(sym)) + " sans dire combien."
                             + lien + "\n<i>" + h((s.get("resume") or "")[:220]) + "</i>\n\n<b>Tu fermes une partie ?</b>",
                             boutons, reponse_a=carte.get("message_id"))

    # ── interactions Telegram ──
    def est_proprietaire(self, user):
        return str((user or {}).get("id")) == str(CFG["proprietaire"])

    def traiter(self, maj):
        if "callback_query" in maj:
            return self.clic(maj["callback_query"])
        m = maj.get("message") or {}
        if not m or not self.est_proprietaire(m.get("from")):
            return
        texte = (m.get("text") or "").strip()
        commande = texte.split("@")[0].split(" ")[0].lower()
        chat = str(m["chat"]["id"])
        if commande in ("/start", "/copy"):
            return self.installer(chat)
        if chat != str(self.chat):
            return
        if commande == "/test":
            lst = [s for s in signaux.lire() if s.get("statut") in ("ouverture", "intention") and s.get("stop")]
            if not lst:
                self.envoyer("astro", "Aucun trade d'Astro en mémoire pour l'instant.")
            else:
                self.proposer(dict(lst[-1]), test=True)
            self.effacer(m.get("message_id"))
            return
        rep = (m.get("reply_to_message") or {}).get("message_id")
        saisie = self.e["saisies"].pop(str(rep), None) if rep else None
        if not saisie:
            return
        self._modifie = True
        self.effacer(rep, m.get("message_id"))
        valeur = nombre_saisi(texte)
        if valeur is None or valeur <= 0:
            self.envoyer(saisie.get("sujet", "trades"),
                         "Nombre illisible : « " + h(texte[:40]) + " ». Réessaie avec le bouton.")
            return
        if saisie["type"] == "montant":
            o = self.e["offres"].get(saisie["offre"])
            if o and o["etape"] in ("montant", "confirmation"):
                o["risque"], o["etape"] = valeur, "confirmation"
                self.maj_offre(o, force=True)
            return
        pid = saisie.get("pid")
        carte, _ = self.position(pid)
        if not carte:
            return
        if saisie["type"] == "stop":
            err = self.act_stop(pid, valeur)
        else:   # tp : on demande ensuite la part
            carte["action"] = {"type": "tp", "prix": valeur}
            err = None
        if err:
            carte["action"] = {"note": "⚠️ " + h(err)}
        self.suivre(force_pid=pid)

    def clic(self, cb):
        data = cb.get("data") or ""
        if not self.est_proprietaire(cb.get("from")):
            self.tg.repondre_bouton(cb["id"], "Réservé au propriétaire du compte.", True)
            return
        parts = data.split(":")
        action, ident = parts[0], (parts[1] if len(parts) > 1 else "")
        self._modifie = True
        if action in ("k", "y", "z", "s", "e", "t", "q", "u"):
            return self.clic_position(cb, action, ident, parts)
        o = self.e["offres"].get(ident)
        if not o or o["etape"] not in ACTIVES:
            self.tg.repondre_bouton(cb["id"], "Cette offre est terminée.")
            return
        if action == "n":
            o["etape"] = "refusee"
        elif action in ("o", "b"):
            o["etape"] = "montant" if action == "o" else "proposee"
            self.solde(frais=True)
        elif action == "f":
            o["frais"] = not o["frais"]
        elif action == "r":
            o["risque"], o["etape"] = float(parts[2]), "confirmation"
        elif action == "a":
            self.tg.repondre_bouton(cb["id"])
            self.demander("astro", "✏️ Combien de $ risques-tu ? <i>Réponds à ce message, ex : 25</i>",
                          {"type": "montant", "offre": o["id"], "sujet": "astro"})
            return
        elif action == "c":
            if o["etape"] != "confirmation":
                self.tg.repondre_bouton(cb["id"], "Choisis d'abord le montant.")
                return
            o["etape"] = "envoi"
            self.tg.repondre_bouton(cb["id"], "Envoi de l'ordre…")
            self.maj_offre(o, force=True)
            sauver(self.e)
            erreur = self.entrer(o)
            o["etape"], o["erreur"] = ("echec", erreur) if erreur else ("prise", "")
            self.maj_offre(o, force=True)
            self.suivre()
            return
        self.tg.repondre_bouton(cb["id"])
        self.maj_offre(o, force=True)

    def clic_position(self, cb, action, pid, parts):
        carte, pos = self.position(pid)
        if not carte or not pos:
            self.tg.repondre_bouton(cb["id"], "Position introuvable ou déjà fermée.")
            return
        err, info = None, ""
        if action == "k":
            carte["action"] = {"type": "fermer", "part": float(parts[2])}
        elif action == "y":
            a = carte.get("action") or {}
            if a.get("type") == "fermer":
                carte["action"] = None
                err = self.act_fermer(pid, a["part"])
                info = "Ordre envoyé"
        elif action == "z":
            carte["action"] = None
        elif action == "s":
            self.tg.repondre_bouton(cb["id"])
            self.demander("trades", "🛑 Nouveau stop pour " + h(base_de(pos["symbole"])) + " " + pos["sens"].upper()
                          + " ? <i>Réponds avec le prix (actuel " + px(self.prix(pos["symbole"])) + ")</i>",
                          {"type": "stop", "pid": pid, "sujet": "trades"})
            return
        elif action == "t":
            self.tg.repondre_bouton(cb["id"])
            self.demander("trades", "🎯 À quel prix, le TP sur " + h(base_de(pos["symbole"]))
                          + " ? <i>Réponds avec le prix</i>", {"type": "tp", "pid": pid, "sujet": "trades"})
            return
        elif action == "q":
            a = carte.get("action") or {}
            if a.get("type") == "tp":
                carte["action"] = None
                err = self.act_tp(pid, a["prix"], float(parts[2]))
        elif action == "e":
            err = self.act_be(pid)
        elif action == "u":
            err = self.act_annuler_tp(pid)
        if err:
            carte["action"] = {"note": "⚠️ " + h(err)}
        self.tg.repondre_bouton(cb["id"], ("⚠️ " + err) if err else info, alerte=bool(err))
        self.suivre(force_pid=pid)

    # ── rafraichissement en direct ──
    def rafraichir_offres(self):
        maintenant = time.time()
        for o in list(self.e["offres"].values()):
            if o["etape"] not in ACTIVES:
                continue
            if maintenant - o["cree"] > CFG["offre_min"] * 60:
                o["etape"] = "expiree"
                self._modifie = True
                self.maj_offre(o, force=True)
            else:
                self.maj_offre(o)
        for k, o in list(self.e["offres"].items()):
            if o["etape"] not in ACTIVES + ("envoi",) and maintenant - o["cree"] > 86400:
                del self.e["offres"][k]
                self._modifie = True
        for pid, t in list(self.e["tests"].items()):
            if maintenant - t.get("cree", maintenant) > CFG["offre_min"] * 60:
                self.e["tests"].pop(pid)        # un test s'arrete seul
                self._modifie = True

    # ── boucle ──
    def tourner(self):
        print("Astro Copy Trading demarre" + (" (SIMULATION)" if CFG["simulation"] else "")
              + " · groupe " + (self.chat or "non enregistre : envoie /start dans le groupe"))
        self.verifier_signaux(premier=not self.e["vus"])
        t_sig = t_off = t_pos = 0.0
        while True:
            for maj in self.tg.mises_a_jour(self.e["offset"], attente=1):
                self.e["offset"] = maj["update_id"] + 1
                self._modifie = True
                try:
                    self.traiter(maj)
                except Exception as ex:
                    print("[maj] " + repr(ex)[:200])
            now = time.time()
            try:
                if now - t_sig >= CFG["signaux_s"]:
                    t_sig = now
                    self.verifier_signaux()
                if now - t_off >= 3:
                    t_off = now
                    self.rafraichir_offres()
                if self.chat and now - t_pos >= 6:
                    t_pos = now
                    self.suivre()
            except Exception as ex:
                print("[boucle] " + repr(ex)[:200])
            if self._modifie:
                sauver(self.e)
                self._modifie = False


def _instance_unique():
    """Deux bots sur le meme token se volent les messages (409) : un seul."""
    import socket
    verrou = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        verrou.bind(("127.0.0.1", 47811))
    except OSError:
        sys.exit("Astro Copy Trading tourne deja.")
    return verrou


if __name__ == "__main__":
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    _verrou = _instance_unique()
    Bot().tourner()
