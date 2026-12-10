"""Appels Telegram Bot API, sans dependance (urllib)."""
import json
import time
import urllib.error
import urllib.request


class Telegram:
    def __init__(self, token):
        self.base = "https://api.telegram.org/bot" + token + "/"
        self._pause_jusqua = 0.0

    def appel(self, methode, timeout=20, **params):
        params = {k: v for k, v in params.items() if v is not None}
        for k in ("reply_markup",):
            if k in params and not isinstance(params[k], str):
                params[k] = json.dumps(params[k])
        req = urllib.request.Request(self.base + methode,
                                     data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r).get("result")
        except urllib.error.HTTPError as e:
            try:
                err = json.load(e)
            except Exception:
                err = {"description": str(e)}
            desc = str(err.get("description", ""))
            if "not modified" in desc:
                return True
            attente = (err.get("parameters") or {}).get("retry_after")
            if attente:
                self._pause_jusqua = time.time() + float(attente)
            print("[telegram] " + methode + " : " + desc[:160])
            return None
        except Exception as e:
            print("[telegram] " + methode + " : " + str(e)[:160])
            return None

    def peut_editer(self):
        return time.time() >= self._pause_jusqua

    def envoyer(self, chat, texte, boutons=None, reponse_forcee=False):
        markup = {"inline_keyboard": boutons} if boutons else None
        if reponse_forcee:
            markup = {"force_reply": True, "selective": True}
        r = self.appel("sendMessage", chat_id=chat, text=texte, parse_mode="HTML",
                       disable_web_page_preview=True, reply_markup=markup)
        return (r or {}).get("message_id") if isinstance(r, dict) else None

    def envoyer_photo(self, chat, photo, legende, boutons=None):
        r = self.appel("sendPhoto", timeout=40, chat_id=chat, photo=photo,
                       caption=legende, parse_mode="HTML",
                       reply_markup={"inline_keyboard": boutons} if boutons else None)
        return (r or {}).get("message_id") if isinstance(r, dict) else None

    def editer(self, chat, message_id, texte, boutons=None, photo=False):
        markup = {"inline_keyboard": boutons or []}
        if photo:
            r = self.appel("editMessageCaption", chat_id=chat, message_id=message_id,
                           caption=texte, parse_mode="HTML", reply_markup=markup)
        else:
            r = self.appel("editMessageText", chat_id=chat, message_id=message_id,
                           text=texte, parse_mode="HTML", disable_web_page_preview=True,
                           reply_markup=markup)
        return r is not None

    def repondre_bouton(self, callback_id, texte="", alerte=False):
        self.appel("answerCallbackQuery", callback_query_id=callback_id,
                   text=texte[:190] or None, show_alert=alerte)

    def mises_a_jour(self, offset, attente=1):
        # getUpdates a son propre parametre "timeout" (attente longue cote
        # Telegram) : on ne passe pas par appel(), dont "timeout" est local.
        params = {"offset": offset, "timeout": attente,
                  "allowed_updates": ["message", "callback_query"]}
        req = urllib.request.Request(self.base + "getUpdates",
                                     data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=attente + 15) as rep:
                return json.load(rep).get("result") or []
        except Exception as e:
            print("[telegram] getUpdates : " + str(e)[:120])
            time.sleep(2)
            return []
