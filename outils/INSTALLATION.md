# Guide d'installation pas à pas

Ce guide part de zéro, sur un PC **Windows 10 ou 11**. Compte environ **20 minutes**, plus
10 minutes pour l'accès depuis une autre ville (étape 10, facultative).

| Étape | Quoi | Obligatoire ? |
|---|---|---|
| [1](#étape-1--installer-python) | Python | ✅ |
| [2](#étape-2--récupérer-le-logiciel) | Le logiciel | ✅ |
| [3](#étape-3--yt-dlp) | yt-dlp | ✅ |
| [4](#étape-4--ffmpeg-et-ffprobe) | ffmpeg et ffprobe | ✅ |
| [5](#étape-5--deno-pour-youtube) | Deno (pour YouTube) | ✅ |
| [6](#étape-6--les-petits-modules-python) | segno (QR code) et Pillow | conseillé |
| [7](#étape-7--la-clé-api-gemini-obligatoire-pour-lire-les-captures) | **Clé API Gemini** | ✅ **pour lire les captures d'écran** |
| [8](#étape-8--premier-lancement) | Premier lancement | ✅ |
| [9](#étape-9--connecter-un-téléphone-à-la-maison) | Téléphone à la maison | si tu veux le téléphone |
| [10](#étape-10--accès-depuis-une-autre-ville-tailscale) | Téléphone ailleurs (Tailscale) | si tu veux l'accès de loin |
| [11](#étape-11--raccourci-sur-le-bureau) | Raccourci Bureau | confort |

> **Ouvrir un terminal** (utile plusieurs fois) : touche **Windows**, tape `terminal` (ou `powershell`),
> Entrée. Pour coller une commande : clic droit, ou **Ctrl + V**.

---

## Étape 1 — Installer Python

1. Va sur [python.org/downloads](https://www.python.org/downloads/) et clique sur **Download Python 3.x**.
2. Lance l'installateur. **Coche « Add python.exe to PATH »** en bas de la première fenêtre (important).
3. Clique sur **Install Now**. Garde les options par défaut : elles incluent *tcl/tk*, nécessaire à la
   fenêtre du logiciel.
4. Vérifie dans un terminal :
   ```
   python --version
   ```
   Tu dois voir `Python 3.x.x` (3.9 ou plus récent).

## Étape 2 — Récupérer le logiciel

Mets le dossier du logiciel où tu veux, par exemple `C:\Walkman\`. Il doit contenir au moins :

```
telechargeur.pyw
serveur.py
habillage.py
walkman.ico
.env.example
README.md
INSTALLATION.md
```

Si tu as le projet sur GitHub : bouton **Code › Download ZIP**, puis décompresse-le.

## Étape 3 — yt-dlp

1. Va sur [la page des versions de yt-dlp](https://github.com/yt-dlp/yt-dlp/releases/latest).
2. Dans **Assets**, télécharge **`yt-dlp.exe`**.
3. Place-le **dans le dossier du logiciel**, à côté de `telechargeur.pyw`.

Plus tard, le bouton **Mettre à jour yt-dlp** du logiciel le gardera à jour.

## Étape 4 — ffmpeg et ffprobe

ffmpeg convertit en MP3, assemble les MP4 et ajoute les pochettes.

1. Va sur [les builds FFmpeg de yt-dlp](https://github.com/yt-dlp/FFmpeg-Builds/releases/latest).
2. Télécharge **`ffmpeg-master-latest-win64-gpl.zip`**.
3. Décompresse-le, ouvre le dossier `bin` qu'il contient.
4. Copie **`ffmpeg.exe`** et **`ffprobe.exe`** dans le dossier du logiciel.

Le dossier ressemble maintenant à :

```
telechargeur.pyw
serveur.py
habillage.py
yt-dlp.exe
ffmpeg.exe
ffprobe.exe
…
```

## Étape 5 — Deno (pour YouTube)

yt-dlp a besoin de Deno pour lire YouTube. Dans un terminal :

```
winget install DenoLand.Deno
```

Ferme puis rouvre le terminal, et vérifie : `deno --version`.

## Étape 6 — Les petits modules Python

Dans un terminal :

```
python -m pip install segno pillow
```

Tu peux aussi lancer `python -m pip install -r requirements.txt` depuis le dossier `outils`.

- **segno** dessine le **QR code** pour le téléphone. Sans lui, le logiciel affiche le lien en texte et
  propose un bouton **Installer le QR code**.
- **Pillow** permet de **coller une capture** depuis le presse-papiers sur le PC.

## Étape 7 — La clé API Gemini (obligatoire pour lire les captures)

**La lecture des captures d'écran (« 📷 Lire une capture d'écran ») ne fonctionne qu'avec une clé API
Gemini.** C'est l'IA de Google qui lit les titres sur l'image. Sans clé, tout le reste du logiciel marche.
La clé est **gratuite** (avec un quota journalier largement suffisant).

1. Va sur [aistudio.google.com/apikey](https://aistudio.google.com/apikey) et connecte-toi avec un compte
   Google.
2. Clique sur **Create API key** (*Créer une clé API*), puis **copie** la clé (une longue suite de
   caractères qui commence souvent par `AIza…`).
3. Mets-la dans le logiciel, au choix :
   - **le plus simple** : lance le logiciel (étape 8), **⚙ Paramètres › Gemini › Coller / changer la
     clé…**, colle, OK. Le logiciel l'enregistre et la **teste** tout de suite ;
   - **à la main** : copie `.env.example` en un fichier nommé **`.env`** (dans le dossier du logiciel),
     ouvre-le avec le Bloc-notes et complète la ligne :
     ```
     GEMINI_API_KEY=colle_ta_cle_ici
     ```
4. Vérifie : **⚙ Paramètres › Gemini › Tester** doit répondre « La clé et le modèle fonctionnent ».
   En ligne de commande : `python telechargeur.pyw --gemini-test`.

⚠ **Ta clé est personnelle** : ne la mets jamais dans un message, sur GitHub ou dans une capture.
Chaque personne qui installe le logiciel crée **sa propre** clé. Le fichier `.env` n'est jamais publié
(il est exclu de git) et la clé n'est jamais envoyée aux téléphones.

## Étape 8 — Premier lancement

1. Double-clique sur **`telechargeur.pyw`**.
2. Le journal, en bas, doit afficher le chemin de `yt-dlp`, `ffmpeg` et `ffprobe`. S'il dit
   « introuvable », revois les étapes 3 et 4.
3. Essai : choisis **🎵 Musique (MP3)**, tape une ligne (ex. un titre libre de droits), choisis le
   **Dossier**, puis **⬇ Télécharger**. Une ligne verte ✔ = c'est bon.

## Étape 9 — Connecter un téléphone à la maison

1. Le téléphone et le PC doivent être sur **le même Wi-Fi**.
2. Dans le logiciel, clique sur **📱 Serveur : OFF** : il passe à **ON** et le QR code s'affiche.
3. **La première fois**, Windows demande d'autoriser Python à communiquer : coche **Réseaux privés**,
   puis **Autoriser**.
4. Si ton Wi-Fi est classé **Public** par Windows, le pare-feu bloque le téléphone. Change-le en **Privé** :
   *Paramètres › Réseau et Internet › Wi-Fi › (ton réseau) › Type de profil réseau › **Privé***.
5. Scanne le QR code avec l'appareil photo du téléphone : la page **Walkman** s'ouvre.
6. Pour l'utilisation, voir le [README](README.md#depuis-un-téléphone-à-la-maison).

## Étape 10 — Accès depuis une autre ville (Tailscale)

Exemple : **ta copine est dans une autre ville** et veut télécharger une musique pendant que ton PC est
allumé chez toi. On utilise **Tailscale** : un réseau privé chiffré entre ton PC et son téléphone,
gratuit. Ton PC **n'est pas ouvert sur Internet** : seuls les appareils que tu autorises le voient.

### 10.1 — Sur ton PC (une seule fois)

1. Va sur [tailscale.com/download](https://tailscale.com/download), installe **Tailscale pour Windows**.
2. Connecte-toi (compte Google, Microsoft ou Apple) : ça crée ton réseau Tailscale. Ton PC reçoit une
   adresse qui commence par **`100.`**.
3. Rends le réseau Tailscale « Privé » pour que le pare-feu laisse passer : touche **Windows**, tape
   `powershell`, **clic droit › Exécuter en tant qu'administrateur**, puis :
   ```
   Set-NetConnectionProfile -InterfaceAlias "Tailscale" -NetworkCategory Private
   ```
4. Tailscale démarre avec Windows : rien d'autre à faire.

### 10.2 — Partager ton PC avec elle (une seule fois)

1. Sur ton PC, ouvre la console : [login.tailscale.com/admin/machines](https://login.tailscale.com/admin/machines).
2. Sur la ligne de ton PC, clique sur **…** puis **Share…** (*Partager*), et copie le **lien d'invitation**.
3. Envoie-lui ce lien.
4. **Elle**, sur son téléphone :
   1. installe l'app **Tailscale** (App Store ou Google Play) ;
   2. crée son compte gratuit (Google, Apple ou Microsoft) ;
   3. ouvre ton lien d'invitation et **accepte** : ton PC apparaît dans son app Tailscale.

Elle ne voit **que ton PC**, rien d'autre de ton réseau, et tu peux arrêter le partage quand tu veux
depuis la même console.

### 10.3 — À chaque fois qu'elle veut télécharger

1. **Chez toi** : le PC est allumé, le logiciel est ouvert, **📱 Serveur sur ON**. Si tu pars, allume le
   serveur **avant de partir** : il empêche le PC de se mettre en veille.
2. Dans la fenêtre du QR code, copie le lien **🌍 Hors de la maison (Tailscale)**
   (il ressemble à `http://100.x.x.x:8765/?t=…`) et envoie-le-lui (SMS, WhatsApp…).
   Si cette ligne n'apparaît pas, Tailscale n'est pas connecté sur le PC.
3. **Elle** : active Tailscale dans l'app (interrupteur **Connected**), puis ouvre le lien. La page
   Walkman s'ouvre : MP3/MP4, qualité, liste, **⬇ Télécharger sur ce téléphone**, puis
   **⬇ Tout enregistrer**. Les fichiers arrivent **sur son téléphone**.

À savoir :
- Le lien **change** à chaque rallumage du serveur et à chaque **Nouveau QR code** : renvoie-le alors.
- Ne publie pas ce lien : il donne accès à ton serveur pendant la session.
- Les téléchargements passent par **ta** connexion Internet, et les captures qu'elle fait lire utilisent
  **ta** clé Gemini.
- Si le lien ne répond pas : Tailscale doit être **activé sur les deux appareils**, le logiciel sur
  **ON**, et l'étape 10.1-3 faite.

## Étape 11 — Raccourci sur le Bureau

Pour lancer le logiciel sans fenêtre noire :

1. Clic droit sur le Bureau › **Nouveau › Raccourci**.
2. Emplacement (adapte le chemin) :
   ```
   pythonw.exe "C:\Walkman\telechargeur.pyw"
   ```
3. Nom : **Walkman**, puis **Terminer**.
4. Pour l'icône cassette : clic droit sur le raccourci › **Propriétés › Changer d'icône** › **Parcourir** ›
   choisis `walkman.ico` dans le dossier du logiciel.

## Vérification finale

- [ ] Le journal affiche les chemins de yt-dlp, ffmpeg et ffprobe.
- [ ] Un MP3 de test se télécharge (ligne verte ✔).
- [ ] **⚙ Paramètres › Gemini › Tester** répond que la clé fonctionne.
- [ ] **📱 Serveur : ON** affiche un QR code, et le téléphone ouvre la page en le scannant.
- [ ] *(Facultatif)* La ligne **🌍 Hors de la maison (Tailscale)** apparaît et le lien s'ouvre sur un
      téléphone hors du Wi-Fi.

## Mettre à jour

- **yt-dlp** : bouton **Mettre à jour yt-dlp** dans le logiciel (à faire si YouTube renvoie « 403 »).
- **Le logiciel** : remplace `telechargeur.pyw`, `serveur.py` et `habillage.py` par les nouvelles versions, puis **ferme et
  relance** le logiciel. Tes réglages (`telechargeur_config.json`) et ta clé (`.env`) sont conservés.

En cas de souci, la section [Dépannage du README](README.md#dépannage) liste les messages courants.
