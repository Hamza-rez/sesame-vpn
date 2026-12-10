package com.hamza.sesame;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.IBinder;
import android.os.RemoteException;
import android.provider.OpenableColumns;
import android.util.Log;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.webkit.WebViewAssetLoader;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

import de.blinkt.openvpn.api.IOpenVPNAPIService;
import de.blinkt.openvpn.api.IOpenVPNStatusCallback;

public class MainActivity extends Activity {
    private static final String ENGINE = "de.blinkt.openvpn";
    private static final int REQ_API = 11, REQ_VPN = 12, REQ_FILE = 13;

    private WebView web;
    private final ExecutorService pool = Executors.newCachedThreadPool();
    private IOpenVPNAPIService svc;
    private boolean binding = false;
    private final List<Runnable> afterBind = new ArrayList<>();
    private String pendingConfig;
    private int pendingFileId = -1;
    private String state = "DISCONNECTED", label = "", cc = "";
    private boolean userStop = false;
    private volatile long startedAt = 0;
    private volatile boolean tunnelStarted = false; // vrai seulement après startVPN

    // ------------------------------------------------------------ cycle de vie
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        System.setProperty("http.keepAlive", "false"); // après un changement de pays, ne jamais réutiliser une ancienne connexion
        getWindow().setStatusBarColor(Color.parseColor("#0A1630"));
        getWindow().setNavigationBarColor(Color.parseColor("#120C30"));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#0A1630"));
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        final WebViewAssetLoader loader = new WebViewAssetLoader.Builder()
                .addPathHandler("/assets/", new WebViewAssetLoader.AssetsPathHandler(this)).build();
        web.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                return loader.shouldInterceptRequest(r.getUrl());
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage m) {
                Log.i("SesameJS", m.message() + " (" + m.lineNumber() + ")");
                return true;
            }
        });
        web.addJavascriptInterface(new Bridge(), "AndroidBridge");
        web.loadUrl("https://appassets.androidplatform.net/assets/index.html");
        if (engineInstalled()) bindEngine(null);
        handleTestIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        handleTestIntent(i);
    }

    // Test automatique uniquement (version de test) : adb shell am start ... --es cc JP | --es action stop
    private void handleTestIntent(Intent i) {
        if (i == null || (getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) == 0) return;
        final String cc = i.getStringExtra("cc"), act = i.getStringExtra("action");
        if (cc != null && cc.matches("[A-Z]{2}"))
            web.postDelayed(() -> web.evaluateJavascript("window.testConnect&&testConnect('" + cc + "')", null), 1500);
        if ("stop".equals(act))
            web.post(() -> web.evaluateJavascript("bridge('disconnect',{});userStopped=true;setState('DISCONNECTED')", null));
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.evaluateJavascript("window.checkEngine&&checkEngine(true)", null);
        if (svc == null && engineInstalled()) bindEngine(null);
    }

    @Override
    protected void onDestroy() {
        try {
            if (svc != null) svc.unregisterStatusCallback(callback);
        } catch (Exception ignored) {}
        if (svc != null || binding) try { unbindService(conn); } catch (Exception ignored) {}
        pool.shutdownNow();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() { moveTaskToBack(true); }

    // ------------------------------------------------------------ pont JS
    private class Bridge {
        @JavascriptInterface
        public void request(final int id, final String method, final String argsJson) {
            pool.execute(() -> {
                try {
                    JSONObject a = new JSONObject(argsJson == null || argsJson.isEmpty() ? "{}" : argsJson);
                    handle(id, method, a);
                } catch (Exception e) {
                    reply(id, err(e.getMessage()));
                }
            });
        }
    }

    private void handle(int id, String m, JSONObject a) throws Exception {
        JSONObject r = new JSONObject();
        switch (m) {
            case "servers": {
                // source directe (fraîche) + copie GitHub cumulée sur 12 h (plus de pays) ; secours jsDelivr
                StringBuilder all = new StringBuilder();
                for (String u : new String[]{"http://www.vpngate.net/api/iphone/",
                        "https://raw.githubusercontent.com/Hamza-rez/sesame-vpn/liste/servers.csv"}) {
                    try { String t = get(u, 15000); if (t.contains("#HostName")) { all.append(t).append('\n'); Log.i("Sesame", "LISTE depuis " + u); } }
                    catch (Exception e) { Log.i("Sesame", "LISTE échec " + u + " : " + e.getMessage()); }
                }
                if (all.length() == 0) {
                    try { String t = get("https://cdn.jsdelivr.net/gh/Hamza-rez/sesame-vpn@liste/servers.csv", 20000); if (t.contains("#HostName")) all.append(t); }
                    catch (Exception ignored) {}
                }
                if (all.length() == 0) throw new Exception("aucune source de serveurs ne répond. Vérifie que tu as internet, puis réessaie.");
                r.put("csv", all.toString());
                break;
            }
            case "myip": {
                String j = "{}";
                try { j = get("https://ipwho.is/", 10000); }
                catch (Exception e) {
                    try {
                        JSONObject o = new JSONObject(get("http://ip-api.com/json/?fields=query,countryCode,country", 10000));
                        JSONObject n = new JSONObject();
                        n.put("ip", o.optString("query")); n.put("country_code", o.optString("countryCode")); n.put("country", o.optString("country"));
                        j = n.toString();
                    } catch (Exception ignored) {}
                }
                r.put("json", j);
                break;
            }
            case "engine":
                r.put("ok", engineInstalled());
                r.put("platform", "android");
                break;
            case "installEngine":
                runOnUiThread(() -> {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=" + ENGINE))); }
                    catch (ActivityNotFoundException e) { openUrl("https://play.google.com/store/apps/details?id=" + ENGINE); }
                });
                break;
            case "openUrl":
                final String url = a.optString("url");
                runOnUiThread(() -> openUrl(url));
                break;
            case "connect": {
                if (!engineInstalled()) throw new Exception("Installe d'abord OpenVPN for Android.");
                label = a.optString("label"); cc = a.optString("cc");
                final String cfg = buildConfig(a.optString("config"), a.optString("user"), a.optString("pass"));
                userStop = false;
                tunnelStarted = false;
                setState("CONNECTING", "Connexion à " + label + "…");
                bindEngine(() -> startFlow(cfg));
                break;
            }
            case "disconnect":
                userStop = true;
                if (svc != null) { try { svc.disconnect(); } catch (RemoteException ignored) {} }
                setState("DISCONNECTED", null);
                break;
            case "status":
                r.put("state", state); r.put("label", label); r.put("cc", cc);
                break;
            case "load":
                r.put("value", prefs().getString("settings", ""));
                break;
            case "save":
                prefs().edit().putString("settings", a.optString("value")).apply();
                break;
            case "pickFile": {
                pendingFileId = id;
                runOnUiThread(() -> {
                    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT);
                    i.addCategory(Intent.CATEGORY_OPENABLE);
                    i.setType("*/*");
                    i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                    startActivityForResult(i, REQ_FILE);
                });
                return; // réponse envoyée plus tard
            }
            default:
                throw new Exception("Fonction inconnue : " + m);
        }
        reply(id, r.toString());
    }

    // ------------------------------------------------------------ moteur OpenVPN for Android
    private boolean engineInstalled() {
        try { getPackageManager().getPackageInfo(ENGINE, 0); return true; }
        catch (Exception e) { return false; }
    }

    private final ServiceConnection conn = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName n, IBinder b) {
            svc = IOpenVPNAPIService.Stub.asInterface(b);
            binding = false;
            try {
                if (svc.prepare(getPackageName()) == null) svc.registerStatusCallback(callback);
            } catch (Exception ignored) {}
            List<Runnable> todo;
            synchronized (afterBind) { todo = new ArrayList<>(afterBind); afterBind.clear(); }
            for (Runnable r : todo) runOnUiThread(r);
        }
        @Override
        public void onServiceDisconnected(ComponentName n) { svc = null; binding = false; }
    };

    private void bindEngine(Runnable then) {
        if (svc != null) { if (then != null) runOnUiThread(then); return; }
        if (then != null) synchronized (afterBind) { afterBind.add(then); }
        if (binding) return;
        binding = true;
        runOnUiThread(() -> {
            Intent i = new Intent(IOpenVPNAPIService.class.getName());
            i.setPackage(ENGINE);
            boolean ok = false;
            try { ok = bindService(i, conn, Context.BIND_AUTO_CREATE); } catch (Exception ignored) {}
            if (!ok) { binding = false; setState("ERROR", "Impossible de joindre OpenVPN for Android. Ouvre-le une fois puis réessaie."); }
        });
    }

    private void startFlow(String cfg) {
        pendingConfig = cfg;
        try {
            Intent i = svc.prepare(getPackageName());
            if (i != null) { waiting("Coche « Je fais confiance à cette application » puis OK"); startActivityForResult(i, REQ_API); return; }
            stepVpnPermission();
        } catch (Exception e) {
            setState("ERROR", "Moteur VPN : " + e.getMessage());
        }
    }

    private void stepVpnPermission() throws RemoteException {
        try { svc.registerStatusCallback(callback); } catch (Exception ignored) {}
        Intent v = svc.prepareVPNService();
        if (v != null) { waiting("Accepte la demande de connexion VPN"); startActivityForResult(v, REQ_VPN); return; }
        stepStart();
    }

    private void stepStart() {
        final String cfg = pendingConfig;
        pendingConfig = null;
        if (cfg == null) return;
        pool.execute(() -> {
            startedAt = System.currentTimeMillis();
            tunnelStarted = true;
            try { svc.startVPN(cfg); }
            catch (Exception e) { setState("ERROR", "Démarrage impossible : " + e.getMessage()); }
        });
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        super.onActivityResult(req, res, data);
        if (req == REQ_FILE) {
            final int id = pendingFileId; pendingFileId = -1;
            if (res != RESULT_OK || data == null) { reply(id, "{}"); return; }
            final List<Uri> uris = new ArrayList<>();
            if (data.getClipData() != null)
                for (int k = 0; k < data.getClipData().getItemCount(); k++) uris.add(data.getClipData().getItemAt(k).getUri());
            else if (data.getData() != null) uris.add(data.getData());
            if (uris.isEmpty()) { reply(id, "{}"); return; }
            pool.execute(() -> {
                try {
                    org.json.JSONArray arr = new org.json.JSONArray();
                    for (Uri u : uris) {
                        JSONObject f = new JSONObject();
                        f.put("text", readUri(u)); f.put("name", fileName(u));
                        arr.put(f);
                    }
                    JSONObject r = new JSONObject();
                    r.put("files", arr);
                    reply(id, r.toString());
                } catch (Exception e) { reply(id, err("Lecture du fichier impossible")); }
            });
            return;
        }
        if (res != RESULT_OK) {
            pendingConfig = null;
            setState("DISCONNECTED", "Autorisation refusée.");
            return;
        }
        setState("CONNECTING", "Connexion à " + label + "…"); // relance le délai côté interface
        try {
            if (req == REQ_API) stepVpnPermission();
            else if (req == REQ_VPN) stepStart();
        } catch (Exception e) { setState("ERROR", e.getMessage()); }
    }

    private final IOpenVPNStatusCallback.Stub callback = new IOpenVPNStatusCallback.Stub() {
        @Override
        public void newStatus(String uuid, String st, String message, String level) {
            log(st + (message != null && !message.isEmpty() ? " · " + message : ""));
            if (st == null) return;
            switch (st) {
                case "CONNECTED":
                    if (tunnelStarted || state.equals("CONNECTED")) setState("CONNECTED", null);
                    else if (state.equals("DISCONNECTED")) setState("CONNECTED", null); // VPN déjà actif au lancement
                    break;
                case "NOPROCESS": case "EXITING":
                    // l'ancien tunnel s'arrête juste après un changement de serveur : on l'ignore
                    // état initial envoyé à l'abonnement, ou fin de l'ancien tunnel : ce n'est pas un échec
                    if (state.equals("CONNECTING") && (!tunnelStarted || System.currentTimeMillis() - startedAt < 4000)) break;
                    if (userStop || state.equals("DISCONNECTED")) setState("DISCONNECTED", null);
                    else if (state.equals("CONNECTED")) setState("ERROR", "La connexion a été coupée.");
                    else if (state.equals("CONNECTING")) setState("ERROR", "La connexion a échoué. Essaie un autre serveur.");
                    break;
                case "AUTH_FAILED":
                    setState("ERROR", "Identifiant ou mot de passe refusé."); break;
                case "USER_VPN_PERMISSION_CANCELLED": case "USER_VPN_PASSWORD_CANCELLED":
                    setState("DISCONNECTED", "Annulé."); break;
                default:
                    if (tunnelStarted && !state.equals("CONNECTED") && !userStop) setState("CONNECTING", null);
            }
        }
    };

    // ------------------------------------------------------------ outils
    private String buildConfig(String cfg, String user, String pass) {
        StringBuilder out = new StringBuilder();
        boolean auth = false;
        for (String l : cfg.replace("\r", "").split("\n")) {
            String t = l.trim();
            if (t.startsWith("auth-user-pass")) { auth = true; continue; }
            if (t.startsWith("management") || t.startsWith("script-security") || t.startsWith("up ") || t.startsWith("down ")) continue;
            out.append(l).append('\n');
        }
        if (auth) {
            out.append("<auth-user-pass>\n").append(user.isEmpty() ? "vpn" : user).append('\n')
               .append(pass.isEmpty() ? "vpn" : pass).append("\n</auth-user-pass>\n");
        }
        return out.toString();
    }

    private void setState(String st, String msg) {
        state = st;
        Log.i("Sesame", "ETAT " + st + (msg != null ? " : " + msg : ""));
        try {
            JSONObject o = new JSONObject();
            o.put("type", "state"); o.put("state", st);
            if (msg != null) o.put("msg", msg);
            emit(o);
        } catch (Exception ignored) {}
    }

    private void waiting(String msg) {
        Log.i("Sesame", "ATTENTE " + msg);
        try { JSONObject o = new JSONObject(); o.put("type", "waiting"); o.put("msg", msg); emit(o); } catch (Exception ignored) {}
    }

    private void log(String msg) {
        Log.i("Sesame", "OPENVPN " + msg);
        try { JSONObject o = new JSONObject(); o.put("type", "log"); o.put("msg", msg); emit(o); } catch (Exception ignored) {}
    }

    private void emit(JSONObject o) {
        final String js = "window.onNative(" + JSONObject.quote(o.toString()) + ")";
        runOnUiThread(() -> web.evaluateJavascript(js, null));
    }

    private void reply(int id, String json) {
        final String js = "window.__resolve(" + id + "," + JSONObject.quote(json) + ")";
        runOnUiThread(() -> web.evaluateJavascript(js, null));
    }

    private static String err(String m) {
        try { JSONObject o = new JSONObject(); o.put("error", m == null ? "Erreur" : m); return o.toString(); }
        catch (Exception e) { return "{\"error\":\"Erreur\"}"; }
    }

    private SharedPreferences prefs() { return getSharedPreferences("sesame", MODE_PRIVATE); }

    private void openUrl(String u) {
        try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(u))); } catch (Exception ignored) {}
    }

    private static String get(String u, int timeout) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(u).openConnection();
        c.setConnectTimeout(timeout); c.setReadTimeout(timeout);
        c.setUseCaches(false);
        c.setRequestProperty("Connection", "close");
        c.setRequestProperty("User-Agent", "Mozilla/5.0 SesameVPN");
        try (InputStream in = c.getInputStream()) { return readAll(in); }
        finally { c.disconnect(); }
    }

    private String readUri(Uri u) throws Exception {
        try (InputStream in = getContentResolver().openInputStream(u)) { return readAll(in); }
    }

    private static String readAll(InputStream in) throws Exception {
        BufferedReader br = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
        StringBuilder sb = new StringBuilder(); char[] buf = new char[8192]; int n;
        while ((n = br.read(buf)) > 0) sb.append(buf, 0, n);
        return sb.toString();
    }

    private String fileName(Uri u) {
        try (Cursor c = getContentResolver().query(u, null, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int i = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (i >= 0) return c.getString(i);
            }
        } catch (Exception ignored) {}
        return "serveur.ovpn";
    }
}
