"""
Memoire du watcher : quel tweet a deja ete traite.

Sans ca, chaque passage du cron re-alerterait sur les memes tweets. Le
fichier est volontairement minuscule et lisible a la main : sur GitHub
Actions il est commite dans le repo apres chaque run.
"""
import time
import hashlib
import json
import os
import re

import config

_MAX_IDS = 200  # on ne garde qu'une fenetre recente, le fichier reste petit

_RE_MEDIA = re.compile(r"/media/([A-Za-z0-9_\-]+)")
_RE_LIEN = re.compile(r"https?://\S+")
_RE_BRUIT = re.compile(r"[^a-z0-9]+")


def empreinte(msg: dict) -> str:
    """Signature de CONTENU d'un post, stable d'une source a l'autre.

    L'identifiant ne suffit pas. Quand la chaine Telegram relaie un tweet
    sans lien /status/, x_telegram lui attribue "tg-<num>", qui ne pourra
    jamais correspondre au numero de tweet vu sur X. Le meme post partait
    donc DEUX FOIS en alerte, a quelques minutes d'ecart — l'ecart etant
    celui du relai Telegram, d'ou deux horodatages differents pour un seul
    et meme post.

    L'identifiant media de twimg, lui, est le meme quelle que soit la
    source. Verifie sur les 32 posts a graphique du compte : 32 media
    distincts, aucun reutilise d'un tweet a l'autre. C'est donc une cle
    sure ici — deux messages qui la partagent sont le meme post.

    Sans image, on retombe sur un prefixe de texte normalise. Un PREFIXE,
    parce que l'apercu Telegram coupe vers 190 caracteres : comparer les
    textes entiers ferait diverger la version courte de la version longue.
    """
    for u in (msg.get("images") or []):
        m = _RE_MEDIA.search(str(u))
        if m:
            return "img:" + m.group(1)

    texte = _RE_BRUIT.sub("", _RE_LIEN.sub(" ", (msg.get("texte") or "").lower()))
    if len(texte) < 20:
        return ""      # trop court pour distinguer deux posts sans risque
    return "txt:" + hashlib.sha1(texte[:120].encode()).hexdigest()[:16]


def charger() -> dict:
    if not os.path.exists(config.STATE_FILE):
        return {}
    try:
        with open(config.STATE_FILE, "r", encoding="utf-8") as f:
            donnees = json.load(f)
        return donnees if isinstance(donnees, dict) else {}
    except Exception:
        # Fichier corrompu : on repart de zero plutot que de planter. Le
        # garde-fou SILENCE_PREMIER_RUN evite le deluge d'alertes.
        return {}


