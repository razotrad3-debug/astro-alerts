// Fonctions pures : calculs (portage de calc-engine / Bitunix Assistant),
// signature Bitunix, mise en forme. Testees contre la version Python.

export const MMR = 0.005, TAKER = 0.0006, MAKER = 0.0002;

export class ErreurCalcul extends Error {}

// ── calculs ──────────────────────────────────────────────────
export function liquidation(sens, entree, levier) {
  return sens === "long" ? entree * (1 - 1 / levier + MMR) : entree * (1 + 1 / levier - MMR);
}

export function levierMaxSur(sens, entree, stop, levierMax) {
  for (let lev = Math.floor(levierMax); lev >= 1; lev--) {
    const liq = liquidation(sens, entree, lev);
    if (sens === "long" ? liq < stop : liq > stop) return lev;
  }
  return null;
}

export function devis(sens, entree, stop, risque, solde, levierMax, fraisInclus = true) {
  if (!(entree > 0 && stop > 0)) throw new ErreurCalcul("prix invalides");
  if (!(risque > 0)) throw new ErreurCalcul("le risque doit être positif");
  if (!(solde > 0)) throw new ErreurCalcul("ton solde futures Bitunix est à 0 : dépose des USDT pour pouvoir entrer");
  if ((sens === "long" && stop >= entree) || (sens === "short" && stop <= entree))
    throw new ErreurCalcul("le prix a déjà passé le SL");
  const levMax = levierMaxSur(sens, entree, stop, levierMax);
  if (levMax === null) throw new ErreurCalcul("aucun levier ne garde la liquidation après le SL");
  const dist = Math.abs(entree - stop);
  const fraisUnit = TAKER * (entree + stop);
  const risquePrix = fraisInclus ? (dist + fraisUnit > 0 ? risque * dist / (dist + fraisUnit) : risque) : risque;
  const qte = risquePrix / dist;
  const valeur = qte * entree;
  let besoin = Math.ceil(valeur / solde);
  if (!(besoin >= 1)) besoin = 1;
  if (besoin > levMax) {
    const max = solde * levMax * dist / entree;
    throw new ErreurCalcul("pas assez de solde : avec " + solde.toFixed(2).replace(".", ",") + " USDT, tu peux risquer au maximum "
      + (Math.floor(max * 100) / 100).toFixed(2).replace(".", ",") + " USDT sur ce trade");
  }
  const perte = qte * dist + (fraisInclus ? qte * TAKER * (entree + stop) : 0);
  return { sens, entree, stop, qte, valeur, perte_au_stop: perte, levier: levMax,
           levier_min: Math.min(besoin, levMax), marge: valeur / levMax, liquidation: liquidation(sens, entree, levMax) };
}

export function risqueMax(sens, entree, stop, solde, levierMax) {
  const lev = levierMaxSur(sens, entree, stop, levierMax);
  if (!lev || !(entree > 0)) return 0;
  return solde * lev * Math.abs(entree - stop) / entree;
}

export function breakEven(sens, entree, stop, qte, part = 0.5, tpMaker = true) {
  const s = sens === "long" ? 1 : -1;
  const d = s * (entree - stop);
  if (!(entree > 0 && stop > 0 && qte > 0 && part > 0 && part <= 1) || d <= 0) return null;
  const fT = tpMaker ? MAKER : TAKER;
  const reste = 1 - part;
  const tp = (part * s * entree + reste * d + TAKER * entree + reste * TAKER * stop) / (part * (s - fT));
  if (!(Number.isFinite(tp) && tp > 0)) return null;
  return { prix: tp, rr: s * (tp - entree) / d, qte: qte * part };
}

export function caler(v, pas) {
  return pas > 0 ? arrondiPas(Math.floor(v / pas + 1e-9) * pas, pas) : v;
}

export function calerLoin(prix, tick, sens) {
  if (!(tick > 0)) return prix;
  const n = sens === "long" ? Math.ceil(prix / tick - 1e-9) : Math.floor(prix / tick + 1e-9);
  return arrondiPas(n * tick, tick);
}

function arrondiPas(v, pas) {
  const dec = Math.max(0, Math.round(-Math.log10(pas)));
  return Number(v.toFixed(Math.min(dec, 12)));
}

// ── signature Bitunix (meme algorithme que bitunix-client) ────
async function sha256Hex(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map(b => b.toString(16).padStart(2, "0")).join("");
}

export async function signer(apiKey, apiSecret, querySigne, body, nonce, horodatage) {
  const digest = await sha256Hex(nonce + horodatage + apiKey + querySigne + body);
  return sha256Hex(digest + apiSecret);
}

export function txt(x) {
  let s = Number(x).toFixed(8);
  if (s.includes(".")) s = s.replace(/0+$/, "").replace(/\.$/, "");
  return s;
}

// ── mise en forme (identique a l'alerte du watcher) ───────────
export const h = x => String(x ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function groupes(entier) {
  return entier.replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

export function px(x) {
  if (x === null || x === undefined || x === "") return "?";
  x = Number(x);
  let t;
  if (x >= 1000) {
    t = x.toFixed(1);
    if (t.endsWith(".0")) t = t.slice(0, -2);
  } else if (x >= 1) t = x.toFixed(4).replace(/0+$/, "").replace(/\.$/, "");
  else t = x.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  const [e, d] = t.split(".");
  return groupes(e) + (d ? "," + d : "");
}

export function qt(x) {
  const t = Number(x).toFixed(6).replace(/0+$/, "").replace(/\.$/, "") || "0";
  return t.replace(".", ",");
}

export function usd(x, signe = false) {
  x = Number(x);
  const a = Math.abs(x).toFixed(2).split(".");
  const s = signe ? (x >= 0 ? "+" : "-") : (x < 0 ? "-" : "");
  return s + groupes(a[0]) + "," + a[1] + " $";
}

export function pct(x, signe = true) {
  x = Number(x);
  return ((signe && x >= 0) ? "+" : "") + x.toFixed(2).replace(".", ",") + " %";
}

export const baseDe = sym => (sym && sym.endsWith("USDT") ? sym.slice(0, -4) : (sym || "?"));
export const symboleDe = t => (String(t || "BTC").toUpperCase().replace(/\$|USDT|\//g, "") + "USDT");

export function nombreSaisi(texte) {
  let t = String(texte || "").trim().toLowerCase().replace(/\$|\s/g, "").replace(",", ".");
  const mult = t.endsWith("k") ? 1000 : 1;
  t = t.replace(/k$/, "");
  if (!/^\d+(\.\d+)?$/.test(t)) return null;
  return Number(t) * mult;
}

export const bouton = (text, data) => ({ text, callback_data: data });
export const g = x => String(Number(Number(x).toFixed(8)));    // "{:g}"
