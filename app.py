"""Bolão no WhatsApp: enquete + lembretes + lista de quem entrou, via WAHA.

- Post inicial (imagem + legenda + enquete) quando /data/iniciar existir e ainda não houver enquete.
- Recebe os votos pelo webhook poll.vote do WAHA e guarda quem votou o quê.
- Lembretes nos horários do config.json, respondendo à enquete, com a lista de quem já entrou.
- No fechamento manda o resumo só para o dono (privado).
- Cobrança (opcional, bloco "cobranca" do config.json): chama cada participante no privado com valor e Pix,
  lê o comprovante (foto/PDF) com o Claude, confere e avisa o dono. Comandos do dono: /cobrar, /bolao, /pago Nome.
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


# ================= COBRANÇA =================
# Depois que a lista fecha: o bot chama cada participante no privado com o valor e a chave Pix,
# espera o comprovante (foto ou PDF), lê com o Claude e confere valor/destinatário/data.
# Lembretes só quando o dono mandar /cobrar (nada de cobrança automática todo dia).
import csv
import hashlib
import hmac as _hmac
import random
import re
import unicodedata

COB = CFG.get("cobranca") or {}
PIX_KEY = os.environ.get("PIX_KEY", "")
PIX_NOME = os.environ.get("PIX_NOME", "")
COTA = float(COB.get("cota", 0) or 0)
PRAZO = COB.get("prazo", "")
PRIMEIRA = quando(COB["primeira_cobranca"]) if COB.get("primeira_cobranca") else None
DATA_MINIMA = COB.get("pagamentos_a_partir_de", "")  # comprovante com data anterior vai para conferência
APROVADO = os.path.join(DATA, "cobranca_aprovada")  # a 1ª cobrança automática só sai se este arquivo existir
COMPROV = os.path.join(DATA, "comprovantes")
USAGE_LOG = os.environ.get("USAGE_LOG", "")  # opcional: CSV com tokens e custo de cada leitura
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5")
CLAUDE_PRICE = (0.10, 0.50)  # US$ por milhão de tokens (entrada, saída) — só para o CSV de custo
cobrando = threading.Lock()


def digits(jid):
    return "".join(c for c in str(jid or "").split("@")[0].split(":")[0] if c.isdigit())


OWNER_NUM = digits(OWNER)


def norm(t):
    t = unicodedata.normalize("NFKD", str(t or "").strip().lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def primeiro_nome(nome):
    n = re.sub(r"[^\w\s.-]", "", nome or "", flags=re.UNICODE).strip()
    return (n.split() or [nome or ""])[0]


def reais(v):
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def preencher(modelo, nome):
    return modelo.format(nome=primeiro_nome(nome), valor=reais(COTA), pix=PIX_KEY, recebedor=PIX_NOME, prazo=PRAZO)


def participantes(st):
    """id do voto (LID) -> {nome, chat} de quem votou SIM, sem o dono.
    O voto chega com LID; o privado precisa do número, que vem da lista de participantes do grupo."""
    tel = {}
    try:
        for p in call("GET", f"/api/{SESSION}/groups/{urllib.parse.quote(GROUP)}").get("Participants", []):
            if p.get("LID") and p.get("PhoneNumber"):
                tel[p["LID"]] = p["PhoneNumber"]
    except Exception:
        log.exception("participantes do grupo")
    st.setdefault("phones", {})
    st["phones"].update(tel)
    out = {}
    for lid, opts in st["votes"].items():
        if SIM not in opts:
            continue
        phone = st["phones"].get(lid)
        if digits(phone) == OWNER_NUM or digits(lid) == OWNER_NUM:
            continue
        chat = phone.replace("@s.whatsapp.net", "@c.us") if phone else lid
        out[lid] = {"nome": st["names"].get(lid, "…"), "chat": chat}
    return out


def enviar_texto(chat, texto):
    call("POST", "/api/sendText", {"chatId": chat, "text": texto})


def cobrar(origem):
    """1ª mensagem (ou lembrete) no privado de quem ainda não pagou, espaçada para não parecer spam."""
    if not cobrando.acquire(blocking=False):
        enviar_texto(OWNER, "⏳ Já estou mandando as cobranças, espera terminar.")
        return
    try:
        with lock:
            st = load()
            alvo = participantes(st)
            save(st)
        pag = st.get("pag", {})
        fila = [(lid, p) for lid, p in alvo.items() if pag.get(lid, {}).get("status") not in ("pago", "conferir")]
        if not fila:
            enviar_texto(OWNER, "🎉 Todo mundo já pagou (ou está para você conferir). Nada para cobrar.")
            return
        enviar_texto(OWNER, f"📨 Mandando no privado para *{len(fila)}* pessoas, uma a cada 30–60 s "
                            f"(~{round(len(fila) * 45 / 60)} min).")
        ok = falhou = 0
        for i, (lid, p) in enumerate(fila):
            primeira = not pag.get(lid, {}).get("cobrado_em")
            try:
                enviar_texto(p["chat"], preencher(COB["texto_primeira"] if primeira else COB["texto_lembrete"], p["nome"]))
                ok += 1
                with lock:
                    st = load()
                    reg = st.setdefault("pag", {}).setdefault(lid, {"status": "cobrado"})
                    reg.setdefault("cobrado_em", []).append(datetime.now(TZ).isoformat(timespec="minutes"))
                    reg["chat"] = p["chat"]
                    save(st)
            except Exception:
                falhou += 1
                log.exception("cobrança para %s", p["nome"])
            if i < len(fila) - 1:
                time.sleep(random.uniform(30, 60))
        enviar_texto(OWNER, f"✅ Cobrança ({origem}) enviada para {ok} pessoas" + (f" — ⚠️ {falhou} falharam" if falhou else "") + ".")
    finally:
        cobrando.release()


def resumo():
    with lock:
        st = load()
        alvo = participantes(st)
        save(st)
    pag = st.get("pag", {})
    status = lambda lid: pag.get(lid, {}).get("status")
    pagos = sorted([p["nome"] for lid, p in alvo.items() if status(lid) == "pago"], key=str.lower)
    conf = sorted([p["nome"] for lid, p in alvo.items() if status(lid) == "conferir"], key=str.lower)
    falta = sorted([p["nome"] for lid, p in alvo.items() if status(lid) not in ("pago", "conferir")], key=str.lower)
    linhas = [f"🍀 *Bolão — pagamentos* (prazo {PRAZO})", f"✅ Pagos: *{len(pagos)}* de {len(alvo)} → {reais(len(pagos) * COTA)}"]
    if conf:
        linhas += ["", f"👀 *Para você conferir ({len(conf)}):*"] + [f"• {n}" for n in conf]
    if falta:
        linhas += ["", f"⏳ *Faltam ({len(falta)}):*"] + [f"• {n}" for n in falta]
    if pagos:
        linhas += ["", "✅ *Pagos:*"] + [f"• {n}" for n in pagos]
    linhas += ["", "Comandos: */cobrar* (lembrete p/ quem falta) · */pago Nome* (confirma na mão) · */bolao*",
               "⚠️ Confira no extrato do banco antes de registrar os jogos."]
    return "\n".join(linhas)


# ---------- mídia: o WAHA (plano Core) não baixa arquivos, então a gente descriptografa ----------
def _hkdf(key, length, info):
    prk = _hmac.new(b"\0" * 32, key, hashlib.sha256).digest()
    out, block, i = b"", b"", 1
    while len(out) < length:
        block = _hmac.new(prk, block + info + bytes([i]), hashlib.sha256).digest()
        out += block
        i += 1
    return out[:length]


def baixar_midia(m, info):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    keys = _hkdf(base64.b64decode(m["mediaKey"]), 112, info)
    iv, ck, mk = keys[:16], keys[16:48], keys[48:80]
    url = m.get("URL") or m.get("url") or "https://mmg.whatsapp.net" + (m.get("directPath") or m.get("DirectPath"))
    enc = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "WhatsApp/2"}), timeout=60).read()
    body, mac = enc[:-10], enc[-10:]
    if not _hmac.compare_digest(_hmac.new(mk, iv + body, hashlib.sha256).digest()[:10], mac):
        raise ValueError("MAC da mídia não confere")
    dec = Cipher(algorithms.AES(ck), modes.CBC(iv)).decryptor()
    plain = dec.update(body) + dec.finalize()
    return plain[:-plain[-1]]


def midia_da_msg(msg):
    """-> (dict da mídia, info do HKDF, mimetype) ou None"""
    if msg.get("imageMessage"):
        m = msg["imageMessage"]
        return m, b"WhatsApp Image Keys", m.get("mimetype") or "image/jpeg"
    doc = msg.get("documentMessage") or ((msg.get("documentWithCaptionMessage") or {}).get("message") or {}).get("documentMessage")
    if doc:
        return doc, b"WhatsApp Document Keys", doc.get("mimetype") or "application/pdf"
    return None


SCHEMA = {
    "type": "object",
    "properties": {
        "e_comprovante_pix": {"type": "boolean"},
        "valor": {"type": ["number", "null"], "description": "valor transferido em reais, ex. 50.0"},
        "data": {"type": ["string", "null"], "description": "data do pagamento AAAA-MM-DD"},
        "destinatario_nome": {"type": ["string", "null"]},
        "destinatario_chave": {"type": ["string", "null"], "description": "chave Pix do recebedor como aparece (pode estar mascarada)"},
        "pagador_nome": {"type": ["string", "null"]},
        "observacao": {"type": "string", "description": "algo estranho no comprovante, ou vazio"},
    },
    "required": ["e_comprovante_pix", "valor", "data", "destinatario_nome", "destinatario_chave", "pagador_nome", "observacao"],
    "additionalProperties": False,
}


def ler_comprovante(dados, mime):
    import anthropic
    b64 = base64.b64encode(dados).decode()
    if mime == "application/pdf":
        bloco = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}
    else:
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            mime = "image/jpeg"
        bloco = {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
    t0 = time.time()
    r = anthropic.Anthropic().messages.create(
        model=CLAUDE_MODEL, max_tokens=2048,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": [bloco, {"type": "text", "text":
            "Este arquivo deveria ser um comprovante de Pix de um bolão. Extraia os dados exatamente como aparecem. "
            "Se não for um comprovante de transferência/Pix concluída, marque e_comprovante_pix=false."}]}])
    if USAGE_LOG:
        try:
            custo = r.usage.input_tokens / 1e6 * CLAUDE_PRICE[0] + r.usage.output_tokens / 1e6 * CLAUDE_PRICE[1]
            novo = not os.path.exists(USAGE_LOG)
            with open(USAGE_LOG, "a", newline="") as f:
                w = csv.writer(f)
                if novo:
                    w.writerow(["data", "modelo", "tokens_entrada", "tokens_saida", "custo_usd", "segundos"])
                w.writerow([datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), r.model, r.usage.input_tokens,
                            r.usage.output_tokens, f"{custo:.6f}", round(time.time() - t0, 1)])
        except Exception:
            log.exception("usage log")
    if r.stop_reason != "end_turn":
        raise ValueError(f"leitura parou: {r.stop_reason}")
    return json.loads(next(b.text for b in r.content if b.type == "text"))


def conferir(a):
    """-> lista de problemas (vazia = ok). Na dúvida, vai para o dono conferir — nunca recusa sozinho."""
    if not a.get("e_comprovante_pix"):
        return ["não parece um comprovante de Pix"]
    prob = []
    v = a.get("valor")
    if v is None or abs(float(v) - COTA) > 0.009:
        prob.append(f"valor {reais(float(v))}" if v is not None else "valor não encontrado")
    chave, nome = norm(a.get("destinatario_chave")), norm(a.get("destinatario_nome"))
    user = norm(PIX_KEY.split("@")[0])
    chave_ok = bool(chave and user) and (user in chave or (chave[:3] == user[:3] and "@" in chave))  # chave mascarada
    nome_ok = bool(PIX_NOME) and norm(PIX_NOME).split()[0] in nome
    if not (chave_ok or nome_ok):
        prob.append(f"destinatário: {a.get('destinatario_nome') or '?'} / {a.get('destinatario_chave') or '?'}")
    d = a.get("data") or ""
    if d and DATA_MINIMA and d < DATA_MINIMA:
        prob.append(f"data {d} (antes do bolão)")
    return prob


def enviar_arquivo_dono(dados, mime, legenda):
    b64 = base64.b64encode(dados).decode()
    if mime.startswith("image/"):
        call("POST", "/api/sendImage", {"chatId": OWNER, "caption": legenda,
                                        "file": {"mimetype": mime, "filename": "comprovante.jpg", "data": b64}})
    else:
        call("POST", "/api/sendFile", {"chatId": OWNER, "caption": legenda,
                                       "file": {"mimetype": mime, "filename": "comprovante.pdf", "data": b64}})


def on_comprovante(lid, p, m, info, mime):
    nome = p["nome"]
    with lock:
        ja = load().get("pag", {}).get(lid, {}).get("status")
    if ja == "pago":
        enviar_texto(p["chat"], f"✅ {primeiro_nome(nome)}, seu pagamento já está confirmado! Boa sorte! 🍀")
        return
    try:
        dados = baixar_midia(m, info)
    except Exception:
        log.exception("baixar comprovante de %s", nome)
        enviar_texto(p["chat"], "😕 Não consegui abrir esse arquivo. Pode mandar de novo (foto ou PDF)?")
        return
    os.makedirs(COMPROV, exist_ok=True)
    ext = "pdf" if mime == "application/pdf" else "jpg"
    arq = os.path.join(COMPROV, f"{re.sub(r'[^A-Za-z0-9]+', '_', norm(nome))}-{datetime.now(TZ):%Y%m%d-%H%M%S}.{ext}")
    open(arq, "wb").write(dados)
    try:
        a = ler_comprovante(dados, mime)
        prob = conferir(a)
    except Exception:
        log.exception("ler comprovante de %s", nome)
        a, prob = {}, ["não consegui ler automaticamente"]
    with lock:
        st = load()
        reg = st.setdefault("pag", {}).setdefault(lid, {"status": "cobrado"})
        reg.update({"arquivo": os.path.basename(arq), "leitura": a, "problemas": prob,
                    "recebido_em": datetime.now(TZ).isoformat(timespec="minutes"), "chat": p["chat"]})
        reg["status"] = "pago" if not prob else "conferir"
        save(st)
        total = len(participantes(st))
        pagos_n = sum(1 for r in st["pag"].values() if r.get("status") == "pago")
    if not prob:
        enviar_texto(p["chat"], preencher(COB["texto_confirmado"], nome))
        enviar_texto(OWNER, f"✅ *{nome}* pagou {reais(COTA)} ({pagos_n}/{total}) — {a.get('pagador_nome') or '?'}, {a.get('data') or '?'}")
    else:
        enviar_texto(p["chat"], preencher(COB["texto_conferir"], nome))
        try:
            enviar_arquivo_dono(dados, mime, f"👀 *Conferir comprovante de {nome}*\n" + "\n".join(f"• {x}" for x in prob)
                                + f"\n\nSe estiver certo: */pago {primeiro_nome(nome)}*")
        except Exception:
            log.exception("encaminhar comprovante")
            enviar_texto(OWNER, f"👀 Conferir comprovante de {nome}: " + "; ".join(prob))


def marcar_pago(termo):
    with lock:
        st = load()
        alvo = participantes(st)
        t = norm(termo)
        achados = [lid for lid, p in alvo.items() if t and t in norm(p["nome"])]
        if len(achados) == 1:
            reg = st.setdefault("pag", {}).setdefault(achados[0], {})
            reg["status"] = "pago"
            reg["manual"] = datetime.now(TZ).isoformat(timespec="minutes")
            save(st)
    if len(achados) == 1:
        p = alvo[achados[0]]
        enviar_texto(OWNER, f"✅ {p['nome']} marcado como pago.")
        enviar_texto(p["chat"], preencher(COB["texto_confirmado"], p["nome"]))
    elif not achados:
        enviar_texto(OWNER, f"Não achei ninguém com \"{termo}\" no bolão.")
    else:
        enviar_texto(OWNER, "Achei mais de um: " + ", ".join(alvo[x]["nome"] for x in achados) + ". Seja mais específico.")


def on_message(payload):
    data = payload.get("_data") or {}
    info = data.get("Info") or {}
    msg = data.get("Message") or {}
    if payload.get("fromMe") or info.get("IsFromMe") or info.get("IsGroup") or str(payload.get("from", "")).endswith("@g.us"):
        return
    nums = {digits(i) for i in (payload.get("from"), info.get("Chat"), info.get("Sender"), info.get("SenderAlt")) if i}
    texto = (payload.get("body") or msg.get("conversation") or (msg.get("extendedTextMessage") or {}).get("text") or "").strip()
    if OWNER_NUM in nums:  # comandos do dono, no privado do bot
        t = norm(texto)
        if t.startswith("/cobrar"):
            threading.Thread(target=cobrar, args=("manual",), daemon=True).start()
        elif t.startswith("/bolao"):
            enviar_texto(OWNER, resumo())
        elif t.startswith("/pago"):
            partes = texto.split(None, 1)
            marcar_pago(partes[1] if len(partes) > 1 else "")
        return
    with lock:
        st = load()
        lid = next((l for l in st["votes"] if digits(l) in nums), None) \
            or next((l for l, ph in st.get("phones", {}).items() if digits(ph) in nums), None)
        reg = (st.get("pag") or {}).get(lid) if lid else None
    if not lid or SIM not in st["votes"].get(lid, []) or not reg:
        return  # só responde quem está no bolão e já foi cobrado
    p = {"nome": st["names"].get(lid, "…"), "chat": reg.get("chat") or payload.get("from")}
    md = midia_da_msg(msg)
    if md:
        on_comprovante(lid, p, *md)
    elif texto and reg.get("status") != "pago":
        enviar_texto(OWNER, f"💬 *{p['nome']}* (bolão) escreveu:\n{texto}")


def cobranca_loop():
    """Primeira cobrança automática em `primeira_cobranca`, se dados/cobranca_aprovada existir. Depois, só /cobrar."""
    while PRIMEIRA:
        try:
            if "cobranca-1" not in load()["done"] and datetime.now(TZ) >= PRIMEIRA:
                with lock:
                    st = load()
                    st["done"].append("cobranca-1")
                    save(st)
                if os.path.exists(APROVADO) and datetime.now(TZ) <= PRIMEIRA + timedelta(hours=3):
                    cobrar("primeira")
                else:
                    enviar_texto(OWNER, "⏸️ Não mandei a primeira cobrança: faltou o arquivo dados/cobranca_aprovada "
                                        "(ou passou do horário). Quando quiser, mande */cobrar*.")
        except Exception:
            log.exception("cobrança loop")
        time.sleep(30)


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
            elif ev.get("event") == "message" and COB:
                threading.Thread(target=on_message, args=(ev.get("payload") or {},), daemon=True).start()
        except Exception:
            log.exception("webhook")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    log.info("bolão no ar; %d horários", len(AGENDA))
    threading.Thread(target=agenda_loop, daemon=True).start()
    if COB:
        threading.Thread(target=cobranca_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
