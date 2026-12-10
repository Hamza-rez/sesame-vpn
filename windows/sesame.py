# -*- coding: utf-8 -*-
"""Sésame VPN — version Windows.
Interface : ui/index.html (pywebview / WebView2)
Moteur    : OpenVPN officiel (installé automatiquement au premier lancement)
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import webview

APP = "Sésame VPN"
DATA = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SesameVPN")
os.makedirs(DATA, exist_ok=True)
SETTINGS = os.path.join(DATA, "settings.json")
NO_WIN = 0x08000000  # CREATE_NO_WINDOW

LIST_URLS = [  # source directe, puis copies sur GitHub (si l'opérateur bloque vpngate.net)
    "http://www.vpngate.net/api/iphone/",
    "https://raw.githubusercontent.com/Hamza-rez/sesame-vpn/liste/servers.csv",
    "https://www.vpngate.net/api/iphone/",
    "https://cdn.jsdelivr.net/gh/Hamza-rez/sesame-vpn@liste/servers.csv",
]
IP_URLS = ["https://ipwho.is/", "http://ip-api.com/json/?fields=query,countryCode,country"]


def res(path):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, path)


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SesameVPN"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def find_openvpn():
    cands = []
    for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        v = os.environ.get(env)
        if v:
            cands.append(os.path.join(v, "OpenVPN", "bin", "openvpn.exe"))
    try:  # chemin déclaré dans le registre
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\OpenVPN") as k:
            d = winreg.QueryValueEx(k, "exe_path")[0]
            cands.insert(0, d)
    except Exception:
        pass
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


class Engine:
    def __init__(self):
        self.proc = None
        self.mgmt_port = None
        self.state = "DISCONNECTED"
        self.label = ""
        self.cc = ""
        self.window = None
        self.lock = threading.Lock()
        self.user_stop = False
        self.msock = None

    # ---------- évènements vers l'interface ----------
    def emit(self, typ, **kw):
        if not self.window:
            return
        kw["type"] = typ
        try:
            self.window.evaluate_js("window.onNative(%s)" % json.dumps(json.dumps(kw)))
        except Exception:
            pass

    def set_state(self, st, msg=None):
        self.state = st
        self.emit("state", state=st, msg=msg)

    # ---------- connexion ----------
    def connect(self, config, user, pw, label, cc):
        self.disconnect(wait=True)
        exe = find_openvpn()
        if not exe:
            raise RuntimeError("Moteur OpenVPN absent : installe-le d'abord.")
        lines = config.replace("\r", "").split("\n")
        auth_needed = any(l.strip().startswith("auth-user-pass") for l in lines)
        out = []
        for l in lines:
            s = l.strip()
            if s.startswith(("auth-user-pass", "management", "log ", "log-append", "daemon", "up ", "down ", "script-security")):
                continue
            out.append(l)
        if auth_needed:
            cred = os.path.join(DATA, "cred.txt")
            with open(cred, "w", encoding="utf-8") as f:
                f.write((user or "vpn") + "\n" + (pw or "vpn") + "\n")
            out.append('auth-user-pass "%s"' % cred.replace("\\", "\\\\"))
            out.append("auth-nocache")
        cfg_path = os.path.join(DATA, "current.ovpn")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")

        self.mgmt_port = self._free_port()
        args = [exe, "--config", cfg_path, "--management", "127.0.0.1", str(self.mgmt_port),
                "--verb", "3", "--connect-timeout", "20"]
        self.label, self.cc, self.user_stop = label, cc, False
        self.set_state("CONNECTING", "Connexion à %s…" % label)
        self.proc = subprocess.Popen(args, cwd=os.path.dirname(exe), stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, creationflags=NO_WIN,
                                     text=True, encoding="utf-8", errors="replace")
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._watchdog, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._stats, args=(self.proc, self.mgmt_port), daemon=True).start()

    def _stats(self, proc, port):
        # Compteur de trafic : OpenVPN envoie >BYTECOUNT:reçus,envoyés toutes les 2 s
        sock = None
        for _ in range(40):
            if proc.poll() is not None:
                return
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except Exception:
                time.sleep(0.5)
        if not sock:
            return
        self.msock = sock  # OpenVPN n'accepte qu'un client de gestion : on partage ce socket
        try:
            sock.settimeout(5)
            sock.sendall(b"bytecount 2\n")
            buf = b""
            while proc.poll() is None:
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.decode("utf-8", "replace").strip()
                    if line.startswith(">BYTECOUNT:"):
                        try:
                            rx, tx = line.split(":", 1)[1].split(",")
                            self.emit("bytes", rx=int(rx), tx=int(tx))
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            if self.msock is sock:
                self.msock = None
            try:
                sock.close()
            except Exception:
                pass

    def _free_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p

    def _reader(self, proc):
        failed = None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            self.emit("log", msg=line[-300:])
            low = line.lower()
            if "initialization sequence completed" in low:
                if "with errors" in low:
                    self.emit("log", msg="Avertissement : connexion établie avec des erreurs mineures.")
                self.set_state("CONNECTED")
            elif "auth_failed" in low:
                failed = "Identifiant ou mot de passe refusé par le serveur."
            elif "tls handshake failed" in low or "tls error" in low:
                failed = "Le serveur ne répond pas correctement. Essaie un autre serveur."
            elif "connection timed out" in low or "connection refused" in low or "server poll timeout" in low:
                failed = "Serveur injoignable. Essaie un autre serveur du même pays."
            elif "all tap-windows adapters" in low or "no tap" in low or "there are no tap" in low:
                failed = "Carte réseau VPN introuvable. Réinstalle le moteur OpenVPN."
            elif "exiting due to fatal error" in low and not failed:
                failed = "Erreur du moteur VPN (voir le Journal)."
            if failed and self.state == "CONNECTING" and ("restart" in low or "exiting" in low or "sigterm" in low or "sigusr1" in low):
                self._kill_quiet()
        proc.wait()
        if proc is self.proc:
            self.proc = None
            if self.user_stop:
                self.set_state("DISCONNECTED")
            elif self.state == "CONNECTED":
                self.set_state("ERROR", "La connexion a été coupée.")
            else:
                self.set_state("ERROR", failed or "La connexion a échoué. Essaie un autre serveur.")

    def _watchdog(self, proc):
        # Abandon si pas connecté après 45 s
        t = time.time()
        while proc.poll() is None and time.time() - t < 45:
            if self.state == "CONNECTED":
                return
            time.sleep(0.5)
        if proc.poll() is None and self.state != "CONNECTED" and proc is self.proc:
            self.emit("log", msg="Délai dépassé (45 s).")
            self._stop(proc)

    def _mgmt(self, cmd):
        s = self.msock
        if s:
            try:
                s.sendall((cmd + "\n").encode())
                return True
            except Exception:
                pass
        try:
            with socket.create_connection(("127.0.0.1", self.mgmt_port), timeout=3) as s:
                s.recv(1024)
                s.sendall((cmd + "\n").encode())
                time.sleep(0.3)
            return True
        except Exception:
            return False

    def _stop(self, proc):
        # Arrêt propre : OpenVPN retire ses routes et son DNS
        if proc.poll() is None:
            self._mgmt("signal SIGTERM")
            for _ in range(60):
                if proc.poll() is not None:
                    return
                time.sleep(0.1)
            try:
                proc.terminate()
                proc.wait(5)
            except Exception:
                pass

    def _kill_quiet(self):
        p = self.proc
        if p:
            threading.Thread(target=self._stop, args=(p,), daemon=True).start()

    def disconnect(self, wait=False):
        p = self.proc
        self.user_stop = True
        if p:
            if wait:
                self._stop(p)
            else:
                threading.Thread(target=self._stop, args=(p,), daemon=True).start()
        else:
            if self.state != "DISCONNECTED":
                self.set_state("DISCONNECTED")


class Api:
    def __init__(self, engine):
        self._e = engine

    def call(self, method, args):
        try:
            fn = getattr(self, "m_" + method, None)
            if not fn:
                return {"error": "Fonction inconnue : " + method}
            return fn(args or {}) or {}
        except Exception as ex:
            return {"error": str(ex)}

    def m_servers(self, a):
        # source directe (fraîche) + copie GitHub cumulée sur 12 h (plus de pays) ; secours jsDelivr
        parts = []
        for u in (LIST_URLS[0], LIST_URLS[1]):
            try:
                txt = http_get(u, 15)
                if "#HostName" in txt:
                    parts.append(txt)
            except Exception:
                pass
        if not parts:
            for u in LIST_URLS[2:]:
                try:
                    txt = http_get(u, 20)
                    if "#HostName" in txt:
                        parts.append(txt)
                        break
                except Exception:
                    pass
        if not parts:
            raise RuntimeError("aucune source de serveurs ne répond. Vérifie ta connexion internet.")
        return {"csv": "\n".join(parts)}

    def m_myip(self, a):
        for u in IP_URLS:
            try:
                j = json.loads(http_get(u, 10))
                if "query" in j:
                    j = {"ip": j.get("query"), "country_code": j.get("countryCode"), "country": j.get("country")}
                return {"json": json.dumps(j)}
            except Exception:
                continue
        return {"json": "{}"}

    def m_engine(self, a):
        return {"ok": bool(find_openvpn()), "platform": "windows"}

    def m_installEngine(self, a):
        msi = res(os.path.join("engine", "openvpn.msi"))
        if not os.path.isfile(msi):
            os.startfile("https://openvpn.net/community-downloads/")
            raise RuntimeError("Installeur intégré absent : télécharge OpenVPN depuis la page qui vient de s'ouvrir.")
        tmp = os.path.join(tempfile.gettempdir(), "sesame-openvpn.msi")
        with open(msi, "rb") as s, open(tmp, "wb") as d:
            d.write(s.read())
        r = subprocess.run(["msiexec", "/i", tmp, "/passive", "/norestart"], creationflags=NO_WIN)
        if not find_openvpn():
            raise RuntimeError("Installation interrompue (code %s)." % r.returncode)
        return {"ok": True}

    def m_connect(self, a):
        self._e.connect(a.get("config", ""), a.get("user", ""), a.get("pass", ""), a.get("label", ""), a.get("cc", ""))
        return {}

    def m_disconnect(self, a):
        self._e.disconnect()
        return {}

    def m_status(self, a):
        return {"state": self._e.state, "label": self._e.label, "cc": self._e.cc}

    def m_load(self, a):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                return {"value": f.read()}
        except Exception:
            return {"value": ""}

    def m_save(self, a):
        tmp = SETTINGS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(a.get("value", ""))
        os.replace(tmp, SETTINGS)
        return {}

    def m_pickFile(self, a):
        w = webview.windows[0]
        try:
            kind = webview.FileDialog.OPEN
        except AttributeError:
            kind = webview.OPEN_DIALOG
        r = w.create_file_dialog(kind, allow_multiple=True,
                                 file_types=("Configuration OpenVPN (*.ovpn;*.conf)", "Tous les fichiers (*.*)"))
        if not r:
            return {}
        paths = list(r) if isinstance(r, (list, tuple)) else [r]
        files = []
        for p in paths:
            with open(p, encoding="utf-8", errors="replace") as f:
                files.append({"text": f.read(), "name": os.path.basename(p)})
        return {"files": files}

    def m_openUrl(self, a):
        os.startfile(a.get("url", ""))
        return {}


def main():
    engine = Engine()
    api = Api(engine)
    win = webview.create_window(APP, res(os.path.join("ui", "index.html")), js_api=api,
                                width=1180, height=760, min_size=(900, 620), background_color="#0A1630")
    engine.window = win

    def on_closing():
        engine.disconnect(wait=True)

    win.events.closing += on_closing
    webview.start(private_mode=False, storage_path=os.path.join(DATA, "web"))
    engine.disconnect(wait=True)


if __name__ == "__main__":
    main()
