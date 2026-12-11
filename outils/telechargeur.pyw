#!/usr/bin/env python3
"""
Téléchargeur de listes — interface simple pour yt-dlp + ffmpeg.

Colle une liste (une ligne = une musique/vidéo), choisis Musique (MP3) ou
Vidéo (MP4), clique sur Télécharger. Les échecs sont listés à la fin et
enregistrés dans un fichier texte dans le dossier de destination.

Formats acceptés par ligne :
  - « Artiste - Titre » (ou n'importe quel texte de recherche)
  - un lien (YouTube, SoundCloud, etc. — tout ce que yt-dlp sait lire)
  Les numéros (« 1. », « 2) », « 3 - ») et puces (« - », « • ») en début
  de ligne sont retirés automatiquement. Les lignes vides et celles
  commençant par # sont ignorées. Les doublons sont sautés.

Filtres (réglables dans ⚙ Paramètres) : durée max et durée min (0 = pas de
limite), et exclusion des live / remix / cover / karaoké. Pour une recherche
filtrée, yt-dlp prend le premier des 5 premiers résultats qui passe ; sans
aucun filtre, c'est le premier résultat tel quel (ytsearch1).

Thème clair, sombre ou celui de Windows (⚙ Paramètres).

Bouton « 📷 Depuis une image » : lit une capture d'écran de playlist avec
l'API Gemini (clé GEMINI_API_KEY dans le fichier .env à côté du script).

Bouton « 📱 Serveur » : allume (ON) ou éteint (OFF) un petit serveur web pour
piloter le logiciel depuis un téléphone du même Wi-Fi. Chaque activation affiche
un QR code neuf à scanner (voir serveur.py).

Mode sans fenêtre (pour tester) :
  python telechargeur.pyw --test liste.txt dossier [--mp4] [--qualite 480|1080|sd|hd] [--duree N]
                          [--duree-min S] [--sans-duree] [--sans-exclusions]
                          [--sans-filtre] [--liens-aussi] [--commandes]
  (--commandes affiche les commandes yt-dlp sans rien télécharger)
  python telechargeur.pyw --image capture.png
  python telechargeur.pyw --gemini-test        (vérifie la clé et le modèle Gemini)
  python telechargeur.pyw --serveur [--port N] [--local]
                                               (serveur du téléphone, sans fenêtre)
"""
import base64
import datetime
import importlib.util
import io
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from collections import namedtuple
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import habillage
import serveur

if getattr(sys, "frozen", False):  # .exe PyInstaller
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(APP_DIR, "telechargeur_config.json")
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

OUTILS = {"ytdlp": "yt-dlp", "ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}


# ---------------------------------------------------------------- config

def charger_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def sauver_config(cfg):
    try:
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def dossier_defaut():
    for nom in ("Music", "Musique", "Downloads", "Téléchargements"):
        p = Path.home() / nom
        if p.is_dir():
            return str(p / "yt-dlp")
    return str(Path.home() / "yt-dlp")


# ------------------------------------------------- recherche des outils

def trouver_outil(cle, cfg):
    """outils\\ à côté du script, puis le script lui-même, puis le PATH,
    puis le chemin mémorisé (choisi un jour via la boîte de dialogue)."""
    nom = OUTILS[cle]
    noms = (nom + ".exe", nom) if os.name == "nt" else (nom,)
    for dossier in (os.path.join(APP_DIR, "outils"), APP_DIR):
        for n in noms:
            p = os.path.join(dossier, n)
            if os.path.isfile(p):
                return p
    w = shutil.which(nom)
    if w:
        return os.path.abspath(w)
    p = cfg.get(cle)
    if p and os.path.isfile(p):
        return p
    return None


def trouver_outils(cfg):
    """Renvoie {cle: chemin ou None} et mémorise les chemins trouvés dans cfg."""
    chemins = {cle: trouver_outil(cle, cfg) for cle in OUTILS}
    for cle, p in chemins.items():
        if p:
            cfg[cle] = p
    return chemins


# ------------------------------------------- préparation de la liste

Element = namedtuple("Element", "nom cible")

LIEN = re.compile(r"^(?:https?://|www\.)\S+$", re.I)
PUCE = re.compile(r"^(?:[-*+>]\s+|[•·▪●◦–—]\s*)")
# « 1. » « 2) » — le point ne doit pas être suivi d'un chiffre (« 2.0 »)
NUMERO = re.compile(r"^\d{1,3}(?:\.(?!\d)|\))\s*")
# « 3 - » : retiré seulement si la suite garde la forme « Artiste - Titre »,
# pour ne pas abîmer « 311 - Amber » ou « 50 Cent - In da Club »
NUMERO_TIRET = re.compile(r"^\d{1,3}\s*[-–—]\s+")
COMMENTAIRE_FIN = re.compile(r"\s{2,}#.*$")  # « titre    # raison » des fichiers d'échecs
RECHERCHE = "ytsearch1:"


def nettoyer_ligne(ligne):
    l = COMMENTAIRE_FIN.sub("", ligne.strip())
    l = PUCE.sub("", l, count=1).strip()
    m = NUMERO.match(l)
    if m:
        l = l[m.end():].strip()
    else:
        m = NUMERO_TIRET.match(l)
        if m and re.search(r"\s[-–—]\s", l[m.end():]):
            l = l[m.end():].strip()
    return l


def cle_doublon(nom):
    return " ".join(nom.casefold().split())


def preparer(texte):
    """Transforme le texte collé en liste d'Element(nom affiché, cible yt-dlp)."""
    items, vus = [], set()
    for ligne in texte.splitlines():
        if not ligne.strip() or ligne.strip().startswith("#"):
            continue
        l = nettoyer_ligne(ligne)
        cle = cle_doublon(l)
        if not l or cle in vus:
            continue
        vus.add(cle)
        if LIEN.match(l):
            items.append(Element(l, l if "://" in l else "https://" + l))
        else:
            items.append(Element(l, RECHERCHE + l))
    return items


# ------------------------------------------------------------- filtres

# duree_max en minutes, duree_min en secondes (0 = pas de limite), eviter =
# exclure live/remix/cover/karaoké, liens = appliquer aussi aux liens collés.
# Aucun filtre actif → None (recherche simple ytsearch1).
Filtres = namedtuple("Filtres", "duree_max duree_min eviter liens")

DUREE_MIN = 30  # secondes : écarte les extraits et les shorts
# Qualités vidéo plafonnées : la meilleure en dessous (sinon la plus proche), en H.264
# pour être lisible sur tous les téléphones. Toute autre valeur = le maximum disponible.
QUALITES = ("480", "1080")
# Qualités musique : débit MP3 et fréquence d'échantillonnage. Sans qualité : MP3 VBR au
# mieux (comme avant). HD ne peut pas dépasser la source (YouTube : ~160 kbit/s Opus).
QUALITES_AUDIO = {"sd": ("128K", 44100), "hd": ("320K", 48000)}
DUREE_DEFAUT = {"audio": 10, "video": 30}
MOTS_EXCLUS = ("live", "remix", "cover", "karaoke", "karaoké")


def creer_filtres(duree_max, duree_min, eviter, liens):
    """Filtres, ou None si aucun n'a d'effet."""
    if not (duree_max or duree_min or eviter):
        return None
    return Filtres(duree_max, duree_min, eviter, liens)


def expression_filtre(filtres, texte=""):
    """Construit l'expression --match-filter. « <=? » laisse passer les vidéos
    sans durée connue. Un mot exclu que tu as toi-même écrit dans la recherche
    (« Live and Let Die ») n'est pas exclu."""
    parts = []
    if filtres.duree_max > 0:
        parts.append(f"duration<=?{filtres.duree_max * 60}")
    if filtres.duree_min > 0:
        parts.append(f"duration>=?{filtres.duree_min}")
    if filtres.eviter:
        parts.append("!is_live")
        t = texte.casefold()
        mots = [m for m in MOTS_EXCLUS if not re.search(rf"\b{m}\b", t)]
        if mots:
            parts.append("title!~='(?i)\\b(" + "|".join(mots) + ")\\b'")
    return " & ".join(parts)


def raison_filtre(filtres):
    mx, mn = filtres.duree_max, filtres.duree_min
    if mx and mn:
        quoi = f"aucune version entre {mn} s et {mx} min trouvée"
    elif mx:
        quoi = f"aucune version de moins de {mx} min trouvée"
    elif mn:
        quoi = f"aucune version de plus de {mn} s trouvée"
    else:
        quoi = "aucune version valable trouvée"
    return quoi + (" (ou live / remix / cover / karaoké)" if filtres.eviter else "")


def decrire_filtres(filtres):
    if not filtres:
        return "sans filtre"
    morceaux = []
    if filtres.duree_max:
        morceaux.append(f"≤ {filtres.duree_max} min")
    if filtres.duree_min:
        morceaux.append(f"≥ {filtres.duree_min} s")
    if filtres.eviter:
        morceaux.append("sans live/remix/cover/karaoké")
    if filtres.liens:
        morceaux.append("liens compris")
    return "filtres : " + ", ".join(morceaux)


def construire_cmd(outils, element, dossier, mode, filtres=None, qualite=None):
    cible = element.cible
    cmd = [
        outils["ytdlp"],
        "--encoding", "utf-8",
        "--no-warnings",
        "--no-playlist",
        "--print", "after_move:filepath",
        "--no-simulate",
        "--embed-metadata",
        "-o", os.path.join(dossier, "%(title)s.%(ext)s"),
    ]
    if outils.get("ffmpeg"):
        cmd += ["--ffmpeg-location", os.path.dirname(outils["ffmpeg"])]
    if mode == "audio":
        debit, frequence = QUALITES_AUDIO.get(qualite, ("0", None))
        cmd += [
            "-f", "bestaudio/best",
            "-x", "--audio-format", "mp3", "--audio-quality", debit,
            "--embed-thumbnail", "--convert-thumbnails", "jpg",
        ]
        if frequence:
            cmd += ["--postprocessor-args", f"ExtractAudio+ffmpeg_o:-ar {frequence}"]
    elif qualite in QUALITES:
        cmd += [
            "-f", "bv*+ba/b", "-S", f"res:{qualite},vcodec:h264,ext:mp4:m4a",
            "--merge-output-format", "mp4",
        ]
    else:
        cmd += [
            "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "--merge-output-format", "mp4",
        ]
    recherche = cible.startswith(RECHERCHE)
    if filtres and (recherche or filtres.liens):
        # --print rend yt-dlp silencieux : --no-quiet fait réapparaître
        # « does not pass filter », seul moyen de savoir qu'une vidéo a été écartée
        cmd += ["--no-quiet", "--no-progress",
                "--match-filter", expression_filtre(filtres, element.nom)]
        if recherche:
            # 5 résultats, on garde le premier qui passe (yt-dlp sort alors en code 101)
            cible = "ytsearch5:" + cible[len(RECHERCHE):]
            cmd += ["--max-downloads", "1"]
    cmd.append(cible)
    return cmd


# ------------------------------------------------- analyse des erreurs

RAISONS = [
    (("no video results", "no results found"), "aucun résultat trouvé"),
    (("private video", "this video is private"), "vidéo privée"),
    (("confirm your age", "age-restricted", "age restricted",
      "inappropriate for some users"), "restriction d'âge (connexion requise)"),
    (("not a bot",), "YouTube demande une vérification anti-robot"),
    (("in your country", "geo restrict", "geo-restrict", "geoblocked"),
     "bloquée dans ton pays"),
    (("ffmpeg not found", "ffprobe not found", "ffmpeg is not installed",
      "--ffmpeg-location"), "ffmpeg introuvable"),
    (("http error 403", "403: forbidden"),
     "accès refusé (403) — mets à jour yt-dlp (bouton « Mettre à jour yt-dlp »)"),
    (("http error 429", "too many requests"),
     "trop de requêtes (429) — attends un peu et réessaie"),
    (("getaddrinfo failed", "errno 11001", "errno 11002", "name resolution",
      "failed to resolve", "network is unreachable", "no route to host"),
     "connexion impossible (pas d'internet ou site injoignable)"),
    (("video unavailable", "video is unavailable", "has been removed",
      "no longer available", "account associated with this video has been terminated",
      "http error 404", "404: not found", "does not exist"), "vidéo indisponible"),
    (("unsupported url",), "lien non pris en charge"),
]


def expliquer(err, code, a_fichier):
    """Traduit la sortie d'erreur de yt-dlp en raison lisible (en français)."""
    erreurs = [l for l in (err or "").splitlines() if l.startswith("ERROR")]
    bas = "\n".join(erreurs).lower() if erreurs else (err or "").lower()
    for cles, msg in RAISONS:
        if any(c in bas for c in cles):
            return msg
    if erreurs:
        txt = re.sub(r"^ERROR:\s*", "", erreurs[-1]).strip()
        return txt[:140] + ("…" if len(txt) > 140 else "")
    if code in (0, 101) and not a_fichier:
        return "aucun résultat trouvé"
    return f"erreur inconnue (code {code})"


# ------------------------------------------------------- téléchargement

def lancer_texte(cmd, stderr):
    """Lance un programme sans fenêtre ; sa sortie est lue en texte UTF-8 (stdout en tube)."""
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=stderr, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW)


