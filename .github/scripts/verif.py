"""Construit la liste publiée par Sésame :
- relevés VPN Gate (plusieurs appels, cumulés 6 h)
- serveurs VPNBook (Europe / Amérique du Nord, identifiants publics)
- CHAQUE serveur est testé par une vraie connexion OpenVPN ; seuls ceux qui marchent sont publiés."""
import base64, concurrent.futures as cf, io, json, os, re, subprocess, sys, tempfile, time, urllib.request, zipfile

NOW = int(time.time())
GARDE = 6 * 3600
HEADER = "#HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36"}

def get(url, t=40, binary=False):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=t) as r:
        d = r.read()
    return d if binary else d.decode("utf-8", "replace")

seen = {}
if os.path.exists("seen.json"):
    try: seen = json.load(open("seen.json"))
    except Exception: seen = {}

# ---------- 1. VPN Gate
for f in sys.argv[1:]:
    try: txt = open(f, encoding="utf-8", errors="replace").read()
    except Exception: continue
    for ln in txt.replace("\r", "").split("\n"):
        if not ln or ln[0] in "*#": continue
        c = ln.split(",")
        if len(c) < 15 or not c[-1]: continue
        old = seen.get(c[1], {})
        seen[c[1]] = {"l": ln, "t": NOW, "ok": old.get("ok", 0)}

# ---------- 2. VPNBook (best effort : le site change parfois)
def vpnbook():
    rows = []
    try:
        page = get("https://www.vpnbook.com/freevpn")
    except Exception as e:
        print("VPNBook : page injoignable", e); return rows
    m = re.search(r"Password:\s*(?:<[^>]*>\s*)*([A-Za-z0-9]{4,24})\s*<", page)
    if not m:
        print("VPNBook : mot de passe introuvable en texte"); return rows
    pw = m.group(1); print("VPNBook : mot de passe trouvé")
    links = sorted(set(re.findall(r'href="([^"]+\.zip)"', page)))
    print("VPNBook : archives", links)
    for href in links:
        url = href if href.startswith("http") else "https://www.vpnbook.com" + ("" if href.startswith("/") else "/") + href
        try: z = zipfile.ZipFile(io.BytesIO(get(url, 60, True)))
        except Exception as e: print("  échec", url, e); continue
        for n in z.namelist():
            if not n.endswith(".ovpn"): continue
            low = n.lower()
            if "tcp443" not in low and "tcp80" not in low and len([x for x in z.namelist() if x.endswith(".ovpn")]) > 1 and "udp" in low:
                continue
            cfg = z.read(n).decode("utf-8", "replace")
            rm = re.search(r"^\s*remote\s+(\S+)\s+(\d+)", cfg, re.M)
            if not rm: continue
            host = rm.group(1)
            cc = re.match(r"([a-z]{2})\d", host.split(".")[0])
            cc = (cc.group(1) if cc else "").upper().replace("UK", "GB")
            if len(cc) != 2: continue
            auth = base64.b64encode(("vpnbook:" + pw).encode()).decode()
            b64 = base64.b64encode(cfg.encode()).decode()
            key = host + ":" + rm.group(2)
            rows.append((key, ",".join([host.split(".")[0], host, "500000", "60", "50000000", cc, cc, "0", "0", "0", "0", "-", "VPNBook", "SESAME_AUTH=" + auth, b64])))
    print("VPNBook :", len(rows), "configurations")
    return rows

for key, ln in vpnbook():
    old = seen.get(key, {})
    seen[key] = {"l": ln, "t": NOW, "ok": old.get("ok", 0)}

seen = {k: v for k, v in seen.items() if NOW - v["t"] < GARDE}

# ---------- 3. Vérification réelle de chaque serveur
PATCH = ["data-ciphers AES-256-GCM:AES-128-GCM:CHACHA20-POLY1305:AES-128-CBC", "data-ciphers-fallback AES-128-CBC",
         "route-nopull", "pull-filter ignore redirect-gateway", "pull-filter ignore dhcp-option", "connect-retry-max 1", "verb 3"]

def test(key):
    ln = seen[key]["l"]; c = ln.split(",")
    try: cfg = base64.b64decode(c[-1]).decode("utf-8", "replace")
    except Exception: return key, False, "config illisible"
    user, pw = "vpn", "vpn"
    if c[13].startswith("SESAME_AUTH="):
        user, pw = base64.b64decode(c[13][12:]).decode().split(":", 1)
    lines = [l for l in cfg.replace("\r", "").split("\n") if not re.match(r"\s*(auth-user-pass|data-ciphers|route-nopull|connect-retry|verb)\b", l)]
    i = next((k for k, l in enumerate(lines) if re.match(r"\s*<(ca|cert|key|tls-auth|tls-crypt)>", l)), len(lines))
    d = tempfile.mkdtemp()
    open(d + "/a", "w").write(user + "\n" + pw + "\n")
    lines[i:i] = PATCH + ["auth-user-pass " + d + "/a"]
    open(d + "/c.ovpn", "w").write("\n".join(lines))
    try:
        p = subprocess.run(["sudo", "timeout", "25", "openvpn", "--config", d + "/c.ovpn"], capture_output=True, text=True, errors="replace")
        out = p.stdout + p.stderr
    except Exception as e:
        return key, False, str(e)
    if "Initialization Sequence Completed" in out: return key, True, "ok"
    why = "AUTH_FAILED" if "AUTH_FAILED" in out else "TLS" if "TLS Error" in out else "délai"
    return key, False, why

keys = list(seen)
print("Test de", len(keys), "serveurs…")
stats = {}
with cf.ThreadPoolExecutor(24) as ex:
    for key, ok, why in ex.map(test, keys):
        stats[why] = stats.get(why, 0) + 1
        if ok: seen[key]["ok"] = NOW
print("Résultats :", stats)

# publiés : vérifiés OK il y a moins de 3 h
pub = [v for v in seen.values() if NOW - v.get("ok", 0) < 3 * 3600]
pub.sort(key=lambda v: -v["ok"])
open("servers.csv", "w").write("*vpn_servers\n" + HEADER + "\n" + "\n".join(v["l"] for v in pub) + "\n*\n")
json.dump(seen, open("seen.json", "w"))
pays = {}
for v in pub:
    cc = v["l"].split(",")[6]; pays[cc] = pays.get(cc, 0) + 1
print("PUBLIÉ :", len(pub), "serveurs vérifiés,", len(pays), "pays :", " ".join(f"{k}:{n}" for k, n in sorted(pays.items())))
if not pub: sys.exit("aucun serveur vérifié, on garde l'ancienne liste")