def sauver(etat: dict) -> None:
    # Reprise des ecritures laterales. Les sources posent des horodatages
    # (quarantaine X, espacement Apify) et la veille ses compteurs, chacune
    # directement sur disque, pendant que passage() tient une copie chargee
    # AVANT elles. Sans cette reprise, la sauvegarde finale de passage()
    # les ecrasait : la quarantaine X n'a jamais tenu — 4 appels refuses et
    # 48 s perdus a chaque passage — et Apify etait rappele a chaque cycle.
    # Ce sont des valeurs qui ne font que croitre : le maximum est le bon.
    disque = charger()
    for champ in ("_horodatages", "_compteurs"):
        reunion = dict(disque.get(champ) or {})
        for nom, v in (etat.get(champ) or {}).items():
            try:
                reunion[nom] = max(v, reunion[nom]) if nom in reunion else v
            except TypeError:
                reunion[nom] = v
        if reunion:
            etat[champ] = reunion
    try:
        with open(config.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(etat, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("[etat] sauvegarde impossible : " + str(e))


def horodatage(nom: str):
    """Dernier instant (epoch) enregistre sous ce nom, ou 0."""
    try:
        return float(charger().get("_horodatages", {}).get(nom, 0))
    except Exception:
        return 0.0


def poser_horodatage(nom: str) -> None:
    """Note maintenant sous ce nom, sans toucher au reste de la memoire.

    Chaque passage GitHub est un processus neuf : une variable en memoire ne
    survivrait pas. Il faut donc ecrire sur disque pour espacer une source
    facturee d'un passage a l'autre.
    """
    import time as _t
    etat = charger()
    etat.setdefault("_horodatages", {})[nom] = _t.time()
    sauver(etat)


def cle(handle: str, source: str = "") -> str:
    """Cle de memoire, propre a chaque source.

    Les identifiants ne vivent pas dans le meme espace selon la source :
    X donne des numeros de tweet, Telegram des numeros de message. Melanger
    les deux ferait croire, a chaque basculement, que tout est nouveau — et
    rejouerait tout l'historique de l'autre source en alertes.
    """
    return handle + "@" + source if source else handle


def deja_vus(etat: dict, handle: str) -> list:
    return list(etat.get(handle, {}).get("ids", []))


def empreintes_vues(etat: dict, handle: str) -> set:
    """Signatures de contenu deja traitees, pour ce handle."""
    return set(etat.get(handle, {}).get("empreintes", []))


def deja_traite(etat: dict, handle: str, msg: dict) -> bool:
    """Ce post est-il deja passe, sous n'importe quel identifiant ?"""
    if msg.get("id") in set(deja_vus(etat, handle)):
        return True
    e = empreinte(msg)
    return bool(e) and e in empreintes_vues(etat, handle)


def marquer(etat: dict, handle: str, ids, messages=()) -> None:
    """Note des identifiants vus, et les empreintes des messages fournis."""
    bloc = etat.setdefault(handle, {})
    connus = list(bloc.get("ids", []))
    for i in ids:
        if i not in connus:
            connus.append(i)
    bloc["ids"] = connus[-_MAX_IDS:]

    empreintes = list(bloc.get("empreintes", []))
    for m in messages or ():
        e = empreinte(m) if isinstance(m, dict) else str(m or "")
        if e and e not in empreintes:
            empreintes.append(e)
    bloc["empreintes"] = empreintes[-_MAX_IDS:]


def est_premier_run(etat: dict, handle: str) -> bool:
    return handle not in etat


def fusionner(local: dict, distant: dict) -> dict:
    """Reunit deux versions de la memoire sans rien perdre.

    Quand deux passages ecrivent en meme temps, git se retrouve avec deux
    state.json divergents et ne sait pas les reconcilier : le rebase echoue
    et l'un des deux passages perd son ecriture — donc re-alerte au passage
    suivant. On prend ici l'union des identifiants et des empreintes, et la
    plus grande valeur des horodatages et compteurs, qui ne font que croitre.
    """
    sortie = dict(distant or {})

    for cle_, bloc in (local or {}).items():
        if cle_.startswith("_") or not isinstance(bloc, dict):
            continue
        ref = dict(sortie.get(cle_) or {})
        for champ in ("ids", "empreintes"):
            reunion = list(ref.get(champ, []))
            for v in bloc.get(champ, []):
                if v not in reunion:
                    reunion.append(v)
            ref[champ] = reunion[-_MAX_IDS:]

        # Les trades sont des fiches, pas des chaines : on les reunit par
        # tweet d'origine. Sans ca une fusion effacerait le message_id de
        # l'alerte publiee, et la republication repartirait en double.
        fiches = list(ref.get("trades", []))
        connus = {str(f.get("tweet_id")) for f in fiches if isinstance(f, dict)}
        for f in bloc.get("trades", []):
            if isinstance(f, dict) and str(f.get("tweet_id")) not in connus:
                connus.add(str(f.get("tweet_id")))
                fiches.append(f)
        if fiches:
            fiches.sort(key=lambda f: f.get("instant") or 0)
            ref["trades"] = fiches[-_MAX_TRADES:]

        signaux = list(ref.get("signaux", []))
        vus = {str(f.get("tweet_id")) for f in signaux if isinstance(f, dict)}
        for f in bloc.get("signaux", []):
            if isinstance(f, dict) and str(f.get("tweet_id")) not in vus:
                vus.add(str(f.get("tweet_id")))
                signaux.append(f)
        if signaux:
            signaux.sort(key=lambda f: f.get("vu") or 0)
            ref["signaux"] = signaux[-_MAX_SIGNAUX:]

        analyses = {str(f.get("tweet_id")): f
                    for f in list(bloc.get("analyses", [])) + list(ref.get("analyses", []))
                    if isinstance(f, dict)}
        if analyses:
            ref["analyses"] = sorted(analyses.values(),
                                     key=lambda f: f.get("vu") or 0)[-_MAX_SIGNAUX:]

        sortie[cle_] = ref

    for champ in ("_horodatages", "_compteurs"):
        reunion = dict((distant or {}).get(champ) or {})
        for nom, v in ((local or {}).get(champ) or {}).items():
            autre = reunion.get(nom, 0)
            try:
                gagnant = max(float(v), float(autre))
                # Les compteurs de tweets sont des entiers : les rendre en
                # flottant ferait diverger leur ecriture dans state.json a
                # chaque fusion, pour rien.
                if isinstance(v, int) and isinstance(autre, (int, float)):
                    gagnant = int(gagnant)
                reunion[nom] = gagnant
            except Exception:
                reunion.setdefault(nom, v)
        if reunion:
            sortie[champ] = reunion

    return sortie


_MAX_TRADES = 40
_MAX_SIGNAUX = 40


def signature_trade(analyse: dict):
    """Ce qui identifie le TRADE annonce, independamment du tweet.

    Le compte supprime et republie : deux identifiants de tweet, deux
    images re-televersees, donc deux empreintes de contenu differentes —
    mais un seul et meme trade. Constate le 16/09/2026, un short a 76 332
    annonce a 22h09 puis republie a 22h13 avec le TP en plus.

    On ne signe que ce qui est verifiable et stable : la paire, le sens, le
    statut et le prix d'entree. Sans prix d'entree, pas de signature : trop
    de risque d'etouffer deux annonces reellement distinctes.
    """
    sens = (analyse.get("sens") or "").lower()
    statut = (analyse.get("statut") or "").lower()
    if sens not in ("short", "long") or statut not in ("ouverture", "intention"):
        return None
    try:
        entree = float(analyse.get("entree"))
    except (TypeError, ValueError):
        return None
    if entree <= 0:
        return None
    return {"ticker": (analyse.get("ticker") or "").upper(),
            "sens": sens, "statut": statut, "entree": entree}


def trade_deja_annonce(etat: dict, handle: str, analyse: dict, instant,
                       fenetre_min: float, tolerance_pct: float):
    """Le meme trade a-t-il deja ete annonce dans la fenetre ? Renvoie sa fiche.

    La fenetre se mesure sur la date des POSTS, pas sur l'heure de reception :
    une alerte peut arriver avec du retard, ce qui n'a rien a voir avec
    l'intervalle qui separe reellement les deux publications.
    """
    sig = signature_trade(analyse)
    if sig is None or instant is None:
        return None

    for fiche in reversed(etat.get(handle, {}).get("trades", [])):
        if (fiche.get("ticker") != sig["ticker"]
                or fiche.get("sens") != sig["sens"]
                or fiche.get("statut") != sig["statut"]):
            continue
        try:
            ecart_prix = abs(float(fiche["entree"]) - sig["entree"]) / sig["entree"] * 100
            ecart_temps = abs(float(fiche["instant"]) - instant) / 60.0
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            continue
        if ecart_prix <= tolerance_pct and ecart_temps <= fenetre_min:
            return fiche
    return None


def noter_trade(etat: dict, handle: str, analyse: dict, instant,
                message_id: int = 0, tweet_id: str = "") -> None:
    """Retient le trade annonce et le message Telegram qui le porte."""
    sig = signature_trade(analyse)
    if sig is None or instant is None:
        return
    sig.update(instant=float(instant), message_id=int(message_id or 0),
               tweet_id=str(tweet_id or ""))
    bloc = etat.setdefault(handle, {})
    bloc["trades"] = (list(bloc.get("trades", [])) + [sig])[-_MAX_TRADES:]


def noter_signal(etat: dict, handle: str, tweet: dict, analyse: dict,
                 alerte: str = ""):
    """Publie le trade lu dans un post, pour le bot de copy trading.

    Le bot tourne sur le PC et lit state.json sur GitHub : c'est le seul
    canal entre les deux. On y met une entree (sens + stop) ou une sortie
    (part fermee), avec de quoi l'afficher. Le reste ne l'interesse pas.
    """
    if not isinstance(analyse, dict) or analyse.get("erreur"):
        return None
    statut = (analyse.get("statut") or "").lower()
    sens = (analyse.get("sens") or "").lower()
    if sens not in ("short", "long"):
        return None
    # Une entree part meme sans SL lisible (ex. « 46k took short » sans prix
    # d'entree chiffre) : le bot pose alors un SL estime depuis le prix du moment.
    entree_ok = statut in ("ouverture", "intention")
    sortie_ok = statut in ("en_cours", "cloture") and (
        analyse.get("cloture_pct") or statut == "cloture"
        or "tp" in (analyse.get("resume") or "").lower())
    if not (entree_ok or sortie_ok):
        return None
    images = tweet.get("images") or []
    fiche = {
        "tweet_id": str(tweet.get("id") or ""),
        "url": tweet.get("url") or "",
        "image": images[0] if images else "",
        "date": tweet.get("date") or "",
        "texte": (tweet.get("texte") or tweet.get("text") or "")[:600],
        "ticker": (analyse.get("ticker") or "BTC").upper(),
        "sens": sens,
        "statut": statut,
        "entree": analyse.get("entree"),
        "zone_entree": analyse.get("zone_entree"),
        "stop": analyse.get("stop_loss"),
        "stop_source": analyse.get("stop_source"),
        "take_profits": analyse.get("take_profits") or [],
        "cloture_pct": analyse.get("cloture_pct"),
        "resume": analyse.get("resume") or "",
        "confiance": analyse.get("confiance"),
        "alerte": alerte or "",
        "vu": time.time(),
    }
    bloc = etat.setdefault(handle, {})
    liste = [f for f in bloc.get("signaux", []) if f.get("tweet_id") != fiche["tweet_id"]]
    bloc["signaux"] = (liste + [fiche])[-_MAX_SIGNAUX:]
    return fiche


def noter_analyse(etat: dict, handle: str, tweet: dict, analyse: dict):
    """Publie un post SANS trade, pour que WyckoffView l'affiche aussi.

    Range a part des "signaux" : le bot de copy trading ne doit jamais
    prendre une simple lecture du marche pour une entree ou une sortie.
    Rend la fiche a pousser, ou None si elle est deja connue.
    """
    tid = str(tweet.get("id") or "")
    if not tid:
        return None
    bloc = etat.setdefault(handle, {})
    liste = bloc.get("analyses", [])
    if any(f.get("tweet_id") == tid for f in liste):
        return None
    if not isinstance(analyse, dict):
        analyse = {}
    images = tweet.get("images") or []
    sens = (analyse.get("sens") or "").lower()
    resume = analyse.get("resume") or ""
    if not resume:
        resume = " ".join((tweet.get("texte") or tweet.get("text") or "").split())
    fiche = {
        "tweet_id": tid,
        "url": tweet.get("url") or "",
        "image": images[0] if images else "",
        "date": tweet.get("date") or "",
        "ticker": (analyse.get("ticker") or "").upper(),
        "sens": sens if sens in ("short", "long") else "",
        "statut": "analyse",
        "resume": resume[:700],
        "vu": time.time(),
    }
    bloc["analyses"] = (liste + [fiche])[-_MAX_SIGNAUX:]
    return fiche


def maj_trade(etat: dict, handle: str, fiche: dict, analyse: dict,
              instant, tweet_id: str = "") -> None:
    """Met a jour une fiche existante apres une republication."""
    sig = signature_trade(analyse)
    if sig is not None:
        fiche.update(sig)
    if instant is not None:
        fiche["instant"] = float(instant)
    if tweet_id:
        fiche["tweet_id"] = str(tweet_id)