def tuer_arbre(proc):
    """Tue yt-dlp ET ses enfants (ffmpeg, deno…), sinon ils continuent seuls."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        proc.kill()


def nettoyer_restes(dossier, depuis, pochettes=False):
    """Supprime les fichiers temporaires laissés par un téléchargement interrompu
    ou raté (et, après un échec, les pochettes .jpg/.webp qui n'ont pas été intégrées)."""
    for p in Path(dossier).glob("*"):
        n = p.name
        temporaire = (n.endswith((".part", ".ytdl")) or ".part-Frag" in n
                      or ".temp." in n
                      or (pochettes and n.lower().endswith((".jpg", ".jpeg", ".webp", ".png"))))
        try:
            if temporaire and p.is_file() and p.stat().st_mtime >= depuis - 2:
                p.unlink()
        except OSError:
            pass


class Telechargeur:
    """Télécharge une liste élément par élément. Utilisé par la fenêtre et par --test."""

    def __init__(self, outils, dossier, mode, filtres=None, qualite=None):
        self.outils, self.dossier, self.mode, self.filtres = outils, dossier, mode, filtres
        self.qualite = qualite
        self.proc = None
        self.stop = threading.Event()
        self._verrou = threading.Lock()

    def arreter(self):
        with self._verrou:
            self.stop.set()
            if self.proc:
                tuer_arbre(self.proc)

    def telecharger_un(self, element):
        """Renvoie (True, chemin du fichier) ou (False, raison).
        Les 403 de YouTube sont souvent passagers : on réessaie une fois."""
        ok, info = self._essai(element)
        if not ok and info.startswith("accès refusé (403)") and not self.stop.is_set():
            ok, info = self._essai(element)
        return ok, info

    def _essai(self, element):
        cmd = construire_cmd(self.outils, element, self.dossier, self.mode, self.filtres,
                             self.qualite)
        debut = time.time()
        try:
            with self._verrou:
                if self.stop.is_set():
                    return False, "arrêté"
                self.proc = lancer_texte(cmd, subprocess.PIPE)
            out, err = self.proc.communicate()
            code = self.proc.returncode
        except Exception as e:  # yt-dlp introuvable, etc.
            out, err, code = "", f"ERROR: {e}", -1
        finally:
            self.proc = None

        if self.stop.is_set():
            nettoyer_restes(self.dossier, debut)
            return False, "arrêté"
        # avec --no-quiet, stdout contient aussi des messages : on ne garde que
        # les lignes qui sont de vrais fichiers (imprimées par after_move:filepath)
        fichiers = [l.strip() for l in out.splitlines() if l.strip() and os.path.isfile(l.strip())]
        if code in (0, 101) and fichiers:  # 101 = arrêt voulu par --max-downloads
            return True, fichiers[-1]
        nettoyer_restes(self.dossier, debut, pochettes=True)
        # une vraie erreur (403…) passe avant le filtre : avec ytsearch5, des versions
        # écartées puis une version valable qui échoue donnent les deux messages
        if self.filtres and "does not pass filter" in out + err \
                and not any(l.startswith("ERROR") for l in err.splitlines()):
            return False, raison_filtre(self.filtres)
        return False, expliquer(err, code, bool(fichiers))

    def telecharger_tout(self, items, rappel):
        """rappel(type, ...) : ("debut", i, total, nom), ("ok", nom, fichier),
        ("echec", nom, raison), ("arret", nom), ("progres", i).
        Renvoie (reussis, echecs, traites)."""
        echecs, reussis, traites = [], 0, 0
        total = len(items)
        for i, el in enumerate(items, 1):
            if self.stop.is_set():
                break
            rappel("debut", i, total, el.nom)
            ok, info = self.telecharger_un(el)
            if self.stop.is_set():
                rappel("arret", el.nom)
                break
            traites += 1
            if ok:
                reussis += 1
                rappel("ok", el.nom, info)
            else:
                echecs.append((el.nom, info))
                rappel("echec", el.nom, info)
            rappel("progres", i)
        return reussis, echecs, traites


def ecrire_echecs(dossier, echecs):
    """Écrit echecs_AAAA-MM-JJ_HHhMM.txt (titre + raison). Renvoie le chemin ou None."""
    horodatage = datetime.datetime.now().strftime("%Y-%m-%d_%Hh%M")
    chemin = os.path.join(dossier, f"echecs_{horodatage}.txt")
    try:
        with open(chemin, "w", encoding="utf-8") as f:
            for nom, raison in echecs:
                f.write(f"{nom}    # {raison}\n")
        return chemin
    except OSError:
        return None


# ------------------------------------------ lecture d'une capture (Gemini)

ENV = os.path.join(APP_DIR, ".env")
# vérifié sur ai.google.dev/gemini-api/docs/models (10/2026) : Flash stable, accepte les images
GEMINI_MODELE_DEFAUT = "gemini-3.8-flash"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
GEMINI_PROMPT = (
    "Cette image montre une liste de morceaux de musique ou de vidéos (playlist, "
    "capture d'écran d'une appli, tracklist…). Liste chaque morceau ou vidéo visible "
    "sous la forme « Artiste - Titre », une entrée par élément, dans l'ordre de l'image. "
    "Ignore tout ce qui n'est pas un morceau : boutons, menus, durées, publicités, "
    "noms de playlist, nombres d'écoutes. Si l'artiste n'est pas visible, donne "
    "seulement le titre. N'invente rien et ne complète pas les titres coupés : "
    "recopie-les tels qu'ils apparaissent, sans les traduire. Réponds uniquement par "
    "un tableau JSON de chaînes. Si aucun morceau n'est visible, réponds []."
)
AIDE_CLE = (
    "Pour lire une capture d'écran, il faut une clé API Gemini (gratuite) :\n\n"
    "1. Va sur https://aistudio.google.com/apikey et clique sur « Create API key ».\n"
    "2. Dans le dossier du logiciel :\n   {dossier}\n"
    "   crée un fichier nommé .env (tu peux copier .env.example) contenant la ligne :\n"
    "   GEMINI_API_KEY=ta_clé\n"
    "3. Relance la lecture de l'image."
)
IMAGE_MAX = 15 * 1024 * 1024  # la requête entière doit rester sous 20 Mo
GEMINI_ESSAIS = 3  # tentatives en cas d'erreur 5xx (service surchargé)
PILLOW = importlib.util.find_spec("PIL") is not None


class ErreurGemini(Exception):
    pass


def lire_env(chemin=None):
    """Mini-parseur .env : lignes CLE=valeur, # et lignes vides ignorés,
    guillemets autour de la valeur retirés."""
    vals = {}
    try:
        with open(chemin or ENV, encoding="utf-8-sig") as f:
            for l in f:
                l = l.strip()
                if not l or l.startswith("#") or "=" not in l:
                    continue
                k, v = l.split("=", 1)
                k, v = re.sub(r"^export\s+", "", k.strip()), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                if k:
                    vals[k] = v
    except OSError:
        pass
    return vals


def memoriser_cle(cle):
    """Écrit (ou remplace) GEMINI_API_KEY dans .env sans toucher aux autres lignes."""
    lignes = []
    try:
        with open(ENV, encoding="utf-8-sig") as f:
            lignes = [l.rstrip("\n") for l in f
                      if not re.match(r"\s*(?:export\s+)?GEMINI_API_KEY\s*=", l)]
    except OSError:
        pass
    lignes.append(f"GEMINI_API_KEY={cle}")
    with open(ENV, "w", encoding="utf-8") as f:
        f.write("\n".join(lignes) + "\n")


def _reglage_gemini(nom, defaut=None):
    """La variable d'environnement a priorité sur le fichier .env."""
    for v in (os.environ.get(nom), lire_env().get(nom)):
        if v and v.strip():
            return v.strip()
    return defaut


def cle_gemini():
    return _reglage_gemini("GEMINI_API_KEY")


def modele_gemini():
    return _reglage_gemini("GEMINI_MODEL", GEMINI_MODELE_DEFAUT)


def type_image(donnees):
    if donnees.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if donnees.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if donnees[:4] == b"RIFF" and donnees[8:12] == b"WEBP":
        return "image/webp"
    return None


def verifier_image(donnees):
    """Renvoie (octets, type MIME) ou lève ErreurGemini."""
    mime = type_image(donnees)
    if not mime:
        raise ErreurGemini("image illisible (formats acceptés : PNG, JPG, WEBP)")
    if len(donnees) > IMAGE_MAX:
        raise ErreurGemini("image trop lourde (15 Mo maximum)")
    return donnees, mime


def lire_image(chemin):
    try:
        with open(chemin, "rb") as f:
            return verifier_image(f.read())
    except OSError as e:
        raise ErreurGemini(f"impossible d'ouvrir l'image : {e.strerror or e}")


def image_presse_papiers():
    """Image du presse-papiers via Pillow (ImportError si Pillow est absent)."""
    from PIL import ImageGrab
    contenu = ImageGrab.grabclipboard()
    if isinstance(contenu, list):  # fichier(s) copié(s) dans l'Explorateur
        images = [p for p in contenu if p.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))]
        if images:
            return lire_image(images[0])
        contenu = None
    if contenu is None:
        raise ErreurGemini("le presse-papiers ne contient pas d'image "
                           "(fais une capture avec Win+Maj+S puis réessaie)")
    if contenu.mode not in ("RGB", "RGBA", "L"):
        contenu = contenu.convert("RGB")
    tampon = io.BytesIO()
    contenu.save(tampon, "PNG")
    return verifier_image(tampon.getvalue())


