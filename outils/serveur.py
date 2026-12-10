#!/usr/bin/env python3
"""
Serveur du téléphone — pilote le téléchargeur depuis un téléphone du même Wi-Fi.

Aucune dépendance : http.server de la bibliothèque standard. Le serveur ne tourne
que quand tu l'actives (bouton « 📱 Serveur » de la fenêtre, ou --serveur en ligne
de commande). À chaque activation, un jeton secret tout neuf est tiré au hasard et
mis dans le lien du QR code : sans lui, personne ne peut rien faire. Scanner le QR
code donne au téléphone un cookie ; éteindre le serveur ou demander un nouveau QR
code invalide tous les téléphones déjà connectés.

Le téléphone peut : coller une liste et la télécharger SUR LE TÉLÉPHONE (l'ordinateur
fait le travail dans un dossier temporaire, chaque fichier fini part tout seul vers le
téléphone, puis le dossier est effacé) et lire une capture d'écran avec Gemini. Il n'a
aucun accès aux fichiers de l'ordinateur. La clé Gemini reste sur l'ordinateur : elle n'est jamais envoyée au
téléphone.

Le serveur est lancé avec deux objets :
  moteur  le module telechargeur (preparer, Telechargeur, lire_titres…) ;
  hote    ce que l'appli fournit, appelé depuis des threads (jamais de tkinter ici) :
            outils() -> dict, filtres(mode) -> Filtres ou None,
            journal(texte, tag), reserver() -> bool, liberer()
"""
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import habillage

PORT_DEFAUT = 8765
PORTS_ESSAYES = 20
MAX_ELEMENTS = 300            # lignes acceptées par téléchargement
JSON_MAX = 512 * 1024
APPAREIL_VIVANT = 12          # secondes : un téléphone qui n'a rien demandé depuis est « parti »
APPAREILS_MAX = 50
JOURNAL_MAX = 2000
COOKIE = "walkman"
COOKIE_DUREE = 12 * 3600
MORCEAU = 64 * 1024

EXTENSIONS = {
    ".mp3": ("audio", "audio/mpeg"), ".m4a": ("audio", "audio/mp4"),
    ".opus": ("audio", "audio/ogg"), ".ogg": ("audio", "audio/ogg"),
    ".flac": ("audio", "audio/flac"), ".wav": ("audio", "audio/wav"),
    ".mp4": ("video", "video/mp4"), ".webm": ("video", "video/webm"),
}

# Un téléchargement lancé depuis le téléphone est fait dans un dossier temporaire de
# l'ordinateur, puis envoyé au téléphone : rien ne reste dans la musique de l'ordinateur.
RACINE_ENVOIS = Path(tempfile.gettempdir()) / "walkman_telephone"

CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self'; connect-src 'self'; "
       "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")


# ------------------------------------------------------------------ réseau

def ip_locale():
    """Adresse de l'ordinateur sur le réseau local (celle que le téléphone doit
    viser). L'UDP « connecté » n'envoie aucun paquet : il sert à demander à
    Windows quelle interface il utiliserait."""
    for cible in ("8.8.8.8", "10.255.255.255", "192.168.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((cible, 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def majuscule(texte):
    """Première lettre en majuscule, le reste intact (capitalize() mettrait « PNG » en « png »)."""
    return texte[:1].upper() + texte[1:]


TAILSCALE = ipaddress.ip_network("100.64.0.0/10")   # plage des adresses Tailscale


def ip_tailscale():
    """Adresse Tailscale de l'ordinateur (100.64.0.0/10), ou None si Tailscale
    n'est pas installé ou pas connecté. Elle permet d'ouvrir la page hors de la
    maison, depuis un appareil relié au même réseau Tailscale."""
    try:
        adresses = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return None
    for ip in adresses:
        try:
            if ipaddress.ip_address(ip) in TAILSCALE:
                return ip
        except ValueError:
            pass
    return None


class GardeEveille:
    """Empêche Windows de se mettre en veille tant que le serveur est allumé (l'écran
    peut s'éteindre). Le réglage SetThreadExecutionState est propre à un thread : un
    thread dédié le tient jusqu'à l'arrêt."""

    def __init__(self):
        self._stop = None

    def demarrer(self):
        if os.name != "nt" or self._stop:
            return
        self._stop = stop = threading.Event()

        def tenir():
            import ctypes
            ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            stop.wait()
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)

        threading.Thread(target=tenir, daemon=True).start()

    def arreter(self):
        if self._stop:
            self._stop.set()
            self._stop = None


class LimiteDebit:
    """Au plus `maximum` appels par `fenetre` secondes (protège le quota Gemini)."""

    def __init__(self, maximum, fenetre):
        self.maximum, self.fenetre = maximum, fenetre
        self._instants, self._v = [], threading.Lock()

    def autoriser(self):
        maintenant = time.monotonic()
        with self._v:
            self._instants = [t for t in self._instants if maintenant - t < self.fenetre]
            if len(self._instants) >= self.maximum:
                return False
            self._instants.append(maintenant)
            return True


# ------------------------------------------------- téléchargement du téléphone

class Travail:
    """Le téléchargement lancé depuis le téléphone (un seul à la fois, et jamais
    en même temps que celui de la fenêtre : `hote.reserver()` départage)."""

    def __init__(self, moteur, hote, racine=None):
        self.moteur, self.hote = moteur, hote
        self.racine = Path(racine or RACINE_ENVOIS)
        self._v = threading.Lock()
        self.numero = 0
        self.tache = None
        self.dossier = None           # dossier temporaire du dernier téléchargement
        self._verrou_zip = threading.Lock()
        self._remettre_a_zero()

    def _remettre_a_zero(self):
        self.actif = self.termine = False
        self.total = self.fait = self.reussis = 0
        self.courant, self.mode = "", "audio"
        self.echecs, self.journal, self.fichiers, self.elements = [], [], [], []

    def demarrer(self, texte, mode, qualite="max"):
        """Renvoie (True, "") ou (False, message pour le téléphone).
        qualite : "sd" / "hd" en musique, "480" / "1080" / "max" en vidéo."""
        mode = mode if mode in ("audio", "video") else "audio"
        permises = self.moteur.QUALITES if mode == "video" else tuple(self.moteur.QUALITES_AUDIO)
        qualite = qualite if qualite in permises else None
        items = self.moteur.preparer(texte)
        if not items:
            return False, "La liste est vide."
        if len(items) > MAX_ELEMENTS:
            return False, f"Trop de lignes ({len(items)}) : {MAX_ELEMENTS} au maximum."
        outils = self.hote.outils()
        if not outils.get("ytdlp"):
            return False, "yt-dlp est introuvable sur l'ordinateur."
        if not self.hote.reserver():
            return False, "Un téléchargement est déjà en cours (sur l'ordinateur ou ici)."
        try:
            self.racine.mkdir(parents=True, exist_ok=True)
            dossier = tempfile.mkdtemp(prefix="envoi_", dir=self.racine)
        except OSError:
            self.hote.liberer()
            return False, "Impossible de préparer le transfert sur l'ordinateur."
        try:
            filtres = self.hote.filtres(mode)
            tache = self.moteur.Telechargeur(dict(outils), dossier, mode, filtres,
                                             qualite=qualite)
            with self._v:
                self.numero += 1
                self._remettre_a_zero()
                ancien, self.dossier = self.dossier, dossier
                self.actif, self.total, self.mode, self.tache = True, len(items), mode, tache
                self.elements = [el.nom for el in items]
            if ancien:      # le téléphone a déjà reçu les fichiers du téléchargement précédent
                shutil.rmtree(ancien, ignore_errors=True)
            threading.Thread(target=self._executer, args=(tache, items),
                             daemon=True).start()
        except Exception:
            self.hote.liberer()
            with self._v:
                self.actif, self.tache = False, None
            raise
        format_ = (f"MP3 {(qualite or 'max').upper()}" if mode == "audio"
                   else f"MP4 {qualite + 'p' if qualite else 'max'}")
        self.hote.journal(f"📱 Téléphone : {len(items)} élément(s) à télécharger en {format_} "
                          f"et envoyer au téléphone", "info")
        return True, ""

    def _noter(self, tag, texte):
        with self._v:
            if len(self.journal) < JOURNAL_MAX:
                self.journal.append([tag, texte])
        self.hote.journal("📱 " + texte, tag)

    def _executer(self, tache, items):
        def rappel(t, *a):
            if t == "debut":
                with self._v:
                    self.courant = a[2]
            elif t == "ok":
                nom = os.path.basename(a[1])
                with self._v:
                    self.reussis += 1
                    if Path(nom).suffix.lower() in EXTENSIONS:
                        self.fichiers.append([a[0], nom])   # envoyé au téléphone dès qu'il est prêt
                self._noter("ok", f"✔ {a[0]}")
            elif t == "echec":
                with self._v:
                    self.echecs.append([a[0], a[1]])
                self._noter("err", f"✘ {a[0]} — {a[1]}")
            elif t == "arret":
                self._noter("info", f"⏹ Arrêté pendant : {a[0]}")
            elif t == "progres":
                with self._v:
                    self.fait = a[0]
        try:
            tache.telecharger_tout(items, rappel)
        except Exception as e:
            self._noter("err", f"Erreur inattendue : {type(e).__name__}")
        finally:
            with self._v:
                self.actif, self.termine, self.courant, self.tache = False, True, "", None
                reussis, total = self.reussis, self.total
            self.hote.liberer()
        self._noter("info", f"— Fini : {reussis}/{total} téléchargé(s) —")

    def arreter(self):
        with self._v:
            tache = self.tache
        if tache:
            threading.Thread(target=tache.arreter, daemon=True).start()

    def archive(self):
        """Tous les fichiers prêts du téléchargement en un seul .zip (sans compression :
        MP3 et MP4 sont déjà compressés), pour les enregistrer d'un seul geste. Refait
        seulement quand de nouveaux fichiers sont arrivés. None s'il n'y a rien."""
        with self._v:
            dossier, noms = self.dossier, [f[1] for f in self.fichiers]
        if not dossier or not noms:
            return None
        chemin = Path(dossier) / f"tout_{len(noms)}.zip"
        with self._verrou_zip:
            if not chemin.exists():
                provisoire = chemin.with_suffix(".tmp")
                with zipfile.ZipFile(provisoire, "w", zipfile.ZIP_STORED) as z:
                    for nom in noms:
                        z.write(Path(dossier) / nom, arcname=nom)
                os.replace(provisoire, chemin)
        return chemin

    def nettoyer(self):
        """Supprime les fichiers temporaires envoyés au téléphone (serveur éteint).
        Un téléchargement encore en train de s'arrêter peut laisser des restes :
        `purger` les efface au prochain allumage."""
        with self._v:
            dossier, self.dossier = self.dossier, None
            self.fichiers = []
        if dossier:
            shutil.rmtree(dossier, ignore_errors=True)

    def purger(self):
        with self._v:
            if self.actif:
                return
            self.dossier, self.fichiers = None, []
        shutil.rmtree(self.racine, ignore_errors=True)

    def instantane(self, depuis, numero):
        with self._v:
            debut = depuis if numero == self.numero and 0 <= depuis <= len(self.journal) else 0
            return {"numero": self.numero, "actif": self.actif, "termine": self.termine,
                    "total": self.total, "fait": self.fait, "reussis": self.reussis,
                    "courant": self.courant, "mode": self.mode,
                    "echecs": [list(e) for e in self.echecs], "fichiers": [list(f) for f in self.fichiers],
                    "elements": list(self.elements),
                    "journal": self.journal[debut:], "suivant": len(self.journal)}


