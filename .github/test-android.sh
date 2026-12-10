#!/bin/bash
# Test de bout en bout de Sésame VPN sur l'émulateur
set -u
mkdir -p res
shot(){ adb exec-out screencap -p > "res/$1.png"; echo "capture $1"; }
# Toucher le bouton dont le texte correspond (fenêtres système Android)
tap_text(){
  adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1
  adb pull /sdcard/ui.xml res/ui.xml >/dev/null 2>&1
  B=$(python3 - "$1" <<'PY'
import re,sys
x=open('res/ui.xml',encoding='utf-8',errors='replace').read()
for m in re.finditer(r'<node [^>]*>',x):
    n=m.group(0);t=re.search(r' text="([^"]*)"',n).group(1)
    if re.fullmatch(sys.argv[1],t.strip(),re.I) and 'clickable="true"' in n:
        b=list(map(int,re.findall(r'\d+',re.search(r'bounds="([^"]*)"',n).group(1))))
        print((b[0]+b[2])//2,(b[1]+b[3])//2);break
PY
)
  if [ -n "$B" ]; then echo "tape '$1' en $B"; adb shell input tap $B; return 0; fi
  echo "bouton '$1' introuvable"; return 1
}

echo "== 1. Installation"
adb install -r Sesame-VPN.apk || exit 1
VC=$(curl -s https://f-droid.org/api/v1/packages/de.blinkt.openvpn | python3 -c "import sys,json;print(json.load(sys.stdin)['suggestedVersionCode'])" 2>/dev/null)
echo "OpenVPN for Android (F-Droid) version $VC"
ENGINE=0
if [ -n "$VC" ] && curl -sfL -o engine.apk "https://f-droid.org/repo/de.blinkt.openvpn_${VC}.apk" && adb install -r engine.apk; then ENGINE=1; fi
echo "moteur installé : $ENGINE"

echo "== 1b. Simulation d'un opérateur qui bloque vpngate.net"
adb root >/dev/null 2>&1; sleep 3
for ip in $(getent ahostsv4 www.vpngate.net | awk '{print $1}' | sort -u); do
  adb shell iptables -I OUTPUT -d "$ip" -j REJECT && echo "vpngate.net bloqué ($ip)"
done
echo "== 2. Lancement"
adb logcat -c
adb shell am start -n com.hamza.sesame/.MainActivity
sleep 35
shot 1-accueil
read W H < <(adb shell wm size | grep -o '[0-9]*x[0-9]*' | tail -1 | tr x ' ')
adb shell input swipe $((W/2)) $((H*3/4)) $((W/2)) $((H/6)) 400; sleep 2
shot 2-liste-pays
adb shell input swipe $((W/2)) $((H/5)) $((W/2)) $((H*4/5)) 300; adb shell input swipe $((W/2)) $((H/5)) $((W/2)) $((H*4/5)) 300; sleep 2

if [ "$ENGINE" = 1 ]; then
  echo "== 3. Connexion"
  adb shell input tap $((W/2)) $((H*28/100)); sleep 6
  shot 3-autorisation-1
  tap_text "(I trust this application\.?|Je fais confiance.*)" ; sleep 1
  tap_text "(OK|Allow|Autoriser)" ; sleep 4
  shot 4-autorisation-2
  tap_text "(OK|Allow|Autoriser)" ; sleep 3
  for i in $(seq 1 24); do
    if adb logcat -d -s Sesame | grep -q "ETAT CONNECTED"; then echo "VPN CONNECTÉ après $((i*5)) s"; break; fi
    sleep 5
  done
  sleep 8
  shot 5-connecte
  adb shell input swipe $((W/2)) $((H*3/4)) $((W/2)) $((H/3)) 300; sleep 1; shot 6-connecte-ip
  echo "== 4. Déconnexion"
  adb shell input swipe $((W/2)) $((H/5)) $((W/2)) $((H*4/5)) 300; sleep 1
  adb shell input tap $((W/2)) $((H*28/100)); sleep 8
  shot 7-deconnecte
fi

if [ "$ENGINE" = 1 ]; then
  echo "== 5. Test pays par pays (vraie connexion + IP vérifiée)"
  adb logcat -d -s SesameJS > res/tmp.txt
  PAYS=$(grep -o "pays : [A-Z,]*" res/tmp.txt | tail -1 | sed 's/pays : //' | tr ',' ' ')
  echo "Pays à tester : $PAYS"
  echo "PAYS | RÉSULTAT | IP VISIBLE | PAYS VISIBLE" > res/pays.txt
  n=0
  for cc in $PAYS; do
    n=$((n+1)); [ $n -gt 14 ] && break
    adb logcat -c
    adb shell am start -n com.hamza.sesame/.MainActivity --es cc $cc >/dev/null
    ok=0
    for i in $(seq 1 30); do
      L=$(adb logcat -d -s Sesame SesameJS)
      if echo "$L" | grep -q "IPTEST CONNECTED"; then ok=1; break; fi
      if echo "$L" | grep -q "IPTEST absent"; then break; fi
      sleep 3
    done
    L=$(adb logcat -d -s Sesame SesameJS)
    if [ $ok = 1 ]; then
      ip=$(echo "$L" | grep -o "IPTEST CONNECTED [^ ]* [^ ]*" | tail -1 | awk '{print $3" | "$4}')
      echo "$cc | CONNECTÉ | $ip" | tee -a res/pays.txt
      adb exec-out screencap -p > "res/pays-$cc.png"
    else
      why=$(echo "$L" | grep -o "ETAT ERROR[^(]*" | tail -1)
      echo "$cc | ÉCHEC | ${why:-délai} |" | tee -a res/pays.txt
    fi
    adb shell am start -n com.hamza.sesame/.MainActivity --es action stop >/dev/null; sleep 6
  done
  echo; cat res/pays.txt
fi

adb logcat -d > res/logcat.txt
adb logcat -d -s Sesame SesameJS > res/sesame.txt
echo "===== Journal Sésame ====="; cat res/sesame.txt | tail -60
if grep -q "FATAL EXCEPTION" res/logcat.txt; then echo "PLANTAGE"; grep -A 30 "FATAL EXCEPTION" res/logcat.txt; exit 1; fi
grep -q "LISTE " res/sesame.txt res/tmp.txt || { echo "La liste des serveurs ne s'est pas chargée"; exit 1; }
grep -h "LISTE depuis" res/sesame.txt res/tmp.txt 2>/dev/null | head -2
if [ "$ENGINE" = 1 ]; then grep -q "ETAT CONNECTED" res/sesame.txt && echo "RÉSULTAT : connexion VPN réussie" || echo "RÉSULTAT : pas de connexion VPN (voir captures)"; fi
exit 0