def erreur_http(code, corps):
    """Traduit une erreur HTTP de l'API Gemini en français (sans jamais citer la clé)."""
    try:
        err = json.loads(corps).get("error") or {}
    except (ValueError, AttributeError):
        err = {}
    msg = str(err.get("message", ""))
    bas = " ".join((str(err.get("status", "")), msg,
                    json.dumps(err.get("details", [])))).lower()
    if code in (401, 403) or "api_key_invalid" in bas or "api key not valid" in bas \
            or "api key expired" in bas:
        return "clé API invalide ou refusée — vérifie GEMINI_API_KEY dans le fichier .env"
    if code == 429 or "resource_exhausted" in bas:
        return "quota Gemini dépassé (429) — attends un peu ou vérifie ton forfait"
    if code == 404:
        return "modèle introuvable (404) — vérifie GEMINI_MODEL dans le fichier .env"
    if code == 400 and any(m in bas for m in ("image", "inline_data", "mime")):
        return "image illisible pour Gemini"
    if code >= 500:
        return f"service Gemini indisponible ({code}) — réessaie plus tard"
    return f"erreur Gemini {code}" + (f" : {msg[:140]}" if msg else "")


def analyser_reponse(data):
    """Extrait la liste de titres d'une réponse generateContent
    (JSON propre, JSON dans un bloc ```json, ou texte brut une entrée par ligne)."""
    blocage = (data.get("promptFeedback") or {}).get("blockReason")
    if blocage:
        raise ErreurGemini(f"aucune réponse exploitable (image refusée par Gemini : {blocage})")
    cands = data.get("candidates") or []
    parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
    texte = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
    if not texte:
        fin = cands[0].get("finishReason") if cands else None
        raise ErreurGemini("aucune réponse exploitable de Gemini"
                           + (f" ({fin})" if fin and fin != "STOP" else ""))
    texte = re.sub(r"^```(?:json)?\s*|\s*```$", "", texte)
    try:
        valeur = json.loads(texte)
    except ValueError:
        valeur = texte.splitlines()
    if isinstance(valeur, dict):
        valeur = next((v for v in valeur.values() if isinstance(v, list)), [])
    if not isinstance(valeur, list):
        valeur = [valeur]
    titres = []
    for v in valeur:
        if isinstance(v, dict):  # {"artist": …, "title": …} au cas où
            a = v.get("artist") or v.get("artiste") or ""
            t = v.get("title") or v.get("titre") or ""
            v = f"{a} - {t}" if a and t else (t or a)
        if isinstance(v, (str, int, float)) and str(v).strip():
            titres.append(" ".join(str(v).split()))
    if not titres:
        raise ErreurGemini("aucun titre trouvé dans l'image")
    return titres