# ------------------------------------------------------- fichiers envoyés

def fichiers_media(dossier):
    """{nom: chemin} des fichiers audio/vidéo du dossier. Les fichiers ne sont
    servis que s'ils figurent dans cette liste : aucun chemin venu du réseau n'est
    jamais ouvert tel quel."""
    res = {}
    try:
        for p in Path(dossier).iterdir():
            if p.suffix.lower() in EXTENSIONS and p.is_file():
                res[p.name] = p
    except OSError:
        pass
    return res


def lire_plage(entete, taille):
    """Plage « bytes=a-b » → (début, fin) ; None si absente ou non gérée (on envoie
    alors tout) ; ValueError si elle sort du fichier (416)."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (entete or "").strip())
    if not m or not (m[1] or m[2]):
        return None
    if m[1]:
        debut, fin = int(m[1]), (int(m[2]) if m[2] else taille - 1)
    else:
        debut, fin = max(0, taille - int(m[2])), taille - 1
    fin = min(fin, taille - 1)
    if debut >= taille or debut > fin:
        raise ValueError("plage hors du fichier")
    return debut, fin


# ------------------------------------------------------------------ serveur

class _Http(ThreadingHTTPServer):
    # Sous Windows, SO_REUSEADDR laisserait deux programmes écouter le même port.
    allow_reuse_address = False
    daemon_threads = True

    def handle_error(self, request, client_address):  # téléphone parti en route : sans importance
        pass


class ServeurWeb:
    def __init__(self, moteur, hote, port=PORT_DEFAUT, ecoute="0.0.0.0", racine=None):
        self.moteur, self.hote = moteur, hote
        self.port_voulu, self.ecoute = port, ecoute
        self.travail = Travail(moteur, hote, racine)
        self.limite_gemini = LimiteDebit(10, 60)
        self.eveille = GardeEveille()
        self._v = threading.RLock()
        self._httpd = None
        self.jeton = None
        self.port = None
        self._appareils = {}      # identifiant du cookie → dernier passage (monotonic)
        self._admission = {}      # identifiant du cookie → heure d'admission (monotonic) : la session expire côté serveur

    @property
    def actif(self):
        return self._httpd is not None

    def demarrer(self):
        """Allume le serveur avec un jeton neuf. Renvoie le lien à mettre dans le QR code."""
        with self._v:
            if self._httpd:
                return self.lien()
            derniere = None
            for port in range(self.port_voulu, self.port_voulu + PORTS_ESSAYES):
                try:
                    httpd = _Http((self.ecoute, port), Gestionnaire)
                    break
                except OSError as e:
                    derniere = e
            else:
                raise OSError(f"aucun port libre entre {self.port_voulu} et "
                              f"{self.port_voulu + PORTS_ESSAYES - 1} ({derniere})")
            httpd.walkman = self
            self._httpd, self.port = httpd, httpd.server_address[1]
            self.nouveau_jeton()
            self.travail.purger()
            self.eveille.demarrer()
            threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.1},
                             daemon=True).start()
        return self.lien()

    def arreter(self):
        """Éteint le serveur, coupe le téléchargement du téléphone et oublie les appareils."""
        with self._v:
            httpd, self._httpd = self._httpd, None
            self.jeton, self.port = None, None
            self._appareils.clear()
            self._admission.clear()
        self.eveille.arreter()
        if httpd:
            httpd.shutdown()
            httpd.server_close()
        self.travail.arreter()
        self.travail.nettoyer()

    def vivant(self, httpd):
        return self._httpd is httpd

    def nouveau_jeton(self):
        """Nouveau QR code : l'ancien lien ne marche plus et les téléphones connectés sont déconnectés."""
        with self._v:
            self.jeton = secrets.token_urlsafe(16)
            self._appareils.clear()
            self._admission.clear()
        return self.jeton

    def lien(self):
        with self._v:
            if not self._httpd:
                return None
            ip = "127.0.0.1" if self.ecoute.startswith("127.") else ip_locale()
            return f"http://{ip}:{self.port}/?t={self.jeton}"

    def lien_distant(self):
        """Le même lien par Tailscale (hors de la maison), ou None."""
        with self._v:
            if not self._httpd or self.ecoute.startswith("127."):
                return None
            ip = ip_tailscale()
            return f"http://{ip}:{self.port}/?t={self.jeton}" if ip else None

    def jeton_valide(self, jeton):
        with self._v:
            return bool(self.jeton) and hmac.compare_digest(jeton.encode(), self.jeton.encode())

    def admettre(self):
        """Un téléphone a présenté le bon jeton : renvoie son identifiant de cookie."""
        with self._v:
            if len(self._appareils) >= APPAREILS_MAX:
                plus_ancien = min(self._appareils, key=self._appareils.get)
                del self._appareils[plus_ancien]
                self._admission.pop(plus_ancien, None)
            ident = secrets.token_urlsafe(18)
            self._appareils[ident] = self._admission[ident] = time.monotonic()
            return ident

    def reconnaitre(self, ident):
        with self._v:
            if ident in self._appareils:
                maintenant = time.monotonic()
                if maintenant - self._admission.get(ident, 0) > COOKIE_DUREE:  # même durée que le cookie : un cookie copié ne vaut pas plus
                    del self._appareils[ident]
                    self._admission.pop(ident, None)
                    return False
                self._appareils[ident] = maintenant
                return True
            return False

    def nb_appareils(self):
        limite = time.monotonic() - APPAREIL_VIVANT
        with self._v:
            return sum(1 for t in self._appareils.values() if t >= limite)


