"""Lit les signaux publies par le watcher dans state.json, sur GitHub.

Le watcher tourne sur GitHub Actions et ecrit chaque trade lu dans
state.json (bloc "signaux"). On le recupere par git, sans toucher a la copie
de travail : `git fetch` puis `git show origin/main:state.json`. Git n'a pas
la limite de 60 appels/heure de l'API GitHub non authentifiee.
"""
import json
import os
import subprocess

DEPOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SANS_FENETRE = 0x08000000 if os.name == "nt" else 0


def _git(*args, timeout=40):
    return subprocess.run(["git", "-C", DEPOT] + list(args), capture_output=True,
                          text=True, encoding="utf-8", timeout=timeout,
                          creationflags=_SANS_FENETRE)


def lire():
    """Liste des signaux, du plus ancien au plus recent. [] si indisponible."""
    try:
        f = _git("fetch", "-q", "origin", "main")
        if f.returncode != 0:
            print("[signaux] git fetch : " + (f.stderr or "").strip()[:160])
        s = _git("show", "origin/main:state.json")
        if s.returncode != 0:
            print("[signaux] git show : " + (s.stderr or "").strip()[:160])
            return []
        etat = json.loads(s.stdout)
    except Exception as e:
        print("[signaux] " + str(e)[:160])
        return []
    sortie = []
    for cle, bloc in etat.items():
        if cle.startswith("_") or not isinstance(bloc, dict):
            continue
        sortie.extend(x for x in bloc.get("signaux", []) if isinstance(x, dict))
    sortie.sort(key=lambda x: x.get("vu") or 0)
    return sortie