def appeler_gemini(corps, cle, modele, delai=90):
    """Envoie une requête generateContent et renvoie la réponse JSON.
    Toute erreur devient une ErreurGemini en français (jamais la clé dedans)."""
    # la clé passe dans un en-tête, jamais dans l'URL (qui peut apparaître dans une erreur)
    donnees = json.dumps(corps).encode("utf-8")
    for essai in range(GEMINI_ESSAIS):
        req = urllib.request.Request(
            GEMINI_URL.format(urllib.parse.quote(modele)), data=donnees, method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": cle})
        try:
            with urllib.request.urlopen(req, timeout=delai) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # 500/502/503/504 : Gemini surchargé, ça passe souvent à la deuxième tentative
            if e.code in (500, 502, 503, 504) and essai < GEMINI_ESSAIS - 1:
                time.sleep(2 * (essai + 1))
                continue
            raise ErreurGemini(erreur_http(e.code, e.read().decode("utf-8", "replace")))
        except urllib.error.URLError as e:
            if isinstance(e.reason, (socket.timeout, TimeoutError)):
                raise ErreurGemini("Gemini met trop de temps à répondre — réessaie")
            raise ErreurGemini("pas de connexion internet (impossible de joindre Gemini)")
        except (socket.timeout, TimeoutError):
            raise ErreurGemini("Gemini met trop de temps à répondre — réessaie")
        except ValueError:
            raise ErreurGemini("aucune réponse exploitable de Gemini (réponse illisible)")


def lire_titres(donnees, mime, cle, modele, delai=90):
    """Envoie l'image à Gemini et renvoie la liste « Artiste - Titre »."""
    return analyser_reponse(appeler_gemini({
        "contents": [{"parts": [
            {"inline_data": {"mime_type": mime,
                             "data": base64.b64encode(donnees).decode("ascii")}},
            {"text": GEMINI_PROMPT},
        ]}],
        "generation_config": {
            "response_mime_type": "application/json",
            "response_schema": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
    }, cle, modele, delai))


def tester_gemini(cle, modele, delai=30):
    """Vérifie la clé ET le modèle avec une toute petite requête sans image.
    Rien si tout va bien, ErreurGemini sinon."""
    appeler_gemini({"contents": [{"parts": [{"text": "Réponds seulement : OK"}]}]},
                   cle, modele, delai)


def fusionner_liste(existant, titres, ajouter):
    """Texte de la zone après lecture d'une image. Renvoie (texte, nb ajoutés, nb doublons)."""
    nouveaux = preparer("\n".join(titres))
    existant = existant.rstrip()
    if not (ajouter and existant):
        return "\n".join(e.nom for e in nouveaux), len(nouveaux), 0
    deja = {cle_doublon(e.nom) for e in preparer(existant)}
    garder = [e for e in nouveaux if cle_doublon(e.nom) not in deja]
    texte = existant + ("\n" + "\n".join(e.nom for e in garder) if garder else "")
    return texte, len(garder), len(nouveaux) - len(garder)


# ------------------------------------------------------ serveur du téléphone

def filtres_depuis_cfg(cfg, mode):
    """Les filtres réglés dans ⚙ Paramètres, lus dans la config : le serveur les
    demande depuis ses propres threads, où tkinter ne doit jamais être touché."""
    try:
        mx = mn = 0
        if cfg.get("filtres_duree", True):
            mx = int(cfg.get(f"duree_{mode}", DUREE_DEFAUT[mode]))
            mn = int(cfg.get("duree_min", DUREE_MIN))
        return creer_filtres(mx, mn, bool(cfg.get("eviter", True)),
                             bool(cfg.get("liens_aussi", False)))
    except (TypeError, ValueError):
        return creer_filtres(DUREE_DEFAUT[mode], DUREE_MIN, True, False)


class HoteWeb:
    """Ce que le serveur du téléphone demande à l'appli (voir serveur.py). Appelé
    depuis les threads du serveur : il ne lit que des dictionnaires et des callbacks."""

    def __init__(self, cfg, outils, journal, reserver, liberer):
        self.cfg, self.outils = cfg, outils
        self.journal, self.reserver, self.liberer = journal, reserver, liberer

    def filtres(self, mode):
        return filtres_depuis_cfg(self.cfg, mode)


def qr_disponible():
    """Le QR code est dessiné par segno (pur Python, pip install segno)."""
    importlib.invalidate_caches()
    return importlib.util.find_spec("segno") is not None


def matrice_qr(texte):
    """Modules du QR code : liste de lignes de 0/1 (sans la marge blanche)."""
    import segno
    return [list(ligne) for ligne in segno.make(texte, error="m", micro=False).matrix]


# ------------------------------------------------------ mode ligne de commande

def _sortie_utf8():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def main_test(args):
    _sortie_utf8()
    mode = "video" if "--mp4" in args else "audio"
    valeurs = {"--duree": DUREE_DEFAUT[mode], "--duree-min": DUREE_MIN}
    for opt in valeurs:
        if opt in args:
            i = args.index(opt)
            try:
                valeurs[opt] = int(args[i + 1])
            except (IndexError, ValueError):
                print(f"{opt} attend un nombre")
                return 2
            del args[i:i + 2]
    qualite = None
    if "--qualite" in args:
        i = args.index("--qualite")
        qualite = args[i + 1] if i + 1 < len(args) else ""
        if qualite not in QUALITES + tuple(QUALITES_AUDIO):
            print(f"--qualite attend {', '.join(QUALITES + tuple(QUALITES_AUDIO))}")
            return 2
        del args[i:i + 2]
    drapeaux = {"--mp4", "--sans-filtre", "--sans-duree", "--sans-exclusions",
                "--liens-aussi", "--commandes"}
    sans_duree = "--sans-filtre" in args or "--sans-duree" in args
    filtres = creer_filtres(
        0 if sans_duree else valeurs["--duree"], 0 if sans_duree else valeurs["--duree-min"],
        "--sans-filtre" not in args and "--sans-exclusions" not in args,
        "--liens-aussi" in args)
    commandes = "--commandes" in args
    args = [a for a in args if a not in drapeaux]
    if len(args) != 2:
        print("Usage : python telechargeur.pyw --test liste.txt dossier [--mp4] [--duree N]"
              " [--duree-min S] [--sans-duree] [--sans-exclusions] [--sans-filtre]"
              " [--liens-aussi] [--commandes]")
        return 2
    liste, dossier = args
    dossier = os.path.abspath(dossier)
    with open(liste, encoding="utf-8-sig") as f:
        items = preparer(f.read())

    cfg = charger_config()
    outils = trouver_outils(cfg)
    if commandes:  # rien n'est téléchargé : on montre ce qui serait lancé
        outils = {k: v or OUTILS[k] for k, v in outils.items()}
        print(f"— {decrire_filtres(filtres)} —")
        for el in items:
            print(subprocess.list2cmdline(construire_cmd(outils, el, dossier, mode, filtres,
                                                         qualite)))
        return 0
    for cle, p in outils.items():
        print(f"{OUTILS[cle]} : {p or 'INTROUVABLE'}")
    if not outils["ytdlp"]:
        return 2
    os.makedirs(dossier, exist_ok=True)
    print(f"— {len(items)} élément(s) en {'MP3' if mode == 'audio' else 'MP4'} → {dossier} —")
    print(f"— {decrire_filtres(filtres)} —")

    def rappel(t, *a):
        if t == "debut":
            print(f"[{a[0]} / {a[1]}] {a[2]}", flush=True)
        elif t == "ok":
            print(f"   OK    → {os.path.basename(a[1])}", flush=True)
        elif t == "echec":
            print(f"   ÉCHEC — {a[1]}", flush=True)
        elif t == "arret":
            print(f"   Arrêté pendant : {a[0]}", flush=True)

    t = Telechargeur(outils, dossier, mode, filtres, qualite)
    try:
        reussis, echecs, _ = t.telecharger_tout(items, rappel)
    except KeyboardInterrupt:
        t.arreter()
        return 130
    print(f"— Fini : {reussis}/{len(items)} réussi(s) —")
    if echecs:
        print(f"Échecs écrits dans : {ecrire_echecs(dossier, echecs)}")
        for nom, raison in echecs:
            print(f"  ✘ {nom} — {raison}")
    return 0 if not echecs else 1


def _cle_et_modele():
    """(clé, modèle) Gemini, ou None après avoir affiché l'aide si la clé manque."""
    cle = cle_gemini()
    if not cle:
        print(AIDE_CLE.format(dossier=APP_DIR))
        return None
    return cle, modele_gemini()


def main_image(args):
    _sortie_utf8()
    if len(args) != 1:
        print("Usage : python telechargeur.pyw --image capture.png")
        return 2
    reglages = _cle_et_modele()
    if not reglages:
        return 2
    cle, modele = reglages
    print(f"Lecture de l'image avec {modele}…", flush=True)
    try:
        titres = lire_titres(*lire_image(args[0]), cle, modele)
    except ErreurGemini as e:
        print(f"ÉCHEC — {e}")
        return 1
    for el in preparer("\n".join(titres)):
        print(el.nom)
    return 0


def main_gemini():
    _sortie_utf8()
    reglages = _cle_et_modele()
    if not reglages:
        return 2
    cle, modele = reglages
    print(f"Test de la clé avec {modele}…", flush=True)
    try:
        tester_gemini(cle, modele)
    except ErreurGemini as e:
        print(f"ÉCHEC — {e}")
        return 1
    print("OK — la clé et le modèle fonctionnent.")
    return 0


def main_serveur(args):
    """Le serveur du téléphone sans fenêtre : affiche le lien (et le QR code si
    segno est installé) puis attend. --local : n'écoute que cet ordinateur (tests)."""
    _sortie_utf8()
    port = serveur.PORT_DEFAUT
    if "--port" in args:
        i = args.index("--port")
        try:
            port = int(args[i + 1])
        except (IndexError, ValueError):
            print("--port attend un nombre")
            return 2
    cfg = charger_config()
    outils = trouver_outils(cfg)
    verrou = threading.Lock()
    hote = HoteWeb(cfg, outils, lambda texte, tag="info": print(texte, flush=True),
                   lambda: verrou.acquire(blocking=False), verrou.release)
    srv = serveur.ServeurWeb(sys.modules[__name__], hote, port,
                             "127.0.0.1" if "--local" in args else "0.0.0.0")
    try:
        lien = srv.demarrer()
    except OSError as e:
        print(f"Impossible de démarrer le serveur : {e}")
        return 1
    print("Serveur allumé. Ouvre ce lien sur le téléphone (même Wi-Fi) :")
    print(lien, flush=True)
    distant = srv.lien_distant()
    if distant:
        print(f"Hors de la maison (Tailscale) : {distant}", flush=True)
    if qr_disponible():
        import segno
        segno.make(lien, error="m", micro=False).terminal(compact=True)
    else:
        print("(pour afficher le QR code ici : pip install segno)")
    print("Ctrl+C pour éteindre.", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        srv.arreter()
    print("Serveur éteint.")
    return 0


# --------------------------------------------------------------- thèmes

# Toutes les couleurs de l'interface (habillage « Hi-fi 1976 »). ok / err / info
# gardent un contraste d'au moins 4,5:1 sur « champ » (fond du journal) dans les
# deux thèmes. Changer fg, sur_accent ou info demande de refaire les pictogrammes
# de habillage.py (ils ont la couleur du texte).
THEMES = {
    "clair": dict(nom="clair", bg="#eadcbc", fg="#3a281a", champ="#fbf6e8", bouton="#f6ecd4",
                  survol="#fdf6e4", bord="#c3a87a", ombre="#a88a58", sel="#f2cf9e",
                  accent="#b0450e", accent_survol="#9a3a09", sur_accent="#fff8ea",
                  ok="#476b14", err="#a8271a", info="#6b543c", bandeau="#6b4426"),
    "sombre": dict(nom="sombre", bg="#211812", fg="#f3e6cc", champ="#2a1f18", bouton="#43322a",
                   survol="#54402f", bord="#5a432f", ombre="#100a07", sel="#6b4426",
                   accent="#f08a24", accent_survol="#ffa04a", sur_accent="#22140a",
                   ok="#a9cf6a", err="#ff8a70", info="#bba98a", bandeau="#4a2f1d"),
}
CHOIX_THEME = (("clair", "Clair"), ("sombre", "Sombre"), ("systeme", "Système"))
QR_TAILLE = 300                    # côté du QR code dessiné (pixels)
VERT_ON, VERT_ON_SURVOL = "#1a7f37", "#16692e"   # bouton Serveur allumé (texte blanc, ≥ 5:1)
POLICE_TOUCHE = ("Bahnschrift", 9, "bold")
RAIES = ("#e9a825", "#e8741c", "#c2452d")        # moutarde, orange, rouille
BANDEAU_HAUTEUR = 114
HAUTEUR_AVEC_BANDEAU = 700         # fenêtre plus basse : le bandeau cède sa place à la liste


def systeme_sombre():
    """True si Windows est réglé en mode sombre pour les applications."""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def barre_titre_sombre(fenetre, actif):
    """Barre de titre Windows sombre (DWMWA_USE_IMMERSIVE_DARK_MODE : 20 depuis
    Windows 10 20H1, 19 avant). Ne plante jamais : sans effet si non pris en charge."""
    if os.name != "nt":
        return
    try:
        import ctypes
        fenetre.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(fenetre.winfo_id()) or fenetre.winfo_id()
        v = ctypes.c_int(1 if actif else 0)
        for attribut in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribut, ctypes.byref(v), ctypes.sizeof(v)) == 0:
                break
        # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED : redessine tout de suite
        ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x27)
    except Exception:
        pass


def melange(a, b, part):
    """Couleur entre a (part = 0) et b (part = 1)."""
    return "#" + "".join(f"{round(int(a[i:i + 2], 16) * (1 - part) + int(b[i:i + 2], 16) * part):02x}"
                         for i in (1, 3, 5))


def image_touche(fond, bord, ombre, enfonce=0):
    """Touche de magnétophone (16 x 20, coins arrondis, tranche sombre en bas),
    étirée ensuite à la taille du bouton. enfonce : pixels dont elle descend."""
    largeur, hauteur, tranche = 16, 20, 5
    img = tk.PhotoImage(width=largeur, height=hauteur)

    def rect(couleur, haut, bas):
        for y in range(haut, bas):
            d = min(y - haut, bas - 1 - y)
            retrait = 2 if d == 0 else 1 if d == 1 else 0
            img.put(couleur, to=(retrait, y, largeur - retrait, y + 1))

    face = hauteur - tranche + enfonce
    rect(ombre, enfonce, hauteur)
    rect(bord, enfonce, face)
    img.put(fond, to=(1, enfonce + 1, largeur - 1, face - 1))
    return img


def creer_touches(style, p, images):
    """Les dessins des boutons d'un thème (une seule fois par thème : ttk ne
    permet pas de redéfinir un élément). images garde les dessins en mémoire."""
    n = p["nom"]
    if f"{n}.touche" in style.element_names():
        return

    def dessin(fond, bord=None, ombre=p["ombre"], enfonce=0):
        img = image_touche(fond, bord or fond, ombre, enfonce)
        images.append(img)
        return img

    repos = dessin(p["bouton"], p["bord"])
    survol = dessin(p["survol"], p["bord"])
    appui = dessin(p["survol"], p["bord"], enfonce=3)
    eteint = dessin(*(melange(p[c], p["bg"], 0.55) for c in ("bouton", "bord", "ombre")))
    orange = dessin(p["accent"])
    orange_survol = dessin(p["accent_survol"])
    options = dict(border=(5, 7, 5, 9), padding=0, sticky="nsew")
    style.element_create(f"{n}.touche", "image", repos, ("disabled", eteint),
                         ("pressed", appui), ("active", survol), **options)
    style.element_create(f"{n}.principale", "image", orange, ("disabled", eteint),
                         ("pressed", dessin(p["accent_survol"], enfonce=3)),
                         ("active", orange_survol), **options)
    style.element_create(f"{n}.mode", "image", repos, ("selected", orange),
                         ("pressed", appui), ("active", survol), **options)
    style.element_create(f"{n}.serveur", "image", repos,
                         ("selected", "active", dessin(VERT_ON_SURVOL)),
                         ("selected", dessin(VERT_ON)),
                         ("pressed", appui), ("active", survol), **options)


def disposer_touches(style, p):
    """Boutons : le dessin de la touche, puis le contenu (texte et pictogramme)."""
    for nom_style, element, marge, police in (
            ("TButton", "touche", (9, 6, 9, 10), POLICE_TOUCHE),
            ("Principal.TButton", "principale", (12, 6, 12, 10), POLICE_TOUCHE),
            ("Mode.Toolbutton", "mode", (16, 8, 16, 12), ("Bahnschrift", 11, "bold")),
            ("Serveur.Toolbutton", "serveur", (10, 6, 10, 10), POLICE_TOUCHE)):
        style.layout(nom_style, [(f"{p['nom']}.{element}", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"})]})]})])
        style.configure(nom_style, padding=marge, font=police, width=0, anchor="center",
                        background=p["bg"], foreground=p["fg"])
        # le fond reste celui de la fenêtre : c'est lui qu'on voit dans les coins
        style.map(nom_style, background=[("disabled", p["bg"]), ("pressed", p["bg"]),
                                         ("active", p["bg"])])
    style.map("TButton", foreground=[("disabled", p["info"])])
    style.configure("Principal.TButton", foreground=p["sur_accent"])
    style.map("Principal.TButton", foreground=[("disabled", p["info"])])
    style.map("Mode.Toolbutton", foreground=[("selected", p["sur_accent"])])
    style.map("Serveur.Toolbutton", foreground=[("selected", "#ffffff")])


def appliquer_style(p, images):
    """Configure tous les widgets ttk avec la palette p (thème « clam » dans les
    deux cas, le seul qui accepte toutes les couleurs)."""
    style = ttk.Style()
    style.theme_use("clam")
    style.configure(".", background=p["bg"], foreground=p["fg"], fieldbackground=p["champ"],
                    bordercolor=p["bord"], darkcolor=p["bg"], lightcolor=p["bg"],
                    troughcolor=p["champ"], selectbackground=p["sel"],
                    selectforeground=p["fg"], insertcolor=p["fg"], arrowcolor=p["fg"],
                    focuscolor=p["accent"])
    style.map(".", foreground=[("disabled", p["info"])])
    creer_touches(style, p, images)
    disposer_touches(style, p)
    for w in ("TCheckbutton", "TRadiobutton"):
        style.configure(w, indicatorforeground=p["sur_accent"], upperbordercolor=p["bord"],
                        lowerbordercolor=p["bord"])
        style.map(w, background=[("active", p["bg"])],
                  foreground=[("disabled", p["info"])],
                  indicatorbackground=[("disabled", p["bg"]), ("selected", p["accent"]),
                                       ("!selected", p["champ"])])
    for w in ("TEntry", "TSpinbox"):
        style.configure(w, fieldbackground=p["champ"], foreground=p["fg"],
                        background=p["bouton"], insertcolor=p["fg"], padding=(6, 4))
        style.map(w, fieldbackground=[("disabled", p["bg"])],
                  foreground=[("disabled", p["info"])],
                  bordercolor=[("focus", p["accent"])])
    style.configure("Horizontal.TProgressbar", background=p["accent"], troughcolor=p["champ"],
                    bordercolor=p["bord"], lightcolor=p["accent"], darkcolor=p["accent"],
                    thickness=9)
    style.configure("TScrollbar", background=p["bouton"], troughcolor=p["champ"],
                    bordercolor=p["bord"], arrowcolor=p["fg"])
    style.map("TScrollbar", background=[("active", p["bord"])])
    style.configure("TLabelframe", bordercolor=p["bord"])
    style.configure("TLabelframe.Label", foreground=p["fg"])
    style.configure("Info.TLabel", foreground=p["info"])
    style.configure("Titre.TLabel", font=("Bahnschrift", 13, "bold"))


def zone_texte(parent, **options):
    """Zone de texte + barre de défilement ttk (celle de ScrolledText est native
    sous Windows et reste blanche en thème sombre). Renvoie (cadre, texte)."""
    cadre = ttk.Frame(parent)
    texte = tk.Text(cadre, relief="flat", bd=1, **options)
    barre = ttk.Scrollbar(cadre, orient="vertical", command=texte.yview)
    texte.configure(yscrollcommand=barre.set)
    barre.pack(side="right", fill="y")
    texte.pack(side="left", fill="both", expand=True)
    return cadre, texte


# --------------------------------------------------------------- appli

class App:
    def __init__(self, root):
        self.root = root
        self.cfg = charger_config()
        self.q = queue.Queue()
        self.tache = None
        self.en_cours = False
        self.echecs = []
        self.f_param = None
        self.fenetres = []            # fenêtres secondaires à thémer (Paramètres, dialogues)
        self.w_duree = []             # widgets de durée de la fenêtre Paramètres
        self.c_liens = None
        self.sombre = None            # thème réellement affiché
        self.serveur = None           # serveur.ServeurWeb tant que le serveur du téléphone est ON
        self.f_qr = self.canvas_qr = self.var_lien = self.l_appareils = None
        self.zone_install = self.b_install = None
        self._id_serveur = None       # after() qui rafraîchit l'état du serveur
        self.activite = threading.Lock()   # un seul téléchargement à la fois (fenêtre ou téléphone)
        self.web_actif = False        # un téléchargement lancé depuis le téléphone est en cours
        self.hote = HoteWeb(self.cfg, lambda: self.outils, self._journal_web,
                            self._reserver_web, self._liberer_web)
        self._migrer_config()
        self._images = {}             # dessins chargés (tkinter les efface sinon)
        self._touches = []            # dessins des boutons

        root.iconphoto(True, *(self._image(f"icone{t}", getattr(habillage, f"ICONE_{t}"))
                               for t in (64, 48, 32, 16)))
        root.title("Téléchargeur de listes (yt-dlp)")
        root.geometry("920x760")
        root.minsize(760, 600)
        root.protocol("WM_DELETE_WINDOW", self._fermer)

        self._creer_variables()
        self._construire_ui()
        self._appliquer_theme()
        self._maj_resume()
        self.outils = trouver_outils(self.cfg)
        sauver_config(self.cfg)
        self._afficher_outils()
        if not PILLOW:
            self._log("ℹ Pour coller une capture depuis le presse-papiers, "
                      "installe Pillow : pip install pillow")
        self.root.after(100, self._pomper)
        self.root.after(3000, self._surveiller_systeme)

    # ---------- configuration
    def _migrer_config(self):
        """Reprend les réglages des versions précédentes (theme_sombre, filtres_actifs,
        eviter_audio / eviter_video) sous les nouvelles clés."""
        c = self.cfg
        if "theme" not in c:
            c["theme"] = "sombre" if c.get("theme_sombre") else "systeme"
        anciens_actifs = c.get("filtres_actifs", True)
        if "filtres_duree" not in c:
            c["filtres_duree"] = anciens_actifs
        if "eviter" not in c:
            c["eviter"] = bool(anciens_actifs and c.get("eviter_audio", True))
        for k in ("theme_sombre", "filtres_actifs", "eviter_audio", "eviter_video"):
            c.pop(k, None)

    def _creer_variables(self):
        c = self.cfg
        self.mode = tk.StringVar(value=c.get("mode", "audio"))
        self.theme = tk.StringVar(value=c.get("theme", "systeme"))
        self.f_duree = tk.BooleanVar(value=c.get("filtres_duree", True))
        self.eviter = tk.BooleanVar(value=c.get("eviter", True))
        self.liens = tk.BooleanVar(value=c.get("liens_aussi", False))
        self.duree_max = {m: tk.StringVar(value=str(c.get(f"duree_{m}", DUREE_DEFAUT[m])))
                          for m in ("audio", "video")}
        self.duree_min = tk.StringVar(value=str(c.get("duree_min", DUREE_MIN)))
        self.resume = tk.StringVar()
        self.gemini_etat = tk.StringVar()
        for v in (self.f_duree, self.eviter, self.liens, self.duree_min,
                  *self.duree_max.values()):
            v.trace_add("write", lambda *a: self._sauver_filtres())

    # ---------- habillage
    def _image(self, nom, donnees):
        if nom not in self._images:
            self._images[nom] = tk.PhotoImage(master=self.root, data=donnees)
        return self._images[nom]

    def _picto(self, nom, couleur):
        cle = f"{nom}_{couleur[1:]}"
        return self._image(cle, habillage.PICTOS[cle])

    def _dessiner_bandeau(self, evenement=None):
        """La cassette, le nom et les trois raies, à la largeur de la fenêtre."""
        c = self.bandeau
        largeur, hauteur = c.winfo_width(), BANDEAU_HAUTEUR
        c.delete("all")
        if largeur < 100:
            return

        def arrondi(marge, rayon, couleur):
            g, h, d, b = marge, marge, largeur - marge, hauteur - marge
            c.create_polygon(g + rayon, h, d - rayon, h, d - 3, h + 3, d, h + rayon,
                             d, b - rayon, d - 3, b - 3, d - rayon, b, g + rayon, b,
                             g + 3, b - 3, g, b - rayon, g, h + rayon, g + 3, h + 3,
                             fill=couleur, outline="")

        arrondi(0, 10, "#1c110a")
        arrondi(3, 8, self.p["bandeau"])
        c.create_image(16, hauteur // 2, anchor="w",
                       image=self._image("bandeau", habillage.BANDEAU_PC))
        debut = 16 + habillage.K7_LARGEUR + 16
        for i, couleur in enumerate(RAIES):
            c.create_rectangle(debut, 76 + 7 * i, largeur - 18, 83 + 7 * i, fill=couleur, outline="")

    def _adapter_bandeau(self, evenement):
        """Sur une fenêtre basse, le bandeau s'efface pour laisser la place."""
        if evenement.widget is not self.root:
            return
        voulu = evenement.height >= HAUTEUR_AVEC_BANDEAU
        if voulu and not self.bandeau.winfo_manager():
            self.bandeau.pack(fill="x", padx=10, pady=(10, 0), before=self.haut)
        elif not voulu and self.bandeau.winfo_manager():
            self.bandeau.pack_forget()

    # ---------- interface
    def _construire_ui(self):
        pad = {"padx": 10, "pady": 4}

        self.bandeau = tk.Canvas(self.root, height=BANDEAU_HAUTEUR, width=1,
                                 highlightthickness=0, bd=0)
        self.bandeau.pack(fill="x", padx=10, pady=(10, 0))
        self.bandeau.bind("<Configure>", self._dessiner_bandeau)

        haut = self.haut = ttk.Frame(self.root)
        haut.pack(fill="x", padx=10, pady=(10, 6))
        self.b_modes = []
        for val, txt, picto in (("audio", " Musique (MP3)", "note"),
                                ("video", " Vidéo (MP4)", "film")):
            b = ttk.Radiobutton(haut, text=txt, variable=self.mode, value=val,
                                style="Mode.Toolbutton", compound="left", cursor="hand2",
                                command=self._changer_mode)
            b.pack(side="left", padx=(0, 8))
            self.b_modes.append((b, picto))
        self.b_param = ttk.Button(haut, text=" Paramètres", compound="left",
                                  command=self._parametres)
        self.b_param.pack(side="right")
        self.var_serveur = tk.BooleanVar(value=False)
        self.b_serveur = ttk.Checkbutton(haut, text=" Serveur : OFF", variable=self.var_serveur,
                                         style="Serveur.Toolbutton", compound="left",
                                         cursor="hand2", command=self._basculer_serveur)
        self.b_serveur.pack(side="right", padx=(0, 8))
        self.b_qr = ttk.Button(haut, text="QR code", command=self._fenetre_qr, state="disabled")
        self.b_qr.pack(side="right", padx=(0, 8))

        ttk.Label(
            self.root,
            text="Ta liste — une ligne par musique/vidéo : « Artiste - Titre » ou un lien",
        ).pack(anchor="w", padx=10, pady=(4, 2))
        cadre, self.zone = zone_texte(self.root, height=8, wrap="word",
                                      font=("Segoe UI", 10), undo=True, padx=8, pady=6)
        cadre.pack(fill="both", expand=True, padx=10)

        fil = ttk.Frame(self.root)
        fil.pack(fill="x", **pad)
        self.l_resume = ttk.Label(fil, textvariable=self.resume, style="Info.TLabel")
        self.l_resume.pack(side="left")
        ttk.Label(fil, text="— modifiable dans ⚙ Paramètres",
                  style="Info.TLabel").pack(side="left", padx=(6, 0))

        dos = ttk.Frame(self.root)
        dos.pack(fill="x", **pad)
        ttk.Label(dos, text="Dossier :").pack(side="left")
        self.dossier = tk.StringVar(value=self.cfg.get("dossier", dossier_defaut()))
        ttk.Entry(dos, textvariable=self.dossier).pack(side="left", fill="x",
                                                       expand=True, padx=6)
        ttk.Button(dos, text="Parcourir…", command=self._choisir_dossier).pack(side="left")
        ttk.Button(dos, text="Ouvrir le dossier",
                   command=self._ouvrir_dossier).pack(side="left", padx=(6, 0))

        btns = ttk.Frame(self.root)
        btns.pack(fill="x", **pad)
        self.b_go = ttk.Button(btns, text=" Télécharger", style="Principal.TButton",
                               compound="left", command=self._lancer)
        self.b_go.pack(side="left")
        self.b_img = ttk.Button(btns, text=" Depuis une image", compound="left",
                                command=self._menu_image)
        self.b_img.pack(side="left", padx=(6, 0))
        self.ajouter = tk.BooleanVar(value=self.cfg.get("ajouter_image", True))
        ttk.Checkbutton(btns, text="Ajouter à la liste existante",
                        variable=self.ajouter).pack(side="left", padx=(6, 12))
        self.b_stop = ttk.Button(btns, text="Arrêter", command=self._arreter,
                                 state="disabled")
        self.b_stop.pack(side="left")
        self.b_retry = ttk.Button(btns, text="Remettre les échecs dans la liste",
                                  command=self._reessayer, state="disabled")
        self.b_retry.pack(side="left", padx=6)
        self.b_maj = ttk.Button(btns, text="Mettre à jour yt-dlp", command=self._maj)
        self.b_maj.pack(side="right")

        self.menu_img = tk.Menu(self.root, tearoff=0)
        if PILLOW:
            self.menu_img.add_command(label="Coller l'image du presse-papiers (Win+Maj+S)",
                                      command=self._image_presse_papiers)
        else:
            self.menu_img.add_command(
                label="Coller l'image du presse-papiers — installe Pillow : pip install pillow",
                state="disabled")
        self.menu_img.add_command(label="Choisir un fichier image (png, jpg, webp)…",
                                  command=self._image_fichier)

        defil = ttk.Frame(self.root)       # la bande passe d'une bobine à l'autre
        defil.pack(fill="x", padx=10, pady=(6, 0))
        self.l_bobines = (ttk.Label(defil), ttk.Label(defil))
        self.l_bobines[0].pack(side="left", padx=(0, 6))
        self.l_bobines[1].pack(side="right", padx=(6, 0))
        self.barre = ttk.Progressbar(defil, mode="determinate")
        self.barre.pack(side="left", fill="x", expand=True)
        self.statut = tk.StringVar(value="Prêt.")
        ttk.Label(self.root, textvariable=self.statut).pack(anchor="w", padx=10)

        cadre, self.journal = zone_texte(self.root, height=6, state="disabled",
                                         font=("Consolas", 9), padx=8, pady=4)
        cadre.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.root.bind("<Configure>", self._adapter_bandeau)

    # ---------- thème
    def _theme_sombre(self):
        t = self.theme.get()
        return systeme_sombre() if t == "systeme" else t == "sombre"

    def _changer_theme(self):
        self.cfg["theme"] = self.theme.get()
        sauver_config(self.cfg)
        self._appliquer_theme()

    def _surveiller_systeme(self):
        """En mode Système, suit le basculement clair/sombre de Windows."""
        if self.theme.get() == "systeme" and systeme_sombre() != self.sombre:
            self._appliquer_theme()
        self.root.after(3000, self._surveiller_systeme)

    def _appliquer_theme(self):
        self.sombre = sombre = self._theme_sombre()
        self.p = p = THEMES["sombre" if sombre else "clair"]
        appliquer_style(p, self._touches)

        self.root.configure(bg=p["bg"])
        self.bandeau.configure(bg=p["bg"])
        self._dessiner_bandeau()
        for etiquette, cote in zip(self.l_bobines, "gd"):
            cle = f"{p['nom']}_{cote}"
            etiquette.configure(image=self._image(cle, habillage.BOBINES[cle]))
        for z in (self.zone, self.journal):
            z.configure(bg=p["champ"], fg=p["fg"], insertbackground=p["fg"],
                        selectbackground=p["sel"], selectforeground=p["fg"],
                        highlightthickness=1, highlightbackground=p["bord"],
                        highlightcolor=p["accent"])
        self.journal.tag_config("ok", foreground=p["ok"])
        self.journal.tag_config("err", foreground=p["err"])
        self.journal.tag_config("info", foreground=p["info"])
        fg, sur, info = p["fg"], p["sur_accent"], p["info"]
        for b, nom in self.b_modes:
            b.configure(image=(self._picto(nom, fg), "selected", self._picto(nom, sur)))
        self.b_go.configure(image=(self._picto("down", sur), "disabled",
                                   self._picto("down", info)))
        self.b_img.configure(image=(self._picto("photo", fg), "disabled",
                                    self._picto("photo", info)))
        self.b_param.configure(image=self._picto("gear", fg))
        self.b_serveur.configure(image=(self._picto("phone", fg), "selected",
                                        self._picto("phone", THEMES["clair"]["sur_accent"])))
        self.menu_img.configure(bg=p["champ"], fg=p["fg"], activebackground=p["sel"],
                                activeforeground=p["fg"], disabledforeground=p["info"])
        self._maj_serveur_ui()
        barre_titre_sombre(self.root, sombre)
        self.fenetres = [f for f in self.fenetres if f.winfo_exists()]
        for f in self.fenetres:
            f.configure(bg=p["bg"])
            barre_titre_sombre(f, sombre)

    def _nouvelle_fenetre(self, titre):
        """Fenêtre secondaire au thème courant, centrée sur la fenêtre principale."""
        f = tk.Toplevel(self.root, bg=self.p["bg"])
        f.title(titre)
        f.transient(self.root)
        f.resizable(False, False)
        self.fenetres.append(f)
        return f

    def _afficher(self, f):
        f.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - f.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - f.winfo_reqheight()) // 3
        f.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        # la barre de titre n'existe qu'une fois la fenêtre affichée
        f.wait_visibility()
        barre_titre_sombre(f, self.sombre)

    def _log(self, texte, tag="info"):
        self.journal.config(state="normal")
        self.journal.insert("end", texte + "\n", tag)
        self.journal.see("end")
        self.journal.config(state="disabled")

    def _afficher_outils(self):
        for cle, nom in OUTILS.items():
            p = self.outils[cle]
            if p:
                self._log(f"{nom} : {p}")
            else:
                self._log(f"⚠ {nom} introuvable — on te demandera où il est au lancement.",
                          "err")

    def _demander_outil(self, cle):
        nom = OUTILS[cle]
        p = filedialog.askopenfilename(
            title=f"Où se trouve {nom} ?",
            filetypes=[(nom, f"{nom}*.exe" if os.name == "nt" else f"{nom}*"),
                       ("Tous", "*.*")])
        if p:
            self.outils[cle] = self.cfg[cle] = p
            if cle == "ffmpeg" and not self.outils["ffprobe"]:
                voisin = os.path.join(os.path.dirname(p), os.path.basename(p)
                                      .replace("ffmpeg", "ffprobe"))
                if os.path.isfile(voisin):
                    self.outils["ffprobe"] = self.cfg["ffprobe"] = voisin
            sauver_config(self.cfg)
            self._log(f"{nom} : {p}")
        return bool(p)

    def _choisir_dossier(self):
        d = filedialog.askdirectory(initialdir=self.dossier.get() or str(Path.home()))
        if d:
            self.dossier.set(os.path.normpath(d))

    def _ouvrir_dossier(self):
        d = self.dossier.get().strip()
        if not os.path.isdir(d):
            messagebox.showinfo("Dossier", "Ce dossier n'existe pas encore.")
            return
        if os.name == "nt":
            os.startfile(d)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def _etat_boutons(self, en_cours):
        self.en_cours = en_cours
        occupe = en_cours or self.web_actif    # le téléphone peut aussi télécharger
        self.b_go.config(state="disabled" if occupe else "normal")
        self.b_stop.config(state="normal" if occupe else "disabled")
        self.b_maj.config(state="disabled" if occupe else "normal")
        self.b_img.config(state="disabled" if en_cours else "normal")
        if en_cours:
            self.b_retry.config(state="disabled")

    # ---------- mode et filtres
    def _changer_mode(self):
        self.cfg["mode"] = self.mode.get()
        sauver_config(self.cfg)
        self._maj_resume()

    def _filtres_courants(self):
        """Filtres réglés dans Paramètres pour le mode choisi, None si aucun n'est actif.
        ValueError si une durée n'est pas un nombre valable."""
        mx = mn = 0
        if self.f_duree.get():
            mx = int(self.duree_max[self.mode.get()].get().strip())
            mn = int(self.duree_min.get().strip())
            if not (0 <= mx <= 1440 and 0 <= mn <= 3600):
                raise ValueError
        return creer_filtres(mx, mn, self.eviter.get(), self.liens.get())

    def _sauver_filtres(self):
        """Mémorise chaque réglage dès qu'il change (les durées seulement si valables)."""
        self.cfg.update(filtres_duree=self.f_duree.get(), eviter=self.eviter.get(),
                        liens_aussi=self.liens.get())
        champs = [(f"duree_{m}", v, 1440) for m, v in self.duree_max.items()]
        champs.append(("duree_min", self.duree_min, 3600))
        for cle, var, maxi in champs:
            try:
                n = int(var.get().strip())
            except ValueError:
                continue
            if 0 <= n <= maxi:
                self.cfg[cle] = n
        sauver_config(self.cfg)
        self._maj_resume()

    def _maj_resume(self):
        try:
            texte = decrire_filtres(self._filtres_courants()).capitalize()
        except ValueError:
            texte = "⚠ Durée invalide"
        self.resume.set(texte)
        for w in self.w_duree:
            if w.winfo_exists():
                w.configure(state="normal" if self.f_duree.get() else "disabled")
        if self.c_liens and self.c_liens.winfo_exists():
            actif = self.f_duree.get() or self.eviter.get()
            self.c_liens.configure(state="normal" if actif else "disabled")

    def _parametres(self):
        if self.f_param and self.f_param.winfo_exists():
            self.f_param.lift()
            return
        f = self.f_param = self._nouvelle_fenetre("Paramètres")
        cadre = ttk.Frame(f, padding=18)
        cadre.pack(fill="both", expand=True)
        ttk.Label(cadre, text="Paramètres", style="Titre.TLabel").pack(anchor="w", pady=(0, 10))

        fil = ttk.Labelframe(cadre, text=" Filtres ", padding=(12, 8))
        fil.pack(fill="x")
        ttk.Checkbutton(fil, text="Activer les filtres de durée",
                        variable=self.f_duree).grid(row=0, column=0, columnspan=3, sticky="w")
        self.w_duree = []
        lignes = (("Durée max musique (minutes) :", self.duree_max["audio"], 1440, 5),
                  ("Durée max vidéo (minutes) :", self.duree_max["video"], 1440, 5),
                  ("Durée min (secondes) :", self.duree_min, 3600, 5))
        for i, (txt, var, maxi, pas) in enumerate(lignes, 1):
            l = ttk.Label(fil, text=txt)
            l.grid(row=i, column=0, sticky="w", padx=(24, 8), pady=2)
            s = ttk.Spinbox(fil, from_=0, to=maxi, increment=pas, width=6, textvariable=var)
            s.grid(row=i, column=1, sticky="w", pady=2)
            self.w_duree += [l, s]
        z = ttk.Label(fil, text="0 = pas de limite", style="Info.TLabel")
        z.grid(row=1, column=2, rowspan=3, sticky="w", padx=(10, 0))
        self.w_duree.append(z)
        ttk.Checkbutton(fil, text="Éviter live / remix / cover / karaoké",
                        variable=self.eviter).grid(row=4, column=0, columnspan=3,
                                                   sticky="w", pady=(8, 0))
        self.c_liens = ttk.Checkbutton(fil, text="Appliquer aussi aux liens directs",
                                       variable=self.liens)
        self.c_liens.grid(row=5, column=0, columnspan=3, sticky="w", pady=(2, 0))
        ttk.Label(fil, text="Tout désactivé : premier résultat de la recherche, tel quel.",
                  style="Info.TLabel").grid(row=6, column=0, columnspan=3, sticky="w",
                                            pady=(8, 0))

        gem = ttk.Labelframe(cadre, text=" Gemini (lecture des captures d'écran) ", padding=(12, 8))
        gem.pack(fill="x", pady=(12, 0))
        ttk.Label(gem, textvariable=self.gemini_etat).pack(anchor="w")
        ligne = ttk.Frame(gem)
        ligne.pack(anchor="w", pady=(6, 0))
        ttk.Button(ligne, text="Coller / changer la clé…",
                   command=self._gemini_saisir).pack(side="left")
        ttk.Button(ligne, text="Tester", command=self._gemini_tester).pack(side="left", padx=6)
        ttk.Label(gem, text="Clé gratuite : aistudio.google.com/apikey. Elle reste sur cet "
                            "ordinateur (le téléphone ne la voit jamais).",
                  style="Info.TLabel", wraplength=420).pack(anchor="w", pady=(6, 0))
        self._maj_gemini()

        app = ttk.Labelframe(cadre, text=" Apparence ", padding=(12, 8))
        app.pack(fill="x", pady=(12, 0))
        ttk.Label(app, text="Thème :").pack(side="left", padx=(0, 8))
        for val, txt in CHOIX_THEME:
            ttk.Radiobutton(app, text=txt, value=val, variable=self.theme,
                            command=self._changer_theme).pack(side="left", padx=(0, 10))

        ttk.Button(cadre, text="Fermer", command=f.destroy).pack(anchor="e", pady=(16, 0))
        f.bind("<Escape>", lambda e: f.destroy())
        self._maj_resume()
        self._afficher(f)

    def _demander_texte(self, titre, message, cache=False):
        """Petite boîte de saisie au thème de l'appli (remplace simpledialog).
        Renvoie le texte saisi ou None."""
        f = self._nouvelle_fenetre(titre)
        cadre = ttk.Frame(f, padding=16)
        cadre.pack(fill="both", expand=True)
        ttk.Label(cadre, text=message).pack(anchor="w")
        var = tk.StringVar()
        champ = ttk.Entry(cadre, textvariable=var, width=46, show="•" if cache else "")
        champ.pack(fill="x", pady=(6, 12))
        resultat = []

        def valider(e=None):
            resultat.append(var.get())
            f.destroy()

        btns = ttk.Frame(cadre)
        btns.pack(anchor="e")
        ttk.Button(btns, text="OK", command=valider).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Annuler", command=f.destroy).pack(side="left")
        f.bind("<Return>", valider)
        f.bind("<Escape>", lambda e: f.destroy())
        self._afficher(f)
        champ.focus_set()
        f.grab_set()
        self.root.wait_window(f)
        return resultat[0] if resultat else None

    # ---------- lecture d'une capture
    def _menu_image(self):
        self.menu_img.tk_popup(self.b_img.winfo_rootx(),
                               self.b_img.winfo_rooty() + self.b_img.winfo_height())

    def _image_presse_papiers(self):
        try:
            donnees, mime = image_presse_papiers()
        except ErreurGemini as e:
            messagebox.showinfo("Presse-papiers", str(e).capitalize() + ".")
            return
        except Exception as e:  # Pillow présent mais presse-papiers inaccessible
            messagebox.showerror("Presse-papiers", f"Lecture impossible : {e}")
            return
        self._lire_image(donnees, mime)

    def _image_fichier(self):
        p = filedialog.askopenfilename(
            title="Choisis une capture de ta playlist",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"), ("Tous", "*.*")])
        if not p:
            return
        try:
            donnees, mime = lire_image(p)
        except ErreurGemini as e:
            messagebox.showerror("Image", str(e).capitalize() + ".")
            return
        self._lire_image(donnees, mime)

    def _obtenir_cle(self):
        cle = cle_gemini()
        if cle:
            return cle
        self._log("✘ Lecture de l'image — pas de clé API Gemini (voir la fenêtre d'aide)", "err")
        if not messagebox.askyesno(
                "Clé API Gemini manquante",
                AIDE_CLE.format(dossier=APP_DIR)
                + "\n\nTu as déjà ta clé ? Clique sur « Oui » pour la coller maintenant "
                  "(elle sera enregistrée dans .env)."):
            return None
        cle = (self._demander_texte("Clé API Gemini", "Colle ta clé API Gemini :",
                                    cache=True) or "").strip()
        if not cle:
            return None
        try:
            memoriser_cle(cle)
            self._log("Clé API enregistrée dans .env")
        except OSError as e:
            messagebox.showerror("Clé API", f"Impossible d'écrire .env :\n{e}")
        return cle

    def _lire_image(self, donnees, mime):
        cle = self._obtenir_cle()
        if not cle:
            return
        modele = modele_gemini()
        self._etat_boutons(True)
        self.b_stop.config(state="disabled")
        self.statut.set("Lecture de l'image…")
        self._log(f"Lecture de l'image… ({modele})")

        def run():
            try:
                self.q.put(("image", lire_titres(donnees, mime, cle, modele), None))
            except ErreurGemini as e:
                self.q.put(("image", None, str(e)))
            except Exception as e:
                self.q.put(("image", None, f"erreur inattendue : {type(e).__name__}"))

        threading.Thread(target=run, daemon=True).start()

    def _image_fin(self, titres, erreur):
        """Met les titres dans la zone — ne lance jamais le téléchargement."""
        self._etat_boutons(False)
        if erreur:
            self.statut.set("Lecture de l'image échouée.")
            self._log(f"✘ Lecture de l'image — {erreur}", "err")
            messagebox.showerror("Lecture de l'image", erreur.capitalize() + ".")
            return
        self.cfg["ajouter_image"] = self.ajouter.get()
        sauver_config(self.cfg)
        texte, n, doublons = fusionner_liste(self.zone.get("1.0", "end"), titres,
                                             self.ajouter.get())
        self.zone.delete("1.0", "end")
        self.zone.insert("1.0", texte)
        detail = f" ({doublons} déjà dans la liste)" if doublons else ""
        self.statut.set(f"{n} titres détectés{detail} — vérifie la liste avant de télécharger")
        self._log(f"✔ {n} titre(s) lu(s) dans l'image{detail}", "ok")

    # ---------- téléchargement
    def _lancer(self):
        items = preparer(self.zone.get("1.0", "end"))
        if not items:
            messagebox.showinfo("Liste vide", "Colle d'abord ta liste dans la zone du haut.")
            return
        try:
            filtres = self._filtres_courants()
        except ValueError:
            messagebox.showerror("Durées", "Les durées doivent être des nombres entiers "
                                           "(0 = pas de limite). Corrige-les dans "
                                           "⚙ Paramètres.")
            return

        if not self.outils["ytdlp"] and not self._demander_outil("ytdlp"):
            return
        if not self.outils["ffmpeg"] and not self._demander_outil("ffmpeg"):
            if not messagebox.askyesno(
                    "ffmpeg", "Sans ffmpeg, la conversion MP3 et la fusion MP4 "
                              "échoueront. Continuer quand même ?"):
                return

        dossier = os.path.normpath(self.dossier.get().strip())
        try:
            os.makedirs(dossier, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Dossier", f"Impossible de créer le dossier :\n{e}")
            return

        mode = self.mode.get()
        self.cfg.update(dossier=dossier, mode=mode)
        sauver_config(self.cfg)

        if not self.activite.acquire(blocking=False):
            messagebox.showinfo("Téléchargement en cours",
                                "Un téléchargement lancé depuis le téléphone est déjà en cours.")
            return
        self.tache = Telechargeur(dict(self.outils), dossier, mode, filtres)
        self._etat_boutons(True)
        self.barre.config(maximum=len(items), value=0)
        self._log("")
        self._log(f"— {len(items)} élément(s) à télécharger en "
                  f"{'MP3' if mode == 'audio' else 'MP4'} — {decrire_filtres(filtres)} —")
        threading.Thread(target=self._travail, args=(self.tache, items, dossier),
                         daemon=True).start()

    def _travail(self, tache, items, dossier):
        def rappel(t, *a):
            if t == "debut":
                self.q.put(("statut", f"{a[0]} / {a[1]} — {a[2]}"))
            elif t == "ok":
                self.q.put(("log", f"✔ {a[0]}  →  {os.path.basename(a[1])}", "ok"))
            elif t == "echec":
                self.q.put(("log", f"✘ {a[0]}  —  {a[1]}", "err"))
            elif t == "arret":
                self.q.put(("log", f"⏹ Arrêté pendant : {a[0]}", "info"))
            elif t == "progres":
                self.q.put(("progres", a[0]))
        try:
            reussis, echecs, traites = tache.telecharger_tout(items, rappel)
        except Exception as e:
            self.q.put(("log", f"Erreur inattendue : {e}", "err"))
            reussis, echecs, traites = 0, [], 0
        self.q.put(("fin", reussis, echecs, traites, len(items), dossier))

    def _fin(self, reussis, echecs, traites, total, dossier):
        self.activite.release()
        self._etat_boutons(False)
        self.tache = None
        self.echecs = echecs
        arrete = traites < total
        self.statut.set(f"Terminé : {reussis} réussi(s), {len(echecs)} échec(s)"
                        + (f", {total - traites} non traité(s)" if arrete else "") + ".")
        self._log(f"— Fini : {reussis}/{total} téléchargé(s) —")

        if not echecs:
            messagebox.showinfo("Terminé", f"{reussis}/{total} téléchargé(s), aucun échec."
                                + ("\n(arrêté avant la fin)" if arrete else ""))
            return

        self.b_retry.config(state="normal")
        chemin = ecrire_echecs(dossier, echecs)
        info_fichier = f"\n\nListe enregistrée dans :\n{chemin}" if chemin else ""
        if chemin:
            self._log(f"Échecs enregistrés dans : {chemin}")
        apercu = "\n".join(f"• {n} — {r}" for n, r in echecs[:15])
        if len(echecs) > 15:
            apercu += f"\n… et {len(echecs) - 15} autre(s)"
        messagebox.showwarning(
            "Terminé avec des échecs",
            f"{reussis}/{total} téléchargé(s).\n\n{len(echecs)} échec(s) :\n"
            f"{apercu}{info_fichier}")

    def _reessayer(self):
        if not self.echecs:
            return
        self.zone.delete("1.0", "end")
        self.zone.insert("1.0", "\n".join(n for n, _ in self.echecs))
        self.b_retry.config(state="disabled")
        self._log("Échecs remis dans la liste — tu peux les corriger puis relancer.")

    def _arreter(self):
        if self.tache:
            self.statut.set("Arrêt en cours…")
            threading.Thread(target=self.tache.arreter, daemon=True).start()
        elif self.web_actif and self.serveur:
            self.statut.set("Arrêt du téléchargement du téléphone…")
            self.serveur.travail.arreter()

    # ---------- mise à jour yt-dlp
    def _maj(self):
        if not self.outils["ytdlp"] and not self._demander_outil("ytdlp"):
            return
        ytdlp = self.outils["ytdlp"]
        self.b_maj.config(state="disabled")
        self.b_go.config(state="disabled")
        self._log("Mise à jour de yt-dlp…")

        def run():
            try:
                p = lancer_texte([ytdlp, "-U"], subprocess.STDOUT)
                for l in p.stdout:
                    if l.strip():
                        self.q.put(("log", l.rstrip(), "info"))
                p.wait()
                if p.returncode != 0:
                    self.q.put(("log", f"La mise à jour a échoué (code {p.returncode}).",
                                "err"))
            except Exception as e:
                self.q.put(("log", f"Mise à jour impossible : {e}", "err"))
            self.q.put(("maj_fin",))

        threading.Thread(target=run, daemon=True).start()

    # ---------- serveur du téléphone
    def _journal_web(self, texte, tag="info"):
        self.q.put(("log", texte, tag))

    def _reserver_web(self):
        """Appelé par le serveur : réserve « le » téléchargement, ou False s'il y en a déjà un."""
        if not self.activite.acquire(blocking=False):
            return False
        self.q.put(("web", True))
        return True

    def _liberer_web(self):
        self.activite.release()
        self.q.put(("web", False))

    def _basculer_serveur(self):
        if self.var_serveur.get():
            self._allumer_serveur()
        else:
            self._eteindre_serveur()

    def _allumer_serveur(self):
        try:
            port = int(self.cfg.get("serveur_port", serveur.PORT_DEFAUT))
        except (TypeError, ValueError):
            port = serveur.PORT_DEFAUT
        srv = serveur.ServeurWeb(sys.modules[__name__], self.hote, port)
        try:
            srv.demarrer()
        except OSError as e:
            self.var_serveur.set(False)
            messagebox.showerror("Serveur", f"Impossible d'allumer le serveur :\n{e}")
            return
        self.serveur = srv
        self._log(f"📱 Serveur allumé (port {srv.port}) — scanne le QR code avec le téléphone", "ok")
        self._fenetre_qr()
        self._surveiller_serveur()

    def _eteindre_serveur(self):
        if self.web_actif and not messagebox.askyesno(
                "Serveur", "Un téléchargement lancé depuis le téléphone est en cours. "
                           "L'arrêter et éteindre le serveur ?"):
            self.var_serveur.set(True)
            return
        srv, self.serveur = self.serveur, None
        if self._id_serveur:
            self.root.after_cancel(self._id_serveur)
            self._id_serveur = None
        if self.f_qr and self.f_qr.winfo_exists():
            self.f_qr.destroy()
        if srv:
            srv.arreter()
            self._log("📱 Serveur éteint — les téléphones sont déconnectés.", "info")
        self._maj_serveur_ui()

    def _surveiller_serveur(self):
        """Toutes les 2 s : combien de téléphones sont connectés."""
        if self._id_serveur:
            self.root.after_cancel(self._id_serveur)
            self._id_serveur = None
        if not self.serveur:
            return
        self._maj_serveur_ui()
        self._id_serveur = self.root.after(2000, self._surveiller_serveur)

    def _maj_serveur_ui(self):
        srv = self.serveur
        n = srv.nb_appareils() if srv else 0
        if srv:    # le vert et le texte blanc viennent du style (case cochée)
            self.b_serveur.config(
                text=" Serveur : ON" + (f" · {n} téléphone{'s' if n > 1 else ''}" if n else ""))
            self.b_qr.config(state="normal")
        else:
            self.b_serveur.config(text=" Serveur : OFF")
            self.b_qr.config(state="disabled")
        if self.l_appareils and self.l_appareils.winfo_exists():
            self.l_appareils.config(
                text=("Aucun téléphone connecté pour l'instant" if not n else
                      f"{n} téléphone{'s' if n > 1 else ''} connecté{'s' if n > 1 else ''}"))

    def _fenetre_qr(self):
        if not self.serveur:
            return
        if self.f_qr and self.f_qr.winfo_exists():
            self.f_qr.lift()
            self._dessiner_qr()
            return
        f = self.f_qr = self._nouvelle_fenetre("Connecter un téléphone")
        cadre = ttk.Frame(f, padding=18)
        cadre.pack(fill="both", expand=True)
        ttk.Label(cadre, text="Scanne ce QR code avec le téléphone",
                  style="Titre.TLabel").pack(anchor="w")
        ttk.Label(cadre, text="Il doit être connecté au même Wi-Fi que cet ordinateur.",
                  style="Info.TLabel").pack(anchor="w", pady=(2, 10))
        self.canvas_qr = tk.Canvas(cadre, width=QR_TAILLE, height=QR_TAILLE, bg="#ffffff",
                                   highlightthickness=1, highlightbackground=self.p["bord"])
        self.canvas_qr.pack()
        self.zone_install = ttk.Frame(cadre)
        self.b_install = ttk.Button(self.zone_install, text="Installer le QR code (pip install segno)",
                                    command=self._installer_qr)
        self.b_install.pack(pady=(8, 0))
        self.var_lien = tk.StringVar()
        lien = self.var_lien_cadre = ttk.Frame(cadre)
        lien.pack(fill="x", pady=(10, 0))
        ttk.Entry(lien, textvariable=self.var_lien, state="readonly", width=46).pack(
            side="left", fill="x", expand=True)
        ttk.Button(lien, text="Copier", command=self._copier_lien).pack(side="left", padx=(6, 0))
        # hors de la maison : le même lien par Tailscale, à envoyer par message
        self.var_distant = tk.StringVar()
        self.zone_distant = ttk.Frame(cadre)
        ttk.Label(self.zone_distant, text="🌍 Hors de la maison (Tailscale) — lien à envoyer :").pack(
            anchor="w")
        ligne = ttk.Frame(self.zone_distant)
        ligne.pack(fill="x", pady=(2, 0))
        ttk.Entry(ligne, textvariable=self.var_distant, state="readonly", width=46).pack(
            side="left", fill="x", expand=True)
        ttk.Button(ligne, text="Copier",
                   command=lambda: self._copier_lien(self.var_distant)).pack(side="left", padx=(6, 0))
        self.l_appareils = ttk.Label(cadre)
        self.l_appareils.pack(anchor="w", pady=(10, 0))
        ttk.Label(cadre, style="Info.TLabel", wraplength=440, text=(
            "Ne marche pas ? Le téléphone doit être sur le même Wi-Fi. L'ordinateur ne se met pas en veille tant que le serveur est ON. Si Windows demande "
            "d'autoriser Python, coche « Réseaux privés ». Si ce Wi-Fi est classé « Public » "
            "(Paramètres > Réseau et Internet > Wi-Fi > Propriétés), passe-le en « Privé », "
            "sinon Windows bloque le téléphone.")).pack(anchor="w", pady=(4, 0))
        ttk.Label(cadre, style="Info.TLabel", wraplength=440, text=(
            "« Nouveau QR code » remplace le lien et déconnecte les téléphones déjà connectés."
        )).pack(anchor="w", pady=(4, 0))
        btns = ttk.Frame(cadre)
        btns.pack(fill="x", pady=(14, 0))
        ttk.Button(btns, text="Nouveau QR code", command=self._nouveau_qr).pack(side="left")
        ttk.Button(btns, text="Fermer", command=f.destroy).pack(side="right")
        f.bind("<Escape>", lambda e: f.destroy())
        self._dessiner_qr()
        self._maj_serveur_ui()
        self._afficher(f)

    def _dessiner_qr(self):
        if not (self.f_qr and self.f_qr.winfo_exists()):
            return
        lien = self.serveur.lien() if self.serveur else None
        self.var_lien.set(lien or "")
        distant = self.serveur.lien_distant() if self.serveur else None
        self.var_distant.set(distant or "")
        if distant:
            self.zone_distant.pack(fill="x", pady=(10, 0), after=self.var_lien_cadre)
        else:
            self.zone_distant.pack_forget()
        c = self.canvas_qr
        c.delete("all")
        if not lien:
            return
        if not qr_disponible():
            c.create_text(QR_TAILLE // 2, QR_TAILLE // 2, width=QR_TAILLE - 30, justify="center",
                          fill="#1f2328", font=("Segoe UI", 10),
                          text="Le QR code a besoin du petit module « segno ».\n\n"
                               "Clique sur « Installer le QR code », ou tape le lien "
                               "ci-dessous dans le navigateur du téléphone.")
            self.zone_install.pack(after=self.canvas_qr)
            return
        self.zone_install.pack_forget()
        matrice = matrice_qr(lien)
        n, marge = len(matrice), 4              # 4 modules blancs autour : exigé pour scanner
        module = max(2, QR_TAILLE // (n + 2 * marge))
        cote = module * (n + 2 * marge)
        c.config(width=cote, height=cote)
        c.create_rectangle(0, 0, cote, cote, fill="#ffffff", outline="")
        for y, ligne in enumerate(matrice):
            x = 0
            while x < n:                        # un rectangle par suite de modules noirs
                if not ligne[x]:
                    x += 1
                    continue
                debut = x
                while x < n and ligne[x]:
                    x += 1
                c.create_rectangle((marge + debut) * module, (marge + y) * module,
                                   (marge + x) * module, (marge + y + 1) * module,
                                   fill="#000000", outline="")

    def _copier_lien(self, var=None):
        lien = (var or self.var_lien).get()
        if lien:
            self.root.clipboard_clear()
            self.root.clipboard_append(lien)
            self.statut.set("Lien copié.")

    def _nouveau_qr(self):
        if self.serveur:
            self.serveur.nouveau_jeton()
            self._log("📱 Nouveau QR code : les anciens liens et téléphones sont invalidés.", "info")
            self._dessiner_qr()
            self._maj_serveur_ui()

    def _installer_qr(self):
        if getattr(sys, "frozen", False):
            messagebox.showinfo("QR code", "Dans la version .exe, segno doit être inclus à la "
                                           "construction : pip install segno puis reconstruis.")
            return
        self.b_install.config(state="disabled", text="Installation…")

        def run():
            try:
                r = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "segno"], stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    creationflags=NO_WINDOW, timeout=240)
                self.q.put(("qr_install", r.returncode == 0,
                            "" if r.returncode == 0 else (r.stderr or r.stdout)[-300:]))
            except Exception as e:
                self.q.put(("qr_install", False, str(e)))

        threading.Thread(target=run, daemon=True).start()

    def _qr_install_fin(self, ok, detail):
        if self.b_install and self.b_install.winfo_exists():
            self.b_install.config(state="normal", text="Installer le QR code (pip install segno)")
        if ok:
            self._log("✔ segno installé — le QR code peut s'afficher.", "ok")
        else:
            self._log("✘ Installation de segno impossible — essaie : pip install segno", "err")
            messagebox.showerror("QR code", "Installation impossible.\nTape dans une console : "
                                            f"pip install segno\n\n{detail}")
        self._dessiner_qr()

    # ---------- clé Gemini (réglages)
    def _maj_gemini(self):
        self.gemini_etat.set("✔ Clé API trouvée" if cle_gemini()
                             else "✘ Aucune clé — nécessaire pour lire les captures")

    def _gemini_saisir(self):
        cle = (self._demander_texte("Clé API Gemini", "Colle ta clé API Gemini :",
                                    cache=True) or "").strip()
        if not cle:
            return
        try:
            memoriser_cle(cle)
        except OSError as e:
            messagebox.showerror("Clé API", f"Impossible d'écrire .env :\n{e}")
            return
        self._log("Clé API enregistrée dans .env")
        self._maj_gemini()
        self._gemini_tester()

    def _gemini_tester(self):
        cle = cle_gemini()
        if not cle:
            messagebox.showinfo("Clé API Gemini", AIDE_CLE.format(dossier=APP_DIR))
            return
        modele = modele_gemini()
        self.gemini_etat.set(f"Test de {modele} en cours…")

        def run():
            try:
                tester_gemini(cle, modele)
                self.q.put(("gemini_test", None, modele))
            except ErreurGemini as e:
                self.q.put(("gemini_test", str(e), modele))
            except Exception as e:
                self.q.put(("gemini_test", f"erreur inattendue : {type(e).__name__}", modele))

        threading.Thread(target=run, daemon=True).start()

    def _gemini_fin(self, erreur, modele):
        self._maj_gemini()
        if erreur:
            self._log(f"✘ Test Gemini ({modele}) — {erreur}", "err")
            messagebox.showerror("Clé API Gemini", erreur[:1].upper() + erreur[1:] + ".")
        else:
            self._log(f"✔ Gemini fonctionne ({modele})", "ok")
            messagebox.showinfo("Clé API Gemini", f"La clé et le modèle ({modele}) fonctionnent.")

    # ---------- boucle de messages
    def _pomper(self):
        try:
            while True:
                msg = self.q.get_nowait()
                t = msg[0]
                if t == "log":
                    self._log(msg[1], msg[2])
                elif t == "statut":
                    self.statut.set(msg[1])
                elif t == "progres":
                    self.barre.config(value=msg[1])
                elif t == "fin":
                    self._fin(*msg[1:])
                elif t == "image":
                    self._image_fin(*msg[1:])
                elif t == "maj_fin":
                    if not self.en_cours:
                        self._etat_boutons(False)
                elif t == "web":
                    self.web_actif = msg[1]
                    self._etat_boutons(self.en_cours)
                elif t == "gemini_test":
                    self._gemini_fin(*msg[1:])
                elif t == "qr_install":
                    self._qr_install_fin(*msg[1:])
        except queue.Empty:
            pass
        self.root.after(100, self._pomper)

    def _fermer(self):
        if (self.en_cours or self.web_actif) and not messagebox.askyesno(
                "Quitter", "Un téléchargement est en cours. Arrêter et quitter ?"):
            return
        if self.tache:
            self.tache.arreter()
        if self.serveur:
            self.serveur.arreter()
        self.root.destroy()


def identifier_application():
    """Sans cela, Windows range la fenêtre sous Python dans la barre des tâches,
    avec l'icône de Python au lieu de la nôtre."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Funappi.Walkman")
    except Exception:
        pass


def lancer_fenetre():
    identifier_application()
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        sys.exit(main_test(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--image":
        sys.exit(main_image(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--gemini-test":
        sys.exit(main_gemini())
    if len(sys.argv) > 1 and sys.argv[1] == "--serveur":
        sys.exit(main_serveur(sys.argv[2:]))
    lancer_fenetre()