# ------------------------------------------------------------------ requêtes

class Gestionnaire(BaseHTTPRequestHandler):
    server_version = "Walkman"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = 60

    def log_message(self, *args):  # pas de journal : pythonw n'a pas de console
        pass

    @property
    def w(self):
        return self.server.walkman

    # ---- envoi
    def _envoyer(self, code, corps, type_, entetes=()):
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in entetes:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(corps)

    def _json(self, objet, code=200):
        self._envoyer(code, json.dumps(objet, ensure_ascii=False).encode("utf-8"),
                      "application/json; charset=utf-8")

    def _erreur(self, code, message):
        self._json({"erreur": message}, code)

    def _page(self, code, html):
        self._envoyer(code, html.encode("utf-8"), "text/html; charset=utf-8",
                      [("Content-Security-Policy", CSP)])

    def _rediriger(self, vers, ident):
        # SameSite=Lax et non Strict : Chrome sur Android considère l'ouverture du lien
        # depuis l'appareil photo comme venant d'un autre site et n'enverrait pas un cookie
        # Strict juste après la redirection. Les POST restent protégés par X-Walkman.
        self.send_response(303)
        self.send_header("Location", vers)
        self.send_header("Set-Cookie", f"{COOKIE}={ident}; Path=/; HttpOnly; "
                                       f"SameSite=Lax; Max-Age={COOKIE_DUREE}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- identification
    def _connecte(self):
        try:
            c = SimpleCookie(self.headers.get("Cookie", ""))
        except Exception:
            return False
        m = c.get(COOKIE)
        return bool(m) and self.w.reconnaitre(m.value)

    # ---- routage
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        requete = urllib.parse.parse_qs(url.query)
        chemin = url.path
        try:
            if chemin == "/":
                return self._accueil(requete)
            if not self._connecte():
                return self._erreur(401, "Session terminée : scanne le QR code de l'ordinateur.")
            if chemin == "/api/etat":
                return self._etat(requete)
            if chemin.startswith("/envoi/"):     # fichiers du téléchargement du téléphone
                nom = urllib.parse.unquote(chemin[len("/envoi/"):])
                p = fichiers_media(self.w.travail.dossier).get(nom) if self.w.travail.dossier else None
                return self._fichier(p, nom, "dl" in requete)
            if chemin == "/envoi-tout.zip":
                try:
                    p = self.w.travail.archive()
                except OSError:
                    return self._erreur(500, "Impossible de préparer le .zip sur l'ordinateur.")
                n = int(p.stem.split("_")[1]) if p else 0
                return self._fichier(p, f"Walkman - {n} fichier{'s' if n > 1 else ''}.zip", True,
                                     "application/zip")
            return self._erreur(404, "Introuvable.")
        except (ConnectionError, TimeoutError):
            pass

    def do_POST(self):
        chemin = urllib.parse.urlsplit(self.path).path
        try:
            # l'en-tête X-Walkman ne peut pas être ajouté par un autre site sans autorisation
            if not self._connecte() or self.headers.get("X-Walkman") != "1":
                n = self.headers.get("Content-Length", "")
                self._vider(int(n) if n.isascii() and n.isdigit() else 0, 16 * 1024 * 1024)
                return self._erreur(401, "Session terminée : scanne le QR code de l'ordinateur.")
            if chemin == "/api/telecharger":
                return self._telecharger()
            if chemin == "/api/image":
                return self._image()
            # corps lu même s'il ne sert à rien : sous Windows, fermer avec des octets
            # non lus coupe la connexion avant que le téléphone ait lu la réponse
            if self._corps(JSON_MAX) is None:
                return
            if chemin == "/api/arreter":
                self.w.travail.arreter()
                return self._json({"ok": True})
            return self._erreur(404, "Introuvable.")
        except (ConnectionError, TimeoutError):
            pass

    def _corps(self, maximum):
        n = self.headers.get("Content-Length", "")
        if not (n.isascii() and n.isdigit()):
            self._erreur(411, "Taille de la requête manquante.")
            return None
        if int(n) > maximum:
            self._vider(int(n), 4 * maximum)
            self._erreur(413, "Envoi trop volumineux.")
            return None
        return self.rfile.read(int(n))

    def _vider(self, n, limite):
        """Lit et jette le corps refusé, pour que le téléphone reçoive le message
        d'erreur au lieu d'une connexion coupée en plein envoi (au-delà de `limite`, on coupe)."""
        if n > limite:
            return
        while n > 0:
            bloc = self.rfile.read(min(MORCEAU, n))
            if not bloc:
                break
            n -= len(bloc)

    # ---- pages et API
    def _accueil(self, requete):
        jeton = (requete.get("t") or [""])[0]
        if jeton:
            if self.w.jeton_valide(jeton):
                return self._rediriger("/", self.w.admettre())
            return self._page(403, PAGE_PERIME)
        if not self._connecte():
            return self._page(401, PAGE_REFUS)
        return self._page(200, PAGE)

    def _etat(self, requete):
        try:
            depuis = int((requete.get("depuis") or ["0"])[0])
            numero = int((requete.get("job") or ["0"])[0])
        except ValueError:
            depuis = numero = 0
        m = self.w.moteur
        self._json({"gemini": bool(m.cle_gemini()),
                    "travail": self.w.travail.instantane(depuis, numero)})

    def _telecharger(self):
        brut = self._corps(JSON_MAX)
        if brut is None:
            return
        try:
            donnees = json.loads(brut.decode("utf-8"))
            texte, mode = str(donnees.get("texte", "")), donnees.get("mode", "audio")
            qualite = str(donnees.get("qualite", "max"))
        except (ValueError, AttributeError):
            return self._erreur(400, "Requête illisible.")
        ok, message = self.w.travail.demarrer(texte, mode, qualite)
        if ok:   # le numéro dit au téléphone que ce téléchargement est le sien
            self._json({"ok": True, "numero": self.w.travail.numero})
        else:
            self._erreur(409, message)

    def _image(self):
        m = self.w.moteur
        brut = self._corps(m.IMAGE_MAX)
        if brut is None:
            return
        try:
            donnees, mime = m.verifier_image(brut)
        except m.ErreurGemini as e:
            return self._erreur(400, majuscule(str(e)) + ".")
        cle = m.cle_gemini()
        if not cle:
            return self._erreur(503, "La clé Gemini n'est pas configurée sur l'ordinateur.")
        if not self.w.limite_gemini.autoriser():
            return self._erreur(429, "Trop de lectures d'images : attends une minute.")
        journal = self.w.hote.journal
        journal(f"📱 Capture reçue ({len(donnees) // 1024} Ko) — lecture par Gemini…", "info")
        try:
            titres = m.lire_titres(donnees, mime, cle, m.modele_gemini())
        except m.ErreurGemini as e:
            journal(f"📱 ✘ Capture — {e}", "err")
            return self._erreur(502, majuscule(str(e)) + ".")
        except Exception as e:
            journal(f"📱 ✘ Capture — erreur inattendue ({type(e).__name__})", "err")
            return self._erreur(502, f"Erreur inattendue ({type(e).__name__}).")
        noms = [el.nom for el in m.preparer("\n".join(titres))]
        journal(f"📱 ✔ Capture — {len(noms)} titre(s) lu(s)", "ok")
        self._json({"titres": noms})

    def _fichier(self, p, nom, telecharger, type_=None):
        """Envoie le fichier `p` (plages comprises) sous le nom `nom`."""
        if p is None:
            return self._erreur(404, "Fichier introuvable.")
        try:
            taille = p.stat().st_size
            fichier = open(p, "rb")
        except OSError:
            return self._erreur(404, "Fichier introuvable.")
        with fichier:
            try:
                plage = lire_plage(self.headers.get("Range"), taille)
            except ValueError:
                return self._envoyer(416, b"", "text/plain",
                                     [("Content-Range", f"bytes */{taille}")])
            debut, fin = plage if plage else (0, taille - 1)
            type_ = type_ or EXTENSIONS[p.suffix.lower()][1]
            self.send_response(206 if plage else 200)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", str(max(0, fin - debut + 1)))
            self.send_header("Accept-Ranges", "bytes")
            if plage:
                self.send_header("Content-Range", f"bytes {debut}-{fin}/{taille}")
            if telecharger:
                ascii_ = re.sub(r'[^\w. -]', "_", nom, flags=re.ASCII)
                self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_}\"; "
                                 f"filename*=UTF-8''{urllib.parse.quote(nom)}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD" or taille == 0:
                return
            fichier.seek(debut)
            reste = fin - debut + 1
            while reste > 0 and self.w.vivant(self.server):
                bloc = fichier.read(min(MORCEAU, reste))
                if not bloc:
                    break
                self.wfile.write(bloc)
                reste -= len(bloc)


