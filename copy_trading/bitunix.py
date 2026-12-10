"""Client Bitunix Futures, portage Python de bitunix-client (Rust).

Meme signature que l'app Bitunix Assistant, verifiee contre le test
`known_signature_matches_powershell_output` du client Rust :
  digest = sha256_hex(nonce + timestamp + api_key + query_trie + body)
  sign   = sha256_hex(digest + api_secret)
- timestamp : UTC "YYYYMMDDHHmmss"
- query_trie : parametres tries par cle, colles "cle1val1cle2val2"
- body : JSON compact, sans espaces
"""
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone


class ErreurBitunix(Exception):
    pass


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def signer(api_key, api_secret, query_signe, body, nonce, horodatage):
    digest = sha256_hex(nonce + horodatage + api_key + query_signe + body)
    return sha256_hex(digest + api_secret)


def lire_env(chemin: str) -> dict:
    env = {}
    with open(chemin, encoding="utf-8") as f:
        for ligne in f:
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#") or "=" not in ligne:
                continue
            k, v = ligne.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def _txt(x, decimales=8) -> str:
    s = ("{:." + str(decimales) + "f}").format(float(x))
    return s.rstrip("0").rstrip(".") if "." in s else s


class Bitunix:
    def __init__(self, api_key, api_secret, base_url, simulation=False):
        if not (api_key and api_secret and base_url):
            raise ErreurBitunix("cle API Bitunix incomplete")
        self.k, self.s = api_key, api_secret
        self.base = base_url.rstrip("/")
        self.simulation = simulation
        self._paires = {}

    @classmethod
    def depuis_fichier(cls, chemin, simulation=False):
        env = lire_env(chemin)
        return cls(env.get("BITUNIX_API_KEY"), env.get("BITUNIX_API_SECRET"),
                   env.get("BITUNIX_BASE_URL"), simulation)

    # ── transport ──────────────────────────────────────────────
    def _envoyer(self, methode, chemin, query=None, body=None, signe=True):
        query = {k: str(v) for k, v in (query or {}).items()}
        url = self.base + chemin
        if query:
            url += "?" + urllib.parse.urlencode(sorted(query.items()))
        corps = json.dumps(body, separators=(",", ":")) if body is not None else ""
        entetes = {"language": "en-US", "Content-Type": "application/json"}
        if signe:
            nonce = uuid.uuid4().hex
            ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            q = "".join(k + v for k, v in sorted(query.items()))
            entetes.update({"api-key": self.k, "nonce": nonce, "timestamp": ts,
                            "sign": signer(self.k, self.s, q, corps, nonce, ts)})
        req = urllib.request.Request(url, data=corps.encode() if body is not None else None,
                                     headers=entetes, method=methode)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                texte = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise ErreurBitunix("HTTP " + str(e.code) + " : "
                                + e.read().decode("utf-8", "replace")[:300])
        except Exception as e:
            raise ErreurBitunix("reseau : " + str(e))
        try:
            env = json.loads(texte)
        except ValueError:
            raise ErreurBitunix("reponse illisible : " + texte[:200])
        if env.get("code") != 0:
            raise ErreurBitunix(str(env.get("msg") or "erreur") + " (code "
                                + str(env.get("code")) + ")")
        return env.get("data")

    def _get(self, chemin, query=None, signe=True):
        return self._envoyer("GET", chemin, query, None, signe)

    def _post(self, chemin, body):
        return self._envoyer("POST", chemin, None, body, True)

    # ── lecture ────────────────────────────────────────────────
    def solde(self) -> dict:
        d = self._get("/api/v1/futures/account", {"marginCoin": "USDT"})
        if isinstance(d, list):
            d = d[0] if d else {}
        return {"disponible": float(d.get("available") or 0),
                "marge": float(d.get("margin") or 0),
                "mode": d.get("positionMode") or ""}

    def paire(self, symbole: str) -> dict:
        p = self._paires.get(symbole)
        if p and time.time() - p["_t"] < 3600:
            return p
        lst = self._get("/api/v1/futures/market/trading_pairs",
                        {"symbols": symbole}, signe=False) or []
        brut = next((x for x in lst if x.get("symbol") == symbole), None)
        if not brut:
            raise ErreurBitunix("paire " + symbole + " introuvable sur Bitunix")
        p = {"symbole": symbole,
             "pas_qte": 10 ** -int(brut.get("basePrecision") or 0),
             "tick": 10 ** -int(brut.get("quotePrecision") or 0),
             "qte_min": float(brut.get("minTradeVolume") or 0),
             "levier_max": int(brut.get("maxLeverage") or 1),
             "_t": time.time()}
        self._paires[symbole] = p
        return p

    def prix(self, symbole: str) -> dict:
        lst = self._get("/api/v1/futures/market/tickers",
                        {"symbols": symbole}, signe=False) or []
        t = next((x for x in lst if x.get("symbol") == symbole), None)
        if not t:
            raise ErreurBitunix("pas de prix pour " + symbole)
        return {"mark": float(t.get("markPrice") or 0),
                "dernier": float(t.get("lastPrice") or 0)}

    def positions(self, symbole=None) -> list:
        q = {"symbol": symbole} if symbole else {}
        return self._get("/api/v1/futures/position/get_pending_positions", q) or []

    def ordres_en_attente(self, symbole=None) -> list:
        q = {"limit": 100}
        if symbole:
            q["symbol"] = symbole
        d = self._get("/api/v1/futures/trade/get_pending_orders", q)
        if isinstance(d, dict):
            d = d.get("orderList") or []
        return d or []

    # ── ecriture ───────────────────────────────────────────────
    # En simulation, rien ne part : on renvoie un faux identifiant. Sert aux
    # essais sans risquer un centime.
    def _ecrire(self, chemin, body):
        if self.simulation:
            print("[SIMULATION] " + chemin + " " + json.dumps(body))
            return {"orderId": "SIMU-" + uuid.uuid4().hex[:8]}
        return self._post(chemin, body)

    def marge_isolee(self, symbole):
        try:
            self._ecrire("/api/v1/futures/account/change_margin_mode",
                         {"symbol": symbole, "marginCoin": "USDT", "marginMode": "ISOLATION"})
        except ErreurBitunix:
            pass   # deja isolee, ou position ouverte : l'app l'ignore aussi

    def levier(self, symbole, levier: int):
        self._ecrire("/api/v1/futures/account/change_leverage",
                     {"symbol": symbole, "leverage": int(levier), "marginCoin": "USDT"})

    def ordre_marche(self, symbole, cote, qte, stop=None, reduce_only=False):
        body = {"symbol": symbole, "side": cote, "orderType": "MARKET",
                "qty": _txt(qte), "reduceOnly": bool(reduce_only)}
        if stop:
            body.update({"slPrice": _txt(stop), "slStopType": "MARK_PRICE",
                         "slOrderType": "MARKET"})
        return (self._ecrire("/api/v1/futures/trade/place_order", body) or {}).get("orderId", "")

    def limite_reduce(self, symbole, cote, qte, prix):
        body = {"symbol": symbole, "side": cote, "orderType": "LIMIT",
                "qty": _txt(qte), "price": _txt(prix), "reduceOnly": True,
                "effect": "GTC"}
        return (self._ecrire("/api/v1/futures/trade/place_order", body) or {}).get("orderId", "")

    def annuler(self, symbole, order_id):
        self._ecrire("/api/v1/futures/trade/cancel_orders",
                     {"symbol": symbole, "orderList": [{"orderId": str(order_id)}]})

    # ── TP/SL et fermeture (doc officielle, futures/tp_sl) ─────────
    def tpsl_en_attente(self, symbole=None) -> list:
        q = {"limit": 100}
        if symbole:
            q["symbol"] = symbole
        d = self._get("/api/v1/futures/tpsl/get_pending_orders", q)
        if isinstance(d, dict):
            d = d.get("orderList") or d.get("list") or []
        return d or []

    def deplacer_stop(self, symbole, position_id, prix):
        """Deplace le stop de la position. Le stop pose a l'entree vit dans
        les ordres TP/SL de la position : on le modifie. S'il n'y en a pas,
        on pose un stop de position (qui couvre toute la quantite)."""
        ordres = [o for o in self.tpsl_en_attente(symbole)
                  if str(o.get("positionId")) == str(position_id) and o.get("slPrice")]
        if not ordres:
            self._ecrire("/api/v1/futures/tpsl/position/place_order",
                         {"symbol": symbole, "positionId": str(position_id),
                          "slPrice": _txt(prix), "slStopType": "MARK_PRICE"})
            return
        for o in ordres:
            body = {"orderId": str(o.get("id")), "slPrice": _txt(prix),
                    "slStopType": "MARK_PRICE"}
            for k in ("slQty", "slOrderType", "tpPrice", "tpStopType", "tpOrderType",
                      "tpOrderPrice", "tpQty"):
                if o.get(k) not in (None, "", "0"):
                    body[k] = str(o[k])
            body.setdefault("slOrderType", "MARKET")
            self._ecrire("/api/v1/futures/tpsl/modify_order", body)

    def fermer_position(self, position_id):
        self._ecrire("/api/v1/futures/trade/flash_close_position",
                     {"positionId": str(position_id)})
