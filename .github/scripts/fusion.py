"""Fusionne plusieurs relevés VPN Gate sur 12 h.
L'API ne renvoie qu'une partie des serveurs à chaque appel : en cumulant les relevés,
on attrape aussi les pays rares (Arabie saoudite, Émirats, Égypte…) quand ils apparaissent."""
import json, os, sys, time
GARDE = 12 * 3600
now = int(time.time())
seen = {}
if os.path.exists("seen.json"):
    try: seen = json.load(open("seen.json"))
    except Exception: seen = {}
header = "#HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64"
for f in sys.argv[1:]:
    try: txt = open(f, encoding="utf-8", errors="replace").read()
    except Exception: continue
    for ln in txt.replace("\r", "").split("\n"):
        if not ln or ln[0] in "*#": continue
        c = ln.split(",")
        if len(c) < 15 or not c[-1]: continue
        seen[c[1]] = {"l": ln, "t": now}
seen = {k: v for k, v in seen.items() if now - v["t"] < GARDE}
# les plus récents d'abord
lines = [v["l"] for v in sorted(seen.values(), key=lambda v: -v["t"])]
open("servers.csv", "w").write("*vpn_servers\n" + header + "\n" + "\n".join(lines) + "\n*\n")
json.dump(seen, open("seen.json", "w"))
pays = sorted({v["l"].split(",")[6] for v in seen.values()})
print(len(lines), "serveurs,", len(pays), "pays :", " ".join(pays))
