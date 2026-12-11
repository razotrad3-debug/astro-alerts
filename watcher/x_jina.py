"""
Timeline X via Jina Reader : la source gratuite qui remplace fxtwitter.

Le 11/12/2026, fxtwitter a coupe ses pages de profil (404 pour tous les
comptes), X refuse toujours les machines GitHub (429) et la chaine Telegram
du trader ne relaie plus rien depuis le 08/12. Le watcher ne voyait plus ses
posts, et le compteur qui declenchait Apify etait mort lui aussi.

r.jina.ai charge la page publique x.com/<compte> depuis ses propres serveurs
et la renvoie (en HTML avec X-Return-Format: html). Sans cle, sans compte,
~1,5 s : on y lit les identifiants, le texte et les images des ~9 derniers
posts. X-No-Cache evite une copie perimee.

Limites :
  - la date n'est pas affichee, on la deduit de l'identifiant (snowflake) ;
  - les longs posts sont tronques ("Show more") : on complete ceux-la via
    api.fxtwitter.com/<compte>/status/<id>, qui marche toujours ;
  - le post epingle est ignore (vieux, deja vu).
"""
import datetime
import re

import requests
from bs4 import BeautifulSoup

import config

_TIMEOUT = 45
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
_URL = "https://r.jina.ai/https://x.com/{h}"
_RE_MEDIA = re.compile(r"(https://pbs\.twimg\.com/media/[A-Za-z0-9_\-]+)")
_EPOCH_X_MS = 1288834974657


class ErreurJina(Exception):
    pass


def date_de(id_tweet: str) -> str:
    """Date UTC ISO deduite de l'identifiant snowflake d'un post."""
    ms = (int(id_tweet) >> 22) + _EPOCH_X_MS
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat()


def _complet_via_fxtwitter(handle: str, id_tweet: str):
    """Texte complet, images d'origine et date d'un post, ou None."""
    try:
        r = requests.get("https://api.fxtwitter.com/" + handle + "/status/" + id_tweet,
                         headers={"User-Agent": _UA}, timeout=15)
        if r.status_code != 200:
            return None
        t = r.json().get("tweet") or {}
        media = t.get("media") or {}
        photos = media.get("photos") or [m for m in (media.get("all") or []) if m.get("type") == "photo"]
        images = []
        for p in photos:
            m = _RE_MEDIA.search(str(p.get("url") or ""))
            if m:
                images.append(m.group(1) + "?format=jpg&name=orig")
        brut = t.get("raw_text")
        texte = max([t.get("text") or "", (brut.get("text") if isinstance(brut, dict) else brut) or ""], key=len)
        return {"texte": texte, "images": images[:4], "date": t.get("created_at") or ""}
    except Exception:
        return None


def _dans_post_cite(img, ident: str) -> bool:
    """L'image appartient-elle a un post CITE (bloc cliquable vers un autre statut) ?"""
    for bloc in img.find_parents(attrs={"role": "link"}):
        for a in bloc.find_all("a", href=True):
            m = re.fullmatch(r"/[A-Za-z0-9_]+/status/(\d{15,})", a["href"])
            if m and m.group(1) != ident:
                return True
    return False


def _article_vers_tweet(art, handle: str):
    """Un <article> de la page -> dict au format commun, ou None s'il faut l'ignorer."""
    cible = handle.lower().lstrip("@")
    ident = None
    for a in art.find_all("a", href=True):
        m = re.fullmatch(r"/([A-Za-z0-9_]+)/status/(\d{15,})", a["href"])
        if m:
            # Le premier lien de statut est celui du post lui-meme (pas du post cite).
            if m.group(1).lower() != cible:
                return None          # repost d'un autre compte
            ident = m.group(2)
            break
    if not ident:
        return None
    entete = art.get_text(" ", strip=True)[:40]
    if "Pinned" in entete or "reposted" in entete.lower():
        return None

    zone = art.find("div", attrs={"lang": True, "dir": "auto"})
    tronque = False
    texte = ""
    if zone is not None:
        for b in zone.find_all("button"):
            if "show more" in b.get_text(" ", strip=True).lower():
                tronque = True
            b.decompose()
        texte = zone.get_text("", strip=False).strip()

    images = []
    for img in art.find_all("img"):
        src = img.get("src") or ""
        m = _RE_MEDIA.search(src)
        if not m or _dans_post_cite(img, ident):
            continue
        u = m.group(1) + "?format=jpg&name=orig"
        if u not in images:
            images.append(u)

    return {
        "id": ident, "handle": handle, "texte": texte, "images": images[:4],
        "url": "https://x.com/" + handle + "/status/" + ident,
        "date": date_de(ident), "tronque": tronque,
    }


def derniers_tweets(handle: str) -> list:
    """Les derniers posts du compte, au format commun des sources."""
    h = handle.lstrip("@")
    try:
        r = requests.get(_URL.format(h=h), timeout=_TIMEOUT, headers={
            "User-Agent": _UA, "X-Return-Format": "html", "X-No-Cache": "true"})
    except Exception as e:
        raise ErreurJina("r.jina.ai injoignable : " + str(e)[:80])
    if r.status_code != 200:
        raise ErreurJina("r.jina.ai a repondu " + str(r.status_code))
    soupe = BeautifulSoup(r.text, "html.parser")
    articles = soupe.find_all("article")
    if not articles:
        raise ErreurJina("page X sans post (bloquee ?)")

    sortie = []
    for art in articles:
        t = _article_vers_tweet(art, h)
        if t:
            sortie.append(t)
    if not sortie:
        raise ErreurJina("aucun post lisible")
    uniques = {}
    for t in sortie:
        uniques.setdefault(t["id"], t)
    sortie = sorted(uniques.values(), key=lambda t: int(t["id"]), reverse=True)

    # Les posts tronques sont completes depuis fxtwitter (au plus 3 par passage).
    for t in [x for x in sortie if x["tronque"]][:3]:
        plus = _complet_via_fxtwitter(h, t["id"])
        if plus:
            if len(plus["texte"]) > len(t["texte"]):
                t["texte"] = plus["texte"]
            if plus["images"]:
                t["images"] = plus["images"]
            if plus["date"]:
                t["date"] = plus["date"]
            t["tronque"] = False
    return sortie
