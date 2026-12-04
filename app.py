"""Bolão no WhatsApp: enquete + lembretes + lista de quem entrou, via WAHA.

- Post inicial (imagem + legenda + enquete) quando /data/iniciar existir e ainda não houver enquete.
- Recebe os votos pelo webhook poll.vote do WAHA e guarda quem votou o quê.
- Lembretes nos horários do config.json, respondendo à enquete, com a lista de quem já entrou.
- No fechamento manda o resumo só para o dono (privado).
"""
import base64
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WAHA = os.environ.get("WAHA_BASE_URL", "http://host.docker.internal:3002").rstrip("/")
KEY = os.environ["WAHA_API_KEY"]
SESSION = os.environ.get("WAHA_SESSION", "default")
TOKEN = os.environ["WEBHOOK_TOKEN"]
GROUP = os.environ["GROUP_ID"]
OWNER = os.environ["OWNER_CHAT"]
DATA = os.environ.get("DATA_DIR", "/data")
STATE = os.path.join(DATA, "state.json")
CFG = json.load(open(os.environ.get("CONFIG", "/app/config.json"), encoding="utf-8"))

TZ = timezone(timedelta(hours=CFG.get("fuso_horas", -3)))
SIM, NAO = CFG["opcao_sim"], CFG["opcao_nao"]


def quando(txt):
    return datetime.strptime(txt, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)


# (quando, tipo)
AGENDA = [(quando(t), "lembrete") for t in CFG["lembretes"]]
AGENDA += [(quando(CFG["ultima_chamada"]), "final"), (quando(CFG["fechamento"]), "fechar")]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bolao")
lock = threading.Lock()


def load():
    try:
        return json.load(open(STATE, encoding="utf-8"))
    except FileNotFoundError:
        return {"poll_id": None, "votes": {}, "names": {}, "done": []}


