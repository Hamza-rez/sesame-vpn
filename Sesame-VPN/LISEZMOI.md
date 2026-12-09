# Sésame VPN (Windows + Android)

## Obtenir les programmes
1. Sur GitHub, crée un dépôt vide nommé `sesame-vpn`.
2. « Add file » > « Upload files » : glisse TOUT le contenu de ce dossier (y compris le dossier `.github`), puis « Commit changes ».
3. Onglet « Actions » : attends les deux coches vertes (5 à 10 min).
4. Clique sur le build, en bas « Artifacts » :
   - `Sesame-VPN-Windows` → Sesame-VPN.exe
   - `Sesame-VPN-Android` → Sesame-VPN.apk

## Windows
Double-clic sur Sesame-VPN.exe, accepte la fenêtre administrateur (un VPN en a besoin).
Au premier lancement, clique « Installer le moteur » : le moteur OpenVPN officiel (inclus) s'installe en 30 secondes.

## Android
Installe Sesame-VPN.apk. Au premier lancement, installe « OpenVPN for Android » (gratuit) depuis le Play Store : c'est le moteur que Sésame pilote.
À la première connexion, accepte les deux autorisations (contrôle d'OpenVPN + VPN Android).
