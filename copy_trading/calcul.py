"""Calculs de position, portage fidele de calc-engine (Bitunix Assistant).

Memes formules, memes constantes, memes arrondis que l'app :
- taille : risque / distance au stop, frais d'entree et de sortie au stop
  inclus si demande (quote_trade_fees_included) ;
- levier : le plus haut dont la liquidation reste au-dela du stop
  (optimize_leverage, formule Pine "Position Sizer 99", mmr 0,5 %) ;
- break-even : prix du TP ou fermer une part rend le trade nul, frais
  compris, si le reste sort au stop d'origine (breakeven_partial_close),
  arrondi au tick en s'eloignant de l'entree comme le fait l'app.
"""
import math

MMR = 0.005
TAKER = 0.0006
MAKER = 0.0002


class ErreurCalcul(Exception):
    pass


def _s(sens):
    return 1.0 if sens == "long" else -1.0


def liquidation(sens, entree, levier):
    l = float(levier)
    if sens == "long":
        return entree * (1 - 1 / l + MMR)
    return entree * (1 + 1 / l - MMR)


def levier_max_sur(sens, entree, stop, levier_max):
    for lev in range(int(levier_max), 0, -1):
        liq = liquidation(sens, entree, lev)
        if (liq < stop) if sens == "long" else (liq > stop):
            return lev
    return None


def risque_prix_frais_inclus(entree, stop, risque):
    dist = abs(entree - stop)
    frais = TAKER * (entree + stop)
    return risque * dist / (dist + frais) if dist + frais > 0 else risque


def devis(sens, entree, stop, risque, solde, levier_max, frais_inclus=True):
    """Equivalent de calc_quote + calc_plan au levier par defaut (le max sur)."""
    if entree <= 0 or stop <= 0:
        raise ErreurCalcul("prix invalides")
    if risque <= 0:
        raise ErreurCalcul("le risque doit etre positif")
    if solde <= 0:
        raise ErreurCalcul("solde nul sur Bitunix")
    if (sens == "long" and stop >= entree) or (sens == "short" and stop <= entree):
        raise ErreurCalcul("le prix a deja depasse le stop")

    lev_max = levier_max_sur(sens, entree, stop, levier_max)
    if lev_max is None:
        raise ErreurCalcul("aucun levier ne garde la liquidation apres le stop")

    dist = abs(entree - stop)
    risque_prix = risque_prix_frais_inclus(entree, stop, risque) if frais_inclus else risque
    qte = risque_prix / dist
    valeur = qte * entree
    besoin = math.ceil(valeur / solde)
    besoin = besoin if besoin >= 1 else 1
    if besoin > lev_max:
        max_risque = solde * lev_max * dist / entree
        raise ErreurCalcul(
            "position trop grosse pour ton solde : risque max sur ce setup "
            + "{:.2f} $".format(max_risque))
    perte = qte * dist + (qte * TAKER * (entree + stop) if frais_inclus else 0)
    return {"sens": sens, "entree": entree, "stop": stop, "qte": qte,
            "valeur": valeur, "perte_au_stop": perte, "risque_prix": risque_prix,
            "levier": lev_max, "levier_min": min(besoin, lev_max),
            "marge": valeur / lev_max, "liquidation": liquidation(sens, entree, lev_max)}


def risque_max(sens, entree, stop, solde, levier_max):
    lev = levier_max_sur(sens, entree, stop, levier_max)
    if not lev or entree <= 0:
        return 0.0
    return solde * lev * abs(entree - stop) / entree


def break_even(sens, entree, stop, qte, part=0.5, tp_maker=True):
    s = _s(sens)
    d = s * (entree - stop)
    if not (entree > 0 and stop > 0 and qte > 0 and 0 < part <= 1) or d <= 0:
        return None
    f_t = MAKER if tp_maker else TAKER
    reste = 1 - part
    tp = (part * s * entree + reste * d + TAKER * entree + reste * TAKER * stop) \
        / (part * (s - f_t))
    if not (math.isfinite(tp) and tp > 0):
        return None
    return {"prix": tp, "rr": s * (tp - entree) / d, "qte": qte * part}


def caler(valeur, pas):
    """snap_to_step de l'app : arrondi vers le bas sur le pas."""
    if pas <= 0:
        return valeur
    return math.floor(valeur / pas + 1e-9) * pas


def caler_loin(prix, tick, sens):
    """Arrondi du TP break-even en s'eloignant de l'entree (beTp de l'app)."""
    if tick <= 0:
        return prix
    if sens == "long":
        return math.ceil(prix / tick - 1e-9) * tick
    return math.floor(prix / tick + 1e-9) * tick