def save(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def call(method, path, body=None):
    data = json.dumps({"session": SESSION, **body}).encode() if body is not None else None
    req = urllib.request.Request(WAHA + path, data=data, method=method,
                                 headers={"X-Api-Key": KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def msg_key(mid):
    """'true_123@g.us_3EB0..._5511...@c.us' e variantes -> '3EB0...' (o pedaço sem @ e sem true/false)"""
    partes = [p for p in str(mid or "").split("_") if p and "@" not in p and p not in ("true", "false")]
    return partes[0] if partes else str(mid or "")


# ---------- nomes ----------
def resolver_nome(st, voter):
    """Usa só o nome que a pessoa colocou no próprio WhatsApp (pushname).
    Nunca o nome salvo na agenda do dono do bot, que é privado."""
    if voter in st["names"]:
        return st["names"][voter]
    nome, phone = None, None
    try:
        grupo = call("GET", f"/api/{SESSION}/groups/{urllib.parse.quote(GROUP)}")
        for p in grupo.get("Participants", []):
            if voter in (p.get("JID"), p.get("LID"), p.get("PhoneNumber")):
                phone = p.get("PhoneNumber")
                break
    except Exception:
        log.exception("participantes")
    for cid in [c for c in (phone, voter) if c]:
        if nome:
            break
        try:
            c = call("GET", f"/api/contacts?session={SESSION}&contactId={urllib.parse.quote(cid.replace('@s.whatsapp.net', '@c.us'))}")
            nome = c.get("pushname") or c.get("pushName") or None
        except Exception:
            pass
    if not nome:
        num = (phone or voter).split("@")[0]
        nome = f"…{num[-4:]}"
    st["names"][voter] = nome
    return nome


def dentro(st):
    return sorted([st["names"].get(v, v) for v, opts in st["votes"].items() if SIM in opts], key=str.lower)


# ---------- envios ----------
def post_inicial():
    st = load()
    if st["poll_id"]:
        return
    img_path = os.path.join(DATA, CFG.get("imagem", "bolao.jpg"))
    if os.path.exists(img_path):
        img = base64.b64encode(open(img_path, "rb").read()).decode()
        call("POST", "/api/sendImage", {"chatId": GROUP, "caption": CFG["legenda"],
                                        "file": {"mimetype": "image/jpeg", "filename": "bolao.jpg", "data": img}})
    else:
        call("POST", "/api/sendText", {"chatId": GROUP, "text": CFG["legenda"]})
    time.sleep(3)
    r = call("POST", "/api/sendPoll", {"chatId": GROUP, "poll": {
        "name": CFG["pergunta"], "options": [SIM, NAO], "multipleAnswers": False}})
    st["poll_id"] = r.get("id")
    st["poll_key"] = msg_key(r.get("id"))
    save(st)
    log.info("enquete postada: %s", st["poll_id"])
    call("POST", "/api/sendText", {"chatId": OWNER, "text": "🍀 Bolão postado no grupo. Lembretes rodando."})


def texto_lembrete(tipo, nomes):
    n = len(nomes)
    lista = ("\n" + "\n".join(f"• {x}" for x in nomes)) if nomes else ""
    cab = CFG["titulo_final"] if tipo == "final" else CFG["titulo_lembrete"]
    chamada = "\n\n" + CFG["chamada"]
    if n:
        corpo = f"\n\nJá {'é' if n == 1 else 'são'} *{n}* no bolão:{lista}"
    else:
        corpo = "\n\nAinda dá tempo de ser o primeiro! 😄"
    # chamada antes da lista: o WhatsApp corta mensagem longa ("ler mais") e a lista fica no fim
    return cab + chamada + corpo


def disparar(tipo):
    st = load()
    nomes = dentro(st)
    if tipo == "fechar":
        nao = [st["names"].get(v, v) for v, o in st["votes"].items() if NAO in o]
        txt = (f"🍀 *Bolão fechado!* {len(nomes)} confirmados:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(nomes, 1))
               + (f"\n\n❌ Não vão: {len(nao)}" if nao else "")
               + "\n\nAgora é definir quantos jogos e o valor da cota.")
        call("POST", "/api/sendText", {"chatId": OWNER, "text": txt})
        return
    body = {"chatId": GROUP, "text": texto_lembrete(tipo, nomes)}
    if st.get("poll_id"):
        body["reply_to"] = st["poll_id"]
    call("POST", "/api/sendText", body)


def agenda_loop():
    while True:
        try:
            if os.path.exists(os.path.join(DATA, "iniciar")):
                post_inicial()
            st = load()
            agora = datetime.now(TZ)
            for hora, tipo in AGENDA:
                chave = hora.isoformat()
                if chave in st["done"] or not st["poll_id"]:
                    continue
                if hora <= agora <= hora + timedelta(minutes=45):
                    log.info("disparando %s %s", tipo, chave)
                    disparar(tipo)
                    with lock:
                        st = load()
                        st["done"].append(chave)
                        save(st)
                elif agora > hora + timedelta(minutes=45):  # perdeu a janela (ex.: reinício)? pula
                    with lock:
                        st = load()
                        st["done"].append(chave)
                        save(st)
                    log.warning("pulado (fora da janela): %s %s", tipo, chave)
        except Exception:
            log.exception("agenda")
        time.sleep(30)


def on_vote(payload):
    vote, poll = payload.get("vote") or {}, payload.get("poll") or {}
    with lock:
        st = load()
        if not st.get("poll_key") or msg_key(poll.get("id")) != st["poll_key"]:
            return
        voter = vote.get("participant") or vote.get("from")
        if not voter or vote.get("fromMe"):
            return
        st["votes"][voter] = vote.get("selectedOptions") or []
        nome = resolver_nome(st, voter)
        save(st)
    log.info("voto: %s -> %s", nome, vote.get("selectedOptions"))


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        st = load()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        self.wfile.write(json.dumps({"poll": bool(st["poll_id"]), "dentro": dentro(st),
                                     "votos": len(st["votes"])}, ensure_ascii=False).encode())

    def do_POST(self):
        ok = self.path == f"/webhook/{TOKEN}"
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        self.send_response(200 if ok else 404)
        self.end_headers()
        if not ok:
            return
        try:
            ev = json.loads(body or b"{}")
            if ev.get("event") == "poll.vote":
                on_vote(ev.get("payload") or {})
        except Exception:
            log.exception("webhook")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    log.info("bolão no ar; %d horários", len(AGENDA))
    threading.Thread(target=agenda_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
