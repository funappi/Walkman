# 🎧 Walkman — Téléchargeur de listes

Logiciel Windows qui télécharge **une liste entière de musiques (MP3) ou de vidéos (MP4)** avec
[yt-dlp](https://github.com/yt-dlp/yt-dlp), et te dit clairement **lesquelles ont échoué et pourquoi**.

Il s'utilise **sur l'ordinateur**, ou **depuis un téléphone** : tu scannes un QR code, tu tapes ta liste
sur le téléphone, l'ordinateur fait le travail et les fichiers arrivent **sur le téléphone**.

> **📷 Lecture des captures d'écran : il faut une clé API Gemini.**
> Le bouton « Lire une capture d'écran » (sur le PC comme sur le téléphone) envoie l'image à l'IA Gemini
> de Google, qui en extrait les titres. **Sans clé API, cette fonction ne marche pas** (tout le reste,
> si). La clé est gratuite : voir l'[étape 7 du guide d'installation](INSTALLATION.md#étape-7--la-clé-api-gemini-obligatoire-pour-lire-les-captures).

**➡ Installation pas à pas : [INSTALLATION.md](INSTALLATION.md)**

---

## Sommaire

- [Ce qu'il sait faire](#ce-quil-sait-faire)
- [Sur l'ordinateur](#sur-lordinateur)
- [Depuis un téléphone, à la maison](#depuis-un-téléphone-à-la-maison)
- [Depuis un téléphone, ailleurs (une autre ville)](#depuis-un-téléphone-ailleurs-une-autre-ville)
- [Lire une capture d'écran (Gemini)](#lire-une-capture-décran-gemini)
- [Paramètres et filtres](#paramètres-et-filtres)
- [Sécurité](#sécurité)
- [Dépannage](#dépannage)
- [Ligne de commande, tests, fichiers](#ligne-de-commande)

---

## Ce qu'il sait faire

- **Liste libre** : une ligne = « Artiste - Titre » ou un lien (YouTube, SoundCloud, Dailymotion… tout ce
  que lit yt-dlp). Numéros, puces, lignes vides et doublons sont nettoyés tout seuls, sans abîmer
  « 50 Cent - In da Club » ou « 99 Luftballons ».
- **🎵 MP3** avec pochette et tags, ou **🎬 MP4**.
- **Filtres** : plus de mix d'une heure, de live ou de karaoké à la place du morceau.
- **📷 Capture d'écran → liste** : une capture de playlist (Spotify, Deezer, Apple Music…) devient une
  liste de titres, que tu relis et corriges avant de télécharger (**clé Gemini nécessaire**).
- **📱 Téléphone** : bouton **ON/OFF** sur le PC, **QR code neuf** à chaque session, téléchargement
  **directement sur le téléphone** avec barres de progression, **qualité au choix** et
  **Tout enregistrer** en un geste.
- Journal en couleur, récapitulatif des échecs, **« Remettre les échecs dans la liste »**,
  **Mise à jour de yt-dlp** en un clic, bouton **Arrêter** propre, thème clair / sombre.

## Sur l'ordinateur

1. Lance le logiciel (double-clic sur `telechargeur.pyw`).
2. Choisis **🎵 Musique (MP3)** ou **🎬 Vidéo (MP4)** en haut.
3. Colle ta liste :
   ```
   1. Daft Punk - One More Time
   2) Stromae - Alors on danse
   - 50 Cent - In da Club
   # cette ligne est ignorée
   https://www.youtube.com/watch?v=dQw4w9WgXcQ
   ```
4. Choisis le **dossier** de destination, puis **⬇ Télécharger**.

À la fin, les échecs sont listés avec leur raison et enregistrés dans `echecs_AAAA-MM-JJ_HHhMM.txt`.
**Remettre les échecs dans la liste** te permet de les corriger et de relancer.

## Depuis un téléphone, à la maison

Le téléphone doit être sur **le même Wi-Fi** que l'ordinateur.

1. Sur le PC, clique sur **📱 Serveur : OFF** : il passe à **ON** (vert) et un **QR code** s'affiche.
2. Scanne le QR code avec l'appareil photo du téléphone : la page Walkman s'ouvre. Rien à installer.
3. Sur le téléphone :
   1. en haut, **MP3** ou **MP4** et la qualité :

      | Format | Qualité | Détail |
      |---|---|---|
      | MP3 | **SD** | 128 kbit/s · 44,1 kHz · ≈ 1 Mo par minute |
      | MP3 | **HD** | 320 kbit/s · 48 kHz · ≈ 2,4 Mo par minute (ne dépasse pas la qualité de la source) |
      | MP4 | **480p** | léger |
      | MP4 | **1080p** | Full HD, en H.264 lisible par tous les téléphones |
      | MP4 | **Max** | jusqu'à 4K, parfois en AV1 que les anciens téléphones (ex. iPhone 11) ne lisent pas |

   2. **1. Ta liste** : tape ou colle les titres, ou **📷 Lire une capture d'écran**.
   3. **⬇ Télécharger sur ce téléphone**. Chaque morceau passe par *Préparation sur l'ordinateur* →
      *Envoi vers ce téléphone (x %)* → *✔ Prêt*.
   4. **⬇ Tout enregistrer** (ou **💾 Enregistrer** morceau par morceau) :
      - **Android** : les fichiers arrivent un par un dans *Téléchargements* (Chrome demande une fois
        d'autoriser plusieurs téléchargements ; s'il dit « non sécurisé », touche **Conserver**) ;
      - **iPhone** : un seul fichier **.zip** arrive dans l'app **Fichiers › Téléchargements** ; touche-le,
        il se décompresse en tes morceaux.
4. Quand tu as fini, remets **📱 Serveur** sur **OFF**.

Bon à savoir :
- Ce que le téléphone télécharge **n'est pas gardé sur le PC** (dossier temporaire effacé ensuite).
- Le téléphone **n'a aucun accès aux fichiers du PC**.
- Tant que le serveur est sur ON, **le PC ne se met pas en veille** (l'écran peut s'éteindre ;
  fermer le capot d'un portable le met quand même en veille).
- **Nouveau QR code** ou **OFF** déconnecte tous les téléphones ; il faut alors rescanner.
- Après une mise à jour du logiciel, **ferme-le et relance-le** : sinon les téléphones gardent
  l'ancienne page.

## Depuis un téléphone, ailleurs (une autre ville)

Exemple : **ta copine est dans une autre ville et veut télécharger une musique**, ton PC est allumé
chez toi avec le logiciel ouvert.

Le lien du QR code ne marche que sur ton Wi-Fi. Pour l'utiliser de loin **sans ouvrir ton PC sur
Internet**, on passe par **[Tailscale](https://tailscale.com)** : un réseau privé chiffré, gratuit, entre
ton PC et son téléphone. Personne d'autre ne peut voir ton PC.

**Une seule fois (≈ 10 minutes)** — le détail est dans [INSTALLATION.md, étape 10](INSTALLATION.md#étape-10--accès-depuis-une-autre-ville-tailscale) :
1. Toi : installe Tailscale sur ton PC et connecte-toi.
2. Toi : **partage ton PC** avec elle depuis la console Tailscale (« Share… ») et envoie-lui le lien
   d'invitation.
3. Elle : installe l'app Tailscale sur son téléphone, crée son compte gratuit, accepte l'invitation.

**À chaque fois qu'elle veut télécharger :**
1. Ton PC est allumé, le logiciel est ouvert et **📱 Serveur est sur ON**. Si tu pars de chez toi,
   allume le serveur **avant** de partir.
2. Dans la fenêtre du QR code, copie le lien **🌍 Hors de la maison (Tailscale)** et envoie-le-lui par
   message.
3. Elle active Tailscale sur son téléphone, ouvre le lien, puis utilise la page comme à la maison :
   les fichiers arrivent **sur son téléphone**.

Le lien change à chaque fois que le serveur est rallumé ou que tu fais **Nouveau QR code** : renvoie-le
alors. Les téléchargements passent par ta connexion Internet (environ 4 à 10 Mo par musique). Les
captures qu'elle fait lire utilisent **ta** clé Gemini (10 lectures par minute au maximum).

## Lire une capture d'écran (Gemini)

**Il faut une clé API Gemini** (gratuite, voir [l'étape 7 du guide](INSTALLATION.md#étape-7--la-clé-api-gemini-obligatoire-pour-lire-les-captures)).

- **Sur le PC** : **📷 Depuis une image** → *Coller l'image du presse-papiers* (après **Win + Maj + S**)
  ou *Choisir un fichier image*. Coller demande Pillow (`pip install pillow`).
- **Sur le téléphone** : **📷 Lire une capture d'écran**, choisis une ou plusieurs images. Chaque capture
  s'affiche en vignette sous la liste avec son état (*Lecture par Gemini… 4 s*, puis *✔ 12 titres ajoutés*
  ou *✘* et la raison). **Touche la vignette pour la voir en grand** et comparer avec la liste.

Les titres sont **ajoutés à la liste, jamais téléchargés tout seuls** : relis, corrige ce qui manque,
puis lance le téléchargement.

La clé reste **sur le PC** : le téléphone envoie seulement l'image. Elle est lue dans la variable
d'environnement `GEMINI_API_KEY`, sinon dans le fichier `.env` à côté du logiciel. Elle n'apparaît
jamais dans le journal, les erreurs ou les adresses web. Chaque personne qui installe le logiciel met
**sa propre** clé : ne partage jamais la tienne. Modèle par défaut : `gemini-3.8-flash` (pour en changer,
ajoute `GEMINI_MODEL=…` dans `.env`).

## Paramètres et filtres

Tout se règle dans **⚙ Paramètres** sur le PC.

| Réglage | Par défaut |
|---|---|
| **Activer les filtres de durée** | coché |
| Durée max musique / vidéo (minutes, `0` = pas de limite) | 10 min / 30 min |
| Durée min (secondes, `0` = pas de limite) | 30 s (écarte extraits et shorts) |
| **Éviter live / remix / cover / karaoké** | coché |
| **Appliquer aussi aux liens directs** | décoché (un lien collé est pris tel quel) |
| **Gemini** : coller / changer la clé, **Tester** | — |
| **Thème** : Clair / Sombre / Système | Système |

Avec les filtres, une recherche « Artiste - Titre » regarde les **5 premiers résultats** et garde le
premier qui passe. Un mot que tu as écrit toi-même n'est pas exclu (« Wings - Live and Let Die »
fonctionne). Pour un **film** ou une vidéo longue, **colle le lien** : les liens ne sont pas filtrés.

## Sécurité

- Le serveur du téléphone n'existe que quand le bouton est sur **ON**. Rien n'est ouvert sur Internet ;
  l'accès de loin passe uniquement par Tailscale.
- Chaque session a un **jeton secret** différent, dans le QR code et le lien. Sans lui, le serveur répond
  « Session terminée ». Ne poste pas le lien publiquement.
- Le téléphone ne voit que ses propres téléchargements, jamais les fichiers du PC.
- La connexion à la maison n'est pas chiffrée (HTTP) : utilise-la sur ton Wi-Fi, pas sur un Wi-Fi public.
  Par Tailscale, tout est chiffré.

## Dépannage

| Problème | Que faire |
|---|---|
| Le téléphone n'ouvre pas la page (à la maison) | même Wi-Fi que le PC ; Windows › Wi-Fi › Propriétés : réseau **Privé** ; autoriser Python dans le pare-feu |
| Le lien Tailscale ne répond pas | Tailscale activé sur les deux appareils ; voir [INSTALLATION.md, étape 10](INSTALLATION.md#étape-10--accès-depuis-une-autre-ville-tailscale) (réseau Tailscale en Privé) |
| « Session terminée » sur le téléphone | le serveur a été éteint ou le QR code a changé : rescanne / redemande le lien |
| Les téléphones ont l'ancienne page | ferme et relance le logiciel sur le PC |
| « Lire une capture » grisé ou « clé Gemini non configurée » | ajoute la clé : ⚙ Paramètres › Gemini |
| clé API invalide ou refusée | recolle la clé, puis **Tester** |
| quota Gemini dépassé (429) | attends un peu |
| aucun titre trouvé dans l'image | recadre la capture sur la liste des morceaux |
| accès refusé (403) | **Mettre à jour yt-dlp** |
| trop de requêtes (429) / vérification anti-robot | attends quelques minutes, ou change de réseau |
| aucun résultat trouvé | corrige l'orthographe ou colle un lien |
| aucune version de moins de X min trouvée | augmente la durée max, décoche « Éviter… », ou colle un lien |
| ffmpeg introuvable | `ffmpeg.exe` et `ffprobe.exe` à côté du logiciel |
| Pas de QR code, seulement le lien | **Installer le QR code** dans la fenêtre, ou `pip install segno` |
| La vidéo « Max » ne se lit pas sur l'iPhone | choisis **1080p** |

## Ligne de commande

```bat
python telechargeur.pyw --test liste.txt dossier                       :: MP3, filtres par défaut
python telechargeur.pyw --test liste.txt dossier --qualite sd          :: MP3 128 kbit/s (ou hd)
python telechargeur.pyw --test liste.txt dossier --mp4 --qualite 1080  :: MP4 1080p (ou 480)
python telechargeur.pyw --test liste.txt dossier --duree 5             :: durée max 5 min
python telechargeur.pyw --test liste.txt dossier --sans-filtre         :: premier résultat, tel quel
python telechargeur.pyw --test liste.txt dossier --commandes           :: montre les commandes, sans télécharger
python telechargeur.pyw --image capture.png                            :: affiche les titres lus
python telechargeur.pyw --gemini-test                                  :: vérifie la clé et le modèle Gemini
python telechargeur.pyw --serveur [--port N] [--local]                 :: serveur du téléphone sans fenêtre
```

Autres options de `--test` : `--duree-min S`, `--sans-duree`, `--sans-exclusions`, `--liens-aussi`.
Code de retour : `0` = tout a réussi, `1` = au moins un échec, `2` = erreur d'utilisation.

## Tests

```bat
pip install pytest
python -m pytest tests
```

Ils démarrent un vrai serveur sur `127.0.0.1` (yt-dlp et Gemini sont simulés) et vérifient le jeton,
les cookies, les accès interdits, l'envoi au téléphone, le .zip, les qualités et les limites.

## Fichiers

```
telechargeur.pyw          le logiciel (fenêtre + ligne de commande)
serveur.py                le serveur du téléphone (page mobile, QR code, envoi des fichiers)
habillage.py              l'apparence cassette : images et icône (aucune logique)
walkman.ico               l'icône du raccourci Windows
tests/                    tests automatiques (pytest)
.env.example              modèle du fichier de clé API
.env                      ta clé Gemini (à créer, jamais publié)
telechargeur_config.json  tes réglages (créé tout seul, jamais publié)
INSTALLATION.md           le guide d'installation pas à pas
yt-dlp.exe, ffmpeg.exe…   à ajouter toi-même (voir le guide)
```

## Usage responsable

Ce logiciel n'est qu'une interface pour yt-dlp. Télécharge uniquement des contenus que tu as le droit de
télécharger (domaine public, licences libres, tes propres vidéos…) et respecte les conditions
d'utilisation des sites. Les contenus protégés par DRM (Netflix, films loués…) ne sont pas pris en charge.
