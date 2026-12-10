# Astro Copy Trading

Bot Telegram qui copie les trades d'Astro sur Bitunix, **avec ton accord à chaque trade**.
Il tourne sur le PC (la clé Bitunix ne quitte jamais la machine) et lit les trades
que le watcher GitHub publie dans `state.json` (bloc `signaux`).

## Le groupe

Un groupe Telegram avec les **Sujets** activés, le bot `@astro_short_watcher_bot`
administrateur (droit « Gérer les sujets »). Envoie `/start` dans le groupe :
le bot crée lui-même ses deux sujets.

- **📈 Trades d'Astro** : l'alerte du watcher (image, entrée, stop, TP, ce qu'il
  explique) + le prix Bitunix en direct. « Tu rentres ? » → « Combien tu risques ? »
  → récapitulatif (quantité, levier, marge, break-even) → **Entrer**.
- **💼 Mes trades** : une carte par position Bitunix ouverte (copiée ou manuelle),
  en direct : déplacer le stop, stop au break-even, ajouter un TP, annuler les TP,
  fermer 25 % / 50 % / tout (avec confirmation).

Seul ton compte Telegram (`TELEGRAM_CHAT_ID` du watcher) peut appuyer sur les boutons.

## Ce que fait « Entrer » (identique à Bitunix Assistant)

1. Marge isolée, levier = le plus haut dont la liquidation reste au-delà du stop.
2. Ordre au marché, stop attaché (prix mark).
3. Taille calculée sur le risque choisi, frais d'entrée et de sortie inclus (bouton).
4. TP break-even : 50 % fermés (ordre limite) au prix où le trade ne peut plus
   perdre, frais compris, même si le reste sort au stop d'origine.

Quand Astro annonce une clôture : « TP 20 % » → 20 % de la position de départ
fermés ; « fully closed » → tout fermé ; « TP some » sans chiffre → le bot te demande.

## Lancer

```powershell
.\copy_trading\installer_demarrage.ps1   # démarre maintenant + à chaque session Windows
```

Journal : `copy_trading\bot.log`. `/test` dans le groupe rejoue le dernier trade
d'Astro **sans aucun ordre réel**.

## Réglages (facultatif, `copy_trading\.env`)

| Clé | Défaut | Rôle |
|---|---|---|
| `COPY_RISQUES` | `10,20,30,50,100` | boutons de montant |
| `COPY_FRAIS_INCLUS` | `1` | frais comptés dans le risque par défaut |
| `COPY_BE_PART` | `50` | % fermé au break-even |
| `COPY_OFFRE_MIN` | `30` | durée de vie d'une proposition |
| `COPY_SIMULATION` | `0` | `1` = aucun ordre réel |
| `BITUNIX_ENV` | `..\blofin-assistant (Bitunix+BloFin)\secrets\bitunix.env` | clé API |
