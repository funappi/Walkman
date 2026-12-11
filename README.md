# <img src="docs/icone.svg" width="40" height="40" alt=""> Walkman

**Colle une liste de morceaux, récupère les MP3 (ou les MP4).** Depuis un PC Windows, ou depuis un
téléphone qui scanne un QR code. Chaque échec est expliqué.

![La fenêtre Windows pendant un téléchargement](docs/captures/fenetre-sombre.png)

## Ce qu'il fait

- **Liste libre** : une ligne par morceau, « Artiste - Titre » ou un lien. Numéros, puces et doublons sont nettoyés.
- **MP3** avec pochette et tags (SD ou HD), ou **MP4** (480p, 1080p, qualité maximale).
- **Filtres** : durée, et exclusion des live, remix, cover et karaoké.
- **Échecs expliqués** en clair, avec un bouton pour réessayer.
- **Capture d'écran → liste** : une capture de playlist est lue par l'API Gemini (facultatif, clé personnelle).
- **Mode téléphone** : on scanne un QR code et les fichiers arrivent sur le téléphone, sans rien y installer.

| Thème clair | Sur le téléphone |
|---|---|
| <img src="docs/captures/fenetre-clair.png" width="560" alt="La fenêtre en thème clair"> | <img src="docs/captures/telephone.png" width="220" alt="La page du téléphone"> |

## Démarrer

Python sous Windows, plus `yt-dlp.exe`, `ffmpeg.exe` et `ffprobe.exe` : tout est détaillé pas à pas dans le
[guide d'installation](outils/INSTALLATION.md). Les réglages et options sont dans le
[mode d'emploi](outils/README.md).

Technique : Python et Tkinter pour la fenêtre, serveur HTTP de la bibliothèque standard et page HTML/CSS/JS
sans framework pour le téléphone, tests pytest.

## Crédits

**Walkman repose sur [yt-dlp](https://github.com/yt-dlp/yt-dlp).** C'est yt-dlp qui cherche et télécharge ;
Walkman est une interface autour de lui. Merci à ses auteurs et contributeurs.

Walkman utilise aussi [FFmpeg](https://ffmpeg.org/) pour la conversion et, de façon facultative,
[segno](https://github.com/heuer/segno) (QR code) et [Pillow](https://python-pillow.org/) (collage d'image).

Aucun de ces logiciels n'est inclus dans ce dépôt : chacun s'installe à part et garde sa propre licence.

## Licence

[PolyForm Noncommercial 1.0.0](LICENSE.md) : utilisation, modification et partage autorisés à des fins non
commerciales. La licence couvre le code de Walkman, pas les logiciels cités ci-dessus.

## Usage responsable

Ne télécharge que des contenus que tu as le droit de télécharger, et respecte les conditions des sites.