# -------------------------------------------------------------------- pages

def _svg_uri(svg):
    return "data:image/svg+xml," + urllib.parse.quote(svg)


# icône d'onglet : le SVG, et un PNG pour les navigateurs qui ne lisent pas le SVG
ICONES_PAGE = ('<link rel="icon" type="image/png" sizes="64x64" '
               f'href="data:image/png;base64,{habillage.ICONE_64}">'
               f'<link rel="icon" type="image/svg+xml" href="{_svg_uri(habillage.ICONE_SVG)}">')


def _page_simple(titre, texte):
    return f"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Walkman</title>{ICONES_PAGE}
<style>body{{font:18px/1.5 system-ui,sans-serif;margin:0;min-height:100vh;display:grid;
place-items:center;padding:24px;text-align:center;background:#eadcbc;color:#3a281a}}
@media(prefers-color-scheme:dark){{body{{background:#211812;color:#f3e6cc}}}}
h1{{font-size:1.4em;margin:.2em 0}}p{{max-width:28em;margin:.4em auto;opacity:.85}}</style></head>
<body><main><img src="{_svg_uri(habillage.ICONE_SVG)}" alt="" width="88" height="88">
<h1>{titre}</h1><p>{texte}</p></main></body></html>"""


PAGE_REFUS = _page_simple(
    "Walkman",
    "Scanne le QR code affiché sur l'ordinateur avec l'appareil photo du téléphone "
    "pour te connecter. Pas de QR code ? Allume le serveur avec le bouton « 📱 Serveur ».")
PAGE_PERIME = _page_simple(
    "Ce QR code ne marche plus",
    "Il a été remplacé par un nouveau. Scanne celui qui est affiché sur l'ordinateur.")

PAGE = r"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#6b4426" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#4a2f1d" media="(prefers-color-scheme: dark)">
<title>Walkman</title>__ICONES__
<style>
:root{--bg:#eadcbc;--carte:#f4e9cf;--fg:#3a281a;--doux:#6b543c;--bord:#c3a87a;--accent:#b0450e;
--sur:#fff8ea;--ok:#476b14;--err:#a8271a;--champ:#fbf6e8;--touche:#f6ecd4;--ombre:#a88a58;--bandeau:#6b4426;
--titre:Bahnschrift,"DIN Alternate","Roboto Condensed","Segoe UI",system-ui,sans-serif}
@media(prefers-color-scheme:dark){:root{--bg:#211812;--carte:#2e221a;--fg:#f3e6cc;--doux:#bba98a;
--bord:#5a432f;--accent:#f08a24;--sur:#22140a;--ok:#a9cf6a;--err:#ff8a70;--champ:#2a1f18;--touche:#43322a;
--ombre:#100a07;--bandeau:#4a2f1d}}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.page{max-width:640px;margin:0 auto;padding:0 16px calc(130px + env(safe-area-inset-bottom))}
header{display:flex;flex-direction:column;align-items:flex-end;gap:8px;padding:10px 0 6px}
.bandeau{align-self:stretch;margin:0;display:flex;justify-content:center;padding:6px 12px;background:var(--bandeau);
border:3px solid #1c110a;border-radius:10px}
.bandeau img{display:block;max-width:100%;height:auto}
.ico{display:inline-block;width:1.05em;height:1.05em;margin-right:.4em;vertical-align:-.16em;background:currentColor;
-webkit-mask:var(--m) center/contain no-repeat;mask:var(--m) center/contain no-repeat}
__CSS_ICONES__
.pastille{font-size:.8rem;padding:2px 10px;border-radius:99px;border:1px solid var(--bord);color:var(--doux);white-space:nowrap}
.pastille.ok{color:var(--ok);border-color:var(--ok)}.pastille.ko{color:var(--err);border-color:var(--err)}


h2{font:700 .95rem var(--titre);letter-spacing:.06em;margin:22px 0 8px;color:var(--doux)}
textarea{display:block;width:100%;min-height:150px;resize:vertical;padding:12px;border:1px solid var(--bord);
border-radius:6px;background:var(--champ);color:var(--fg);font:inherit}
textarea:focus{outline:2px solid var(--accent);outline-offset:1px}
.outils{display:grid;grid-template-columns:1fr auto;gap:8px;margin-top:8px}

/* boutons : des touches de magnétophone, qui s'enfoncent */
.btn{min-height:48px;padding:0 16px;border-radius:6px;border:1px solid var(--bord);border-bottom:5px solid var(--ombre);
background:var(--touche);color:var(--fg);font:600 1rem var(--titre);display:flex;align-items:center;justify-content:center;
cursor:pointer;text-decoration:none;-webkit-tap-highlight-color:transparent}
.btn:active{transform:translateY(3px);border-bottom-width:2px;margin-bottom:3px}
.btn.principal{width:100%;background:var(--accent);color:var(--sur);border-color:var(--accent);
border-bottom-color:var(--ombre);font-size:1.1rem}
.btn.petit{min-height:40px;padding:0 12px;font-size:.9rem}
.btn:disabled,.btn.desactive{opacity:.45;pointer-events:none}
.fichier-cache{position:absolute;width:1px;height:1px;opacity:0;overflow:hidden}

/* format : petit sélecteur, distinct des onglets et du bouton principal */
.format{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:6px}
.format label{position:relative}
.format input{position:absolute;opacity:0;inset:0;width:100%;height:100%;margin:0;z-index:1;cursor:pointer}
.format span{display:block;text-align:center;padding:10px 4px;font:600 1rem var(--titre);background:var(--touche);
border:1px solid var(--bord);border-bottom:5px solid var(--ombre);border-radius:6px}
.format input:checked+span{background:var(--accent);color:var(--sur);border-color:var(--accent);
border-bottom-color:var(--ombre)}
.format input:focus-visible+span{outline:2px solid var(--fg);outline-offset:2px}

/* qualité vidéo : se déplie sous le format quand MP4 est choisi */
.qualite{display:grid;grid-template-rows:0fr;opacity:0;transition:grid-template-rows .25s ease,opacity .2s ease}
.qualite.ouverte{grid-template-rows:1fr;opacity:1}
.qualite-int{overflow:hidden;min-height:0}
.qualite-titre{font-size:.8rem;color:var(--doux);margin:12px 2px 6px}
.qualites{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;padding:2px}
.qualites label{position:relative}
.qualites input{position:absolute;opacity:0;inset:0}
.qualites span{display:block;text-align:center;padding:9px 4px;border:1px solid var(--bord);border-radius:6px;
background:var(--carte);cursor:pointer;transition:background .15s,border-color .15s}
.qualites b{display:block;font:700 1rem var(--titre)}
.qualites.deux{grid-template-columns:1fr 1fr}
.qualites small{display:block;font-size:.72rem;color:var(--doux)}
.qualites i{display:block;font-style:normal;font-size:.68rem;color:var(--doux);margin-top:1px}
.qualites input:checked+span{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent)}
.qualites input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
@media(prefers-reduced-motion:reduce){.qualite{transition:none}}

.aide{font-size:.85rem;color:var(--doux);margin:8px 0 0}
#message{min-height:1.4em;margin:10px 0 0;font-size:.95rem}#message.err{color:var(--err)}#message.ok{color:var(--ok)}

.carte{background:var(--carte);border:1px solid var(--bord);border-radius:8px;padding:14px;margin-top:16px}
.carte-tete{display:flex;align-items:center;justify-content:space-between;gap:10px}
.carte-tete strong{font-size:1rem}
progress{display:block;width:100%;height:10px;margin:10px 0 6px;accent-color:var(--accent)}
.barre-globale{display:flex;align-items:center;gap:8px}.barre-globale progress{flex:1;min-width:0;margin:10px 0}
/* la bande passe d'une bobine à l'autre */
#barre{-webkit-appearance:none;appearance:none;height:10px;border:1px solid var(--bord);border-radius:5px;
overflow:hidden;background:var(--champ)}
#barre::-webkit-progress-bar{background:var(--champ)}#barre::-webkit-progress-value{background:var(--accent)}
#barre::-moz-progress-bar{background:var(--accent)}
.bobine{flex:none;width:18px;height:18px;background:var(--accent);
-webkit-mask:var(--bobine) center/contain no-repeat;mask:var(--bobine) center/contain no-repeat}
.bobine.droite{background:var(--doux)}
#barre-pct{font-variant-numeric:tabular-nums;font-weight:600;min-width:3.2em;text-align:right}
#morceaux{margin-top:10px}
.etape{background:var(--champ);border:1px solid var(--bord);border-radius:6px;padding:10px 12px;margin-bottom:8px}
.etape .nom{display:block;font-weight:600;overflow-wrap:anywhere}
.etape-txt{display:block;color:var(--doux);font-size:.85rem;margin-top:2px}
.etape-recu .etape-txt{color:var(--ok)}.etape-echec .etape-txt,.etape-erreur-envoi .etape-txt{color:var(--err)}
progress.mini{display:block;width:100%;height:6px;margin:8px 0 2px}
.etape-actions{display:flex;flex-wrap:wrap;gap:8px}.etape-actions:not(:empty){margin-top:8px}
details{margin-top:10px;font-size:.85rem;color:var(--doux)}
summary{cursor:pointer;min-height:32px;display:flex;align-items:center}
#journal{font:12px/1.5 ui-monospace,Consolas,monospace;max-height:35vh;overflow:auto;margin-top:6px}
#journal div{overflow-wrap:anywhere}.l-ok{color:var(--ok)}.l-err{color:var(--err)}.l-info{color:var(--doux)}

.liste{list-style:none;margin:0;padding:0}

/* tout enregistrer d'un coup */
.tout{margin:12px 0 4px;display:grid;gap:6px;justify-items:center}
.lien-zip{font-size:.85rem;color:var(--accent);padding:6px 10px;min-height:32px}
.etape-enregistre .etape-txt{color:var(--ok)}

/* captures d'écran : vignette + état, juste sous la liste */
.captures{display:grid;gap:8px;margin-top:10px}
.capture{display:grid;grid-template-columns:64px 1fr;gap:12px;align-items:start;background:var(--carte);
border:1px solid var(--bord);border-radius:12px;padding:8px}
.capture-ok{border-color:var(--ok)}.capture-err{border-color:var(--err)}
.vignette{padding:0;border:1px solid var(--bord);border-radius:8px;overflow:hidden;width:64px;height:96px;
background:var(--bg);cursor:zoom-in}
.vignette img{width:100%;height:100%;object-fit:cover;object-position:top;display:block}
.capture-info{min-width:0}
.capture-info strong{display:block;font-size:.95rem}
.capture-etat{display:block;font-size:.85rem;color:var(--doux);margin-top:2px;overflow-wrap:anywhere}
.capture-ok .capture-etat{color:var(--ok)}.capture-err .capture-etat{color:var(--err)}
.capture-lecture .capture-etat::before{content:"";display:inline-block;width:.8em;height:.8em;margin-right:6px;
vertical-align:-1px;border:2px solid var(--accent);border-right-color:transparent;border-radius:50%;
animation:tourne .8s linear infinite}
@keyframes tourne{to{transform:rotate(360deg)}}
@media(prefers-reduced-motion:reduce){.capture-lecture .capture-etat::before{animation:none}}
.capture-actions{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}

/* visionneuse plein écran */
#visionneuse{position:fixed;inset:0;z-index:10;background:rgba(0,0,0,.94);display:flex;flex-direction:column}
#visionneuse[hidden]{display:none!important}
.v-barre{display:flex;align-items:center;gap:10px;padding:calc(10px + env(safe-area-inset-top)) 16px 10px;color:#fff}
.v-barre strong{white-space:nowrap}
.v-astuce{flex:1;font-size:.8rem;color:#bbb;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.v-barre .btn{background:#43322a;color:#fff;border-color:#5a432f;border-bottom-color:#100a07}
.v-zone{flex:1;overflow:auto;-webkit-overflow-scrolling:touch;touch-action:pan-x pan-y pinch-zoom;
padding:0 8px calc(8px + env(safe-area-inset-bottom))}
#v-img{display:block;width:100%;height:auto;margin:0 auto;cursor:zoom-in}
#v-img.zoom{width:200%;max-width:none;cursor:zoom-out}
body.fige{overflow:hidden}

#lecteur{position:fixed;left:0;right:0;bottom:0;background:var(--carte);border-top:1px solid var(--bord);
padding:8px 16px calc(8px + env(safe-area-inset-bottom));display:none;z-index:2}
#lecteur.visible{display:block}
#lecteur .int{max-width:640px;margin:0 auto}
#lecteur p{margin:0 0 4px;font-size:.85rem;color:var(--doux);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#lecteur audio,#lecteur video{width:100%;display:none}#lecteur video{max-height:40vh;background:#000}
</style>
</head>
<body>
<div class="page">
<header><span id="lien" class="pastille">connexion…</span>
<h1 class="bandeau"><img src="data:image/png;base64,__BANDEAU__" width="334" height="96" alt="Walkman"></h1></header>
<div class="format" role="radiogroup" aria-label="Format">
  <label><input type="radio" name="mode" value="audio" checked><span><i class="ico ico-note"></i>Musique (MP3)</span></label>
  <label><input type="radio" name="mode" value="video"><span><i class="ico ico-film"></i>Vidéo (MP4)</span></label>
</div>
<div class="qualite" id="qualite-audio">
  <div class="qualite-int">
    <div class="qualite-titre">Qualité de la musique</div>
    <div class="qualites deux" role="radiogroup" aria-label="Qualité de la musique">
      <label><input type="radio" name="qualite_audio" value="sd"><span><b>SD</b><small>128 kbit/s · 44,1 kHz</small><i>≈ 1 Mo / min</i></span></label>
      <label><input type="radio" name="qualite_audio" value="hd" checked><span><b>HD</b><small>320 kbit/s · 48 kHz</small><i>≈ 2,4 Mo / min</i></span></label>
    </div>
  </div>
</div>
<div class="qualite" id="qualite-video">
  <div class="qualite-int">
    <div class="qualite-titre">Qualité de la vidéo</div>
    <div class="qualites" role="radiogroup" aria-label="Qualité de la vidéo">
      <label><input type="radio" name="qualite" value="480"><span><b>480p</b><small>Léger</small></span></label>
      <label><input type="radio" name="qualite" value="1080" checked><span><b>1080p</b><small>Full HD</small></span></label>
      <label><input type="radio" name="qualite" value="max"><span><b>Max</b><small>Jusqu'à 4K</small></span></label>
    </div>
  </div>
</div>
<section id="ajouter" class="actif">
  <h2>1. Ta liste</h2>
  <textarea id="liste" placeholder="Une ligne par morceau : « Artiste - Titre » ou un lien YouTube" autocapitalize="off" autocomplete="off" spellcheck="false"></textarea>
  <div class="outils">
    <label class="btn petit" id="btn-image" for="image"><i class="ico ico-photo"></i>Lire une capture d'écran</label>
    <button class="btn petit" id="vider" type="button">Vider</button>
  </div>
  <input type="file" id="image" class="fichier-cache" accept="image/*" multiple>
  <p class="aide" id="aide-gemini" hidden>Lecture des captures indisponible : la clé Gemini n’est pas configurée sur l’ordinateur (⚙ Paramètres › Gemini).</p>
  <div class="captures" id="captures" hidden aria-live="polite"></div>

  <h2>2. C'est parti</h2>
  <button class="btn principal" id="go" type="button"><i class="ico ico-down"></i>Télécharger sur ce téléphone</button>
  <p class="aide">L'ordinateur cherche et convertit les morceaux, puis chacun arrive tout seul dans les téléchargements de ce téléphone. Rien n'est gardé sur l'ordinateur.</p>
  <div id="message" role="status" aria-live="polite"></div>

  <div class="carte" id="suivi" hidden>
    <div class="carte-tete"><strong id="suivi-titre"></strong>
      <button class="btn petit" id="stop" type="button">Arrêter</button></div>
    <div class="barre-globale"><i class="bobine"></i><progress id="barre" value="0" max="1"></progress><i class="bobine droite"></i><span id="barre-pct">0 %</span></div>
    <div id="tout" class="tout" hidden>
      <button class="btn principal" id="tout-btn" type="button"></button>
      <a class="btn principal" id="tout-zip-principal" href="/envoi-tout.zip" download hidden></a>
      <a class="lien-zip" id="tout-zip" href="/envoi-tout.zip" download>ou tout en un seul fichier .zip</a>
    </div>
    <p class="aide" id="aide-envoi" hidden></p>
    <ul class="liste" id="morceaux"></ul>
    <details><summary>Détails</summary><div id="journal"></div></details>
  </div>
</section>

</div>

<div id="visionneuse" hidden role="dialog" aria-modal="true" aria-labelledby="v-titre">
  <div class="v-barre"><strong id="v-titre"></strong><span class="v-astuce">Pince ou touche pour zoomer</span>
    <button class="btn petit" id="v-fermer" type="button">✕ Fermer</button></div>
  <div class="v-zone"><img id="v-img" alt="Capture d’écran de la playlist"></div>
</div>

<div id="lecteur"><div class="int">
  <p id="lecteur-titre"></p>
  <audio id="audio" controls preload="metadata"></audio>
  <video id="video" controls playsinline preload="metadata"></video>
</div></div>

<script>
'use strict';
var $ = function (s) { return document.querySelector(s); };
function el(tag, cls, txt) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined) e.textContent = txt;
  return e;
}
var garde = {
  get: function (k, d) { try { return localStorage.getItem(k) || d; } catch (e) { return d; } },
  set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
};
var ANDROID = /android/i.test(navigator.userAgent);
var IOS = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
var numero = 0, suivant = 0, actif = false, timer = null, etaitActif = false;
var memoire = {
  get: function (k) { try { return JSON.parse(sessionStorage.getItem(k) || '{}'); } catch (e) { return {}; } },
  set: function (k, v) { try { sessionStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
};
var mesJobs = memoire.get('mesJobs');     // téléchargements lancés depuis CE téléphone
var envoyes = memoire.get('envoyes');     // « numéro:nom » déjà envoyés (pas deux fois après un rechargement)

function api(chemin, options) {
  var o = options || {};
  o.credentials = 'same-origin'; o.cache = 'no-store';
  return fetch(chemin, o).then(function (r) {
    if (r.status === 401) { location.reload(); throw new Error('Session terminée'); }
    return r.json().catch(function () { return {}; }).then(function (data) {
      if (!r.ok) throw new Error(data.erreur || ('Erreur ' + r.status));
      return data;
    });
  });
}
function post(chemin, corps, type) {
  return api(chemin, {method: 'POST', body: corps,
    headers: {'Content-Type': type || 'application/json', 'X-Walkman': '1'}});
}
function message(texte, genre) { var m = $('#message'); m.textContent = texte || ''; m.className = genre || ''; }
function pastille(ok) {
  var p = $('#lien'); p.textContent = ok ? 'connecté' : 'hors ligne'; p.className = 'pastille ' + (ok ? 'ok' : 'ko');
}
var joli = function (nom) { return nom.replace(/\.[^.]+$/, ''); };
var url = function (nom, base) { return (base || '/envoi/') + encodeURIComponent(nom); };

/* ---------- liste et format */
var zone = $('#liste');
zone.value = garde.get('liste', '');
zone.addEventListener('input', function () { garde.set('liste', zone.value); });
$('#vider').addEventListener('click', function () { zone.value = ''; garde.set('liste', ''); message(''); });
function mode() { return document.querySelector('input[name=mode]:checked').value; }
var choix = document.querySelector('input[name=mode][value="' + garde.get('mode', 'audio') + '"]');
if (choix) choix.checked = true;
document.querySelectorAll('input[name=mode]').forEach(function (r) {
  r.addEventListener('change', function () { garde.set('mode', mode()); majQualite(); });
});
/* qualité : un choix retenu par format (« qualite » = vidéo, « qualite_audio » = musique) */
function choisi(nom, defaut) { var q = document.querySelector('input[name=' + nom + ']:checked'); return q ? q.value : defaut; }
[['qualite', '1080'], ['qualite_audio', 'hd']].forEach(function (c) {
  var r = document.querySelector('input[name=' + c[0] + '][value="' + garde.get(c[0], c[1]) + '"]');
  if (r) r.checked = true;
  document.querySelectorAll('input[name=' + c[0] + ']').forEach(function (x) {
    x.addEventListener('change', function () { garde.set(c[0], choisi(c[0], c[1])); });
  });
});
function qualite() { return mode() === 'video' ? choisi('qualite', 'max') : choisi('qualite_audio', 'hd'); }
function majQualite() {
  var video = mode() === 'video';
  [['#qualite-video', video], ['#qualite-audio', !video]].forEach(function (c) {
    var q = $(c[0]);
    q.classList.toggle('ouverte', c[1]);
    q.inert = !c[1];                      // replié : ni focus ni lecteur d'écran
    q.setAttribute('aria-hidden', String(!c[1]));
  });
}
majQualite();

/* ---------- lancer / arrêter */
$('#go').addEventListener('click', function () {
  if (!zone.value.trim()) { message('Écris au moins un morceau dans la liste (étape 1).', 'err'); zone.focus(); return; }
  message('Envoi à l’ordinateur…');
  $('#go').disabled = true;
  post('/api/telecharger', JSON.stringify({texte: zone.value, mode: mode(), qualite: qualite()})).then(function (r) {
    mesJobs[r.numero] = true; memoire.set('mesJobs', mesJobs);
    message('C’est parti : chaque morceau arrivera sur ce téléphone dès qu’il est prêt.', 'ok');
    maintenant();
  }).catch(function (e) { message(e.message, 'err'); $('#go').disabled = actif; });
});
$('#stop').addEventListener('click', function () {
  post('/api/arreter', '{}').then(function () { message('Arrêt en cours…'); }).catch(function (e) { message(e.message, 'err'); });
});

/* ---------- réception sur le téléphone, avec barre de progression
   Le fichier est lu morceau par morceau (fetch) pour connaître l'avancement, puis
   enregistré sur le téléphone. Un seul envoi à la fois. */
var lignes = {}, dernier = null, jobMien = false;
var fileRecep = [], recepEnCours = false;
var TEXTES = {
  attente: 'En attente', prepa: 'Préparation sur l’ordinateur…', file: 'Prêt — en file pour l’envoi',
  envoi: 'Envoi vers ce téléphone', recu: '✔ Prêt — touche « Enregistrer »',
  enregistre: '✔ Enregistré sur ce téléphone', pret: 'Prêt',
  dispo: 'Déjà envoyé — « Enregistrer » pour le reprendre', echec: '✘ ', arrete: 'Arrêté',
  'erreur-envoi': '✘ Envoi interrompu'
};
var PARTS = {attente: 0, prepa: 0.25, file: 0.5, recu: 1, enregistre: 1, pret: 1, dispo: 1, echec: 1, arrete: 1,
  'erreur-envoi': 0.5};

function enregistrer(href, nom) {
  var a = document.createElement('a');
  a.href = href; a.download = nom; a.style.display = 'none';
  document.body.appendChild(a); a.click(); a.remove();
}
function bouton(texte, action) {
  var b = el('button', 'btn petit', texte); b.type = 'button';
  b.addEventListener('click', action);
  return b;
}
function ecouter(l) {
  jouer([{nom: l.fichier, base: '/envoi/', type: /\.(mp4|webm)$/i.test(l.fichier) ? 'video' : 'audio'}], 0);
}

function etat(l, nom, detail, p) {
  l.etat = nom;
  l.part = nom === 'envoi' ? 0.5 + 0.5 * (p || 0) : PARTS[nom];
  l.li.className = 'etape etape-' + nom;
  l.txt.textContent = TEXTES[nom] + (nom === 'echec' ? detail : '') +
    (nom === 'envoi' ? ' : ' + Math.round((p || 0) * 100) + ' %' : '');
  l.barre.hidden = !(nom === 'prepa' || nom === 'envoi');
  if (nom === 'prepa') l.barre.removeAttribute('value'); else l.barre.value = p || 0;
  if (nom !== 'envoi' || !l.actions.childNodes.length) {
    l.actions.textContent = '';
    if (nom === 'recu' || nom === 'enregistre') {
      l.actions.append(bouton(nom === 'recu' ? '💾 Enregistrer' : '💾 Encore', function () { sauver(l); }),
                       bouton('▶ Écouter', function () { ecouter(l); }));
    } else if (nom === 'pret' || nom === 'dispo') {
      var a = el('a', 'btn petit', '⬇ Enregistrer');
      a.href = url(l.fichier, '/envoi/') + '?dl=1'; a.setAttribute('download', l.fichier);
      l.actions.append(a, bouton('▶ Écouter', function () { ecouter(l); }));
    } else if (nom === 'erreur-envoi') {
      l.actions.append(bouton('↻ Réessayer', function () { recevoir(l); }));
    }
  }
  majGlobal();
}

function sauver(l) {
  enregistrer(l.blob, l.fichier);
  if (l.etat !== 'enregistre') etat(l, 'enregistre', '', 1);
}

/* « Tout enregistrer » : un seul geste. Sur Android et ordinateur, les fichiers déjà
   reçus partent l'un après l'autre (Chrome demande une fois d'autoriser plusieurs
   téléchargements). Sur iPhone, Safari n'accepte qu'un fichier par geste : le bouton
   télécharge alors un seul .zip préparé par l'ordinateur. */
function toutEnregistrer() {
  var prets = dernier.elements.map(function (nom) { return lignes[nom]; }).filter(function (l) {
    return l && l.blob && (l.etat === 'recu' || l.etat === 'enregistre');
  });
  var i = 0;
  (function suivant() {
    if (i >= prets.length) return;
    sauver(prets[i++]);
    setTimeout(suivant, 800);
  })();
}
$('#tout-btn').addEventListener('click', toutEnregistrer);

function majTout(t, recus) {
  var n = t.fichiers.length, zipPrincipal = IOS || !jobMien;
  $('#tout').hidden = n < 2 || (!zipPrincipal && recus < 2);
  $('#tout-btn').hidden = zipPrincipal;
  $('#tout-btn').textContent = '⬇ Tout enregistrer (' + recus + ')';
  $('#tout-zip-principal').hidden = !zipPrincipal;
  $('#tout-zip-principal').textContent = '⬇ Tout enregistrer (' + n + ') · .zip';
  $('#tout-zip').hidden = zipPrincipal;
}

function recevoir(l) {
  etat(l, 'file');
  fileRecep.push(l);
  suivantRecep();
}
function suivantRecep() {
  if (recepEnCours || !fileRecep.length) return;
  recepEnCours = true;
  var l = fileRecep.shift();
  etat(l, 'envoi', '', 0);
  fetch(url(l.fichier, '/envoi/'), {credentials: 'same-origin', cache: 'no-store'}).then(function (r) {
    if (r.status === 401) throw new Error('session terminée');
    if (!r.ok) throw new Error('erreur ' + r.status);
    var total = +r.headers.get('Content-Length') || 0, type = r.headers.get('Content-Type') || '';
    if (!r.body || !r.body.getReader) return r.blob();
    var lecteur = r.body.getReader(), bouts = [], recu = 0, vu = 0;
    function lire() {
      return lecteur.read().then(function (x) {
        if (x.done) return new Blob(bouts, {type: type});
        bouts.push(x.value); recu += x.value.length;
        var p = total ? recu / total : 0;
        if (p - vu >= 0.01) { vu = p; etat(l, 'envoi', '', p); }
        return lire();
      });
    }
    return lire();
  }).then(function (blob) {
    if (l.blob) URL.revokeObjectURL(l.blob);
    l.blob = URL.createObjectURL(blob);
    etat(l, 'recu', '', 1);   // enregistré d'un geste : « 💾 Enregistrer » ou « Tout enregistrer »
  }).catch(function () {
    etat(l, 'erreur-envoi', '', 0);
  }).then(function () {
    recepEnCours = false; suivantRecep();
  });
}

function construire(t) {
  Object.keys(lignes).forEach(function (k) { if (lignes[k].blob) URL.revokeObjectURL(lignes[k].blob); });
  lignes = {}; fileRecep = [];
  var ul = $('#morceaux'); ul.textContent = '';
  t.elements.forEach(function (nom) {
    var li = el('li', 'etape');
    var tete = el('div', 'etape-tete');
    tete.appendChild(el('span', 'nom', nom));
    var txt = el('small', 'etape-txt');
    var barre = el('progress', 'mini'); barre.max = 1;
    var actions = el('div', 'etape-actions');
    li.append(tete, txt, barre, actions);
    ul.appendChild(li);
    lignes[nom] = {li: li, txt: txt, barre: barre, actions: actions, etat: '', part: 0};
    etat(lignes[nom], 'attente');
  });
}

function majGlobal() {
  var t = dernier;
  if (!t) return;
  var n = t.elements.length, somme = 0, ok = 0, ko = 0, enCours = t.actif, recus = 0;
  t.elements.forEach(function (nom) {
    var l = lignes[nom];
    if (!l) return;
    somme += l.part || 0;
    if (l.etat === 'recu' || l.etat === 'enregistre' || l.etat === 'pret' || l.etat === 'dispo') ok++;
    if (l.blob && (l.etat === 'recu' || l.etat === 'enregistre')) recus++;
    if (l.etat === 'echec') ko++;
    if (l.etat === 'file' || l.etat === 'envoi') enCours = true;
  });
  var barre = $('#barre');
  barre.max = 1; barre.value = n ? somme / n : 0;
  $('#barre-pct').textContent = Math.round((n ? somme / n : 0) * 100) + ' %';
  var titre;
  if (enCours) titre = (jobMien ? 'Sur ce téléphone : ' : 'Téléchargement : ') + ok + ' / ' + n;
  else titre = ok ? '✔ ' + ok + ' morceau' + (ok > 1 ? 'x' : '') + (jobMien ? ' sur ce téléphone' : ' prêt' + (ok > 1 ? 's' : ''))
               : 'Aucun morceau téléchargé';
  if (!enCours && ko) titre += ' · ✘ ' + ko;
  $('#suivi-titre').textContent = titre;
  majTout(t, recus);
  var aide = $('#aide-envoi');
  aide.hidden = !(ok || enCours);
  aide.textContent = !jobMien
    ? 'Lancé depuis un autre appareil : « Enregistrer » pour récupérer un morceau ici.'
    : IOS
      ? 'Les fichiers vont dans l’app Fichiers › Téléchargements (Safari demande « Télécharger ? »). '
        + 'Pour le .zip : touche-le dans Fichiers, il se décompresse tout seul.'
      : 'Les fichiers vont dans les téléchargements du téléphone' + (ANDROID
        ? ' (si Chrome demande d’autoriser plusieurs téléchargements, accepte ; s’il dit « non sécurisé », touche « Conserver »).'
        : '.');
}

/* ---------- suivi du téléchargement */
function montrer(e) {
  var t = e.travail;
  if (t.numero !== numero) { $('#journal').textContent = ''; numero = t.numero; construire(t); }
  else if (Object.keys(lignes).length !== t.elements.length) construire(t);
  t.journal.forEach(function (l) { $('#journal').appendChild(el('div', 'l-' + l[0], l[1])); });
  suivant = t.suivant; actif = t.actif; dernier = t;
  jobMien = !!mesJobs[t.numero];

  $('#go').disabled = t.actif;
  $('#suivi').hidden = !(t.actif || t.termine);
  $('#stop').hidden = !t.actif;

  var fich = {}, ech = {};
  t.fichiers.forEach(function (f) { fich[f[0]] = f[1]; });
  t.echecs.forEach(function (x) { ech[x[0]] = x[1]; });
  t.elements.forEach(function (nom, i) {
    var l = lignes[nom];
    if (ech[nom]) {
      if (l.etat !== 'echec') etat(l, 'echec', ech[nom]);
    } else if (fich[nom]) {
      if (l.etat === 'attente' || l.etat === 'prepa') {
        l.fichier = fich[nom];
        var cle = t.numero + ':' + l.fichier;
        if (jobMien && !envoyes[cle]) {
          envoyes[cle] = true; memoire.set('envoyes', envoyes);
          recevoir(l);
        } else etat(l, jobMien ? 'dispo' : 'pret');
      }
    } else if (t.actif && i === t.fait) {
      if (l.etat !== 'prepa') etat(l, 'prepa');
    } else if (t.termine && !t.actif) {
      if (l.etat !== 'arrete') etat(l, 'arrete');
    }
  });
  majGlobal();

  if (etaitActif && !t.actif) message('');
  etaitActif = t.actif;

  var image = $('#btn-image');
  image.classList.toggle('desactive', !e.gemini);
  $('#aide-gemini').hidden = e.gemini;
}

function tick() {
  clearTimeout(timer);
  api('/api/etat?job=' + numero + '&depuis=' + suivant).then(function (e) {
    montrer(e); pastille(true);
    timer = setTimeout(tick, actif ? 1000 : 4000);
  }).catch(function () { pastille(false); timer = setTimeout(tick, 5000); });
}
function maintenant() { clearTimeout(timer); timer = setTimeout(tick, 150); }

/* ---------- captures d'écran → titres (Gemini, sur l'ordinateur)
   Chaque capture choisie s'affiche en vignette juste sous la liste, avec son état
   (lecture, titres ajoutés ou erreur). Toucher la vignette l'ouvre en grand pour
   comparer avec la liste. Les captures sont lues l'une après l'autre, dans l'ordre. */
var TYPES_OK = /^image\/(png|jpeg|webp)$/i;
var captures = [], fileCaptures = Promise.resolve();

function preparerImage(f) {
  // PNG/JPG/WEBP raisonnables : envoyés tels quels. Le reste (HEIC d'iPhone, photos
  // énormes) est redessiné en JPEG par le navigateur avant l'envoi.
  if (TYPES_OK.test(f.type) && f.size <= 5 * 1024 * 1024) return Promise.resolve(f);
  return new Promise(function (ok, ko) {
    var img = new Image(), u = URL.createObjectURL(f);
    img.onload = function () {
      var k = Math.min(1, 2400 / Math.max(img.naturalWidth, img.naturalHeight));
      var c = document.createElement('canvas');
      c.width = Math.max(1, Math.round(img.naturalWidth * k));
      c.height = Math.max(1, Math.round(img.naturalHeight * k));
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(u);
      c.toBlob(function (b) { if (b) ok(b); else ko(new Error('Image illisible.')); }, 'image/jpeg', 0.9);
    };
    img.onerror = function () {
      URL.revokeObjectURL(u);
      ko(new Error('Ce format d’image n’est pas lisible ici : choisis une capture d’écran (PNG ou JPG).'));
    };
    img.src = u;
  });
}

function ajouterTitres(titres) {
  var deja = {};
  zone.value.split('\n').forEach(function (l) { deja[l.trim().toLowerCase()] = true; });
  var neufs = titres.filter(function (t) { return !deja[t.toLowerCase()]; });
  if (neufs.length) {
    zone.value = (zone.value.replace(/\s+$/, '') + '\n' + neufs.join('\n')).trim() + '\n';
    garde.set('liste', zone.value);
  }
  return {neufs: neufs.length, doublons: titres.length - neufs.length};
}

function etatCapture(c, texte, genre) {
  c.etat.textContent = texte;
  c.carte.className = 'capture' + (genre ? ' capture-' + genre : '');
  c.relire.hidden = genre !== 'err';
}

function analyser(c) {
  var debut = Date.now();
  etatCapture(c, 'Lecture par Gemini…', 'lecture');
  var chrono = setInterval(function () {
    etatCapture(c, 'Lecture par Gemini… ' + Math.round((Date.now() - debut) / 1000) + ' s', 'lecture');
  }, 1000);
  return preparerImage(c.fichier).then(function (blob) {
    return post('/api/image', blob, blob.type || 'image/jpeg');
  }).then(function (r) {
    var n = ajouterTitres(r.titres);
    etatCapture(c, '✔ ' + n.neufs + ' titre' + (n.neufs > 1 ? 's' : '') + ' ajouté' + (n.neufs > 1 ? 's' : '') +
      ' à la liste' + (n.doublons ? ' (' + n.doublons + ' déjà dedans)' : '') + ' — vérifie-les avec la capture', 'ok');
    zone.scrollIntoView({block: 'center', behavior: 'smooth'});
  }).catch(function (e) {
    etatCapture(c, '✘ ' + e.message, 'err');
  }).then(function () { clearInterval(chrono); });
}

function lireCapture(f) {
  var c = {fichier: f, url: URL.createObjectURL(f), n: captures.length + 1};
  var carte = el('div', 'capture');
  var vignette = el('button', 'vignette'); vignette.type = 'button';
  vignette.setAttribute('aria-label', 'Voir la capture ' + c.n + ' en grand');
  var img = el('img'); img.src = c.url; img.alt = '';
  vignette.appendChild(img);
  vignette.addEventListener('click', function () { voir(c); });
  var info = el('div', 'capture-info');
  info.appendChild(el('strong', '', 'Capture ' + c.n));
  c.etat = el('small', 'capture-etat');
  info.appendChild(c.etat);
  var actions = el('div', 'capture-actions');
  actions.appendChild(bouton('🔍 Voir', function () { voir(c); }));
  c.relire = bouton('↻ Relire', function () { fileCaptures = fileCaptures.then(function () { return analyser(c); }); });
  actions.appendChild(c.relire);
  actions.appendChild(bouton('✕', function () {
    carte.remove(); URL.revokeObjectURL(c.url);
    captures = captures.filter(function (x) { return x !== c; });
    $('#captures').hidden = !captures.length;
  }));
  actions.lastChild.setAttribute('aria-label', 'Retirer la capture ' + c.n);
  info.appendChild(actions);
  carte.append(vignette, info);
  c.carte = carte;
  captures.push(c);
  $('#captures').appendChild(carte);
  $('#captures').hidden = false;
  etatCapture(c, 'En attente…', 'lecture');
  fileCaptures = fileCaptures.then(function () { return analyser(c); });
}

$('#image').addEventListener('change', function (ev) {
  var fichiers = Array.prototype.slice.call(ev.target.files || []);
  fichiers.forEach(lireCapture);
  setTimeout(function () { ev.target.value = ''; }, 0);   // pour pouvoir rechoisir la même image
});

/* ---------- visionneuse plein écran (pincer pour zoomer, toucher pour agrandir) */
var dernierFocus = null;
function voir(c) {
  dernierFocus = document.activeElement;
  var v = $('#visionneuse'), img = $('#v-img');
  img.src = c.url; img.classList.remove('zoom');
  $('#v-titre').textContent = 'Capture ' + c.n;
  v.hidden = false; document.body.classList.add('fige');
  $('#v-fermer').focus();
}
function fermerVisionneuse() {
  $('#visionneuse').hidden = true; document.body.classList.remove('fige');
  if (dernierFocus) dernierFocus.focus();
}
$('#v-fermer').addEventListener('click', fermerVisionneuse);
$('#v-img').addEventListener('click', function () { this.classList.toggle('zoom'); });
document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !$('#visionneuse').hidden) fermerVisionneuse(); });

/* ---------- lecteur */
var fileLecture = [], courant = -1;
function marquer() {
  var nom = fileLecture[courant] ? fileLecture[courant].nom : null;
  var base = fileLecture[courant] ? fileLecture[courant].base : null;
  document.querySelectorAll('.morceau').forEach(function (li) {
    li.classList.toggle('joue', li.dataset.nom === nom && li.dataset.base === String(base));
  });
}
function jouer(liste, i) {
  if (i < 0 || i >= liste.length) return;
  fileLecture = liste; courant = i;
  var f = liste[i], audio = $('#audio'), video = $('#video');
  var lui = f.type === 'video' ? video : audio, autre = f.type === 'video' ? audio : video;
  autre.pause(); autre.removeAttribute('src'); autre.load(); autre.style.display = 'none';
  lui.style.display = 'block';
  lui.src = url(f.nom, f.base);
  var p = lui.play(); if (p && p.catch) p.catch(function () {});
  $('#lecteur-titre').textContent = joli(f.nom);
  $('#lecteur').classList.add('visible');
  marquer();
}
[$('#audio'), $('#video')].forEach(function (m) { m.addEventListener('ended', function () { jouer(fileLecture, courant + 1); }); });

tick();
</script>
</body>
</html>
"""


def _css_icones():
    """Les pictogrammes et la bobine, en masques CSS : ils prennent la couleur du texte."""
    def variable(classe, nom, corps):
        svg = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' "
               f"stroke-width='2' stroke-linecap='round' stroke-linejoin='round'>{corps}</svg>")
        return f'.{classe}{{--{nom}:url("{_svg_uri(svg)}")}}'

    regles = [variable(f"ico-{n}", "m", f"<path d='{d}'/>") for n, d in habillage.TRACES.items()]
    # bobine à six dents : un anneau et six rayons, le centre reste transparent
    rayons = "".join(f"<path d='M12 5.5v4' transform='rotate({a} 12 12)' stroke-width='2.6'/>"
                     for a in range(0, 360, 60))
    regles.append(variable("bobine", "bobine", "<circle cx='12' cy='12' r='9' stroke-width='5'/>" + rayons))
    return "\n".join(regles)


for _repere, _valeur in (("__ICONES__", ICONES_PAGE), ("__CSS_ICONES__", _css_icones()),
                         ("__BANDEAU__", habillage.BANDEAU_TEL)):
    PAGE = PAGE.replace(_repere, _valeur)

