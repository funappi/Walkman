"""Tests du serveur du téléphone : vrai serveur sur 127.0.0.1 (port libre), vrai module
telechargeur, mais ni yt-dlp ni Gemini : Telechargeur et lire_titres sont remplacés."""
import http.client
import json
import threading
import time
from http.cookies import SimpleCookie

import pytest

import serveur

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class Hote:
    def __init__(self, dossier):
        self.d, self.lock, self.lignes = dossier, threading.Lock(), []

    def dossier(self):
        return str(self.d)

    def outils(self):
        return {"ytdlp": "yt-dlp", "ffmpeg": None}

    def filtres(self, mode):
        return None

    def journal(self, texte, tag="info"):
        self.lignes.append((tag, texte))

    def reserver(self):
        return self.lock.acquire(blocking=False)

    def liberer(self):
        self.lock.release()


class Client:
    """Un « téléphone » : garde son cookie, n'a pas de redirection automatique."""

    def __init__(self, srv):
        self.srv, self.cookie = srv, None

    def requete(self, methode, chemin, corps=None, entetes=None, cookie=True):
        h = dict(entetes or {})
        if cookie and self.cookie:
            h["Cookie"] = f"walkman={self.cookie}"
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        try:
            c.request(methode, chemin, body=corps, headers=h)
            r = c.getresponse()
            return r.status, r, r.read()
        finally:
            c.close()

    def get(self, chemin, **kw):
        return self.requete("GET", chemin, **kw)

    def post(self, chemin, objet=None, brut=None, type_="application/json", walkman=True):
        corps = brut if brut is not None else json.dumps(objet or {}).encode()
        h = {"Content-Type": type_}
        if walkman:
            h["X-Walkman"] = "1"
        return self.requete("POST", chemin, corps, h)

    def rejoindre(self):
        jeton = self.srv.jeton
        statut, r, _ = self.requete("GET", f"/?t={jeton}", cookie=False)
        assert statut == 303, statut
        self.cookie = SimpleCookie(r.getheader("Set-Cookie"))["walkman"].value
        return self


@pytest.fixture
def hote(tmp_path):
    return Hote(tmp_path)


@pytest.fixture
def srv(moteur, hote, monkeypatch):
    monkeypatch.setattr(moteur, "cle_gemini", lambda: "cle-bidon")
    s = serveur.ServeurWeb(moteur, hote, port=0, ecoute="127.0.0.1",
                           racine=hote.d / "envois")
    s.demarrer()
    yield s
    s.arreter()


# ---------------------------------------------------------------- accès

def test_sans_jeton_tout_est_refuse(srv):
    c = Client(srv)
    assert c.get("/")[0] == 401
    assert c.get("/api/etat")[0] == 401
    assert c.post("/api/arreter")[0] == 401


def test_mauvais_jeton(srv):
    statut, _, corps = Client(srv).get("/?t=pas-le-bon", cookie=False)
    assert statut == 403
    assert "ne marche plus" in corps.decode()


def test_bon_jeton_donne_un_cookie_http_only_et_laisse_entrer(srv):
    c = Client(srv)
    statut, r, _ = c.requete("GET", f"/?t={srv.jeton}", cookie=False)
    assert statut == 303 and r.getheader("Location") == "/"
    cookie = r.getheader("Set-Cookie")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    c.cookie = SimpleCookie(cookie)["walkman"].value
    assert c.get("/")[0] == 200
    assert c.get("/api/etat")[0] == 200


def test_la_page_ne_contient_jamais_la_cle_ni_le_jeton(srv):
    c = Client(srv).rejoindre()
    page = c.get("/")[2].decode()
    etat = c.get("/api/etat")[2].decode()
    for texte in (page, etat):
        assert "cle-bidon" not in texte and srv.jeton not in texte


def test_nouveau_jeton_deconnecte_et_invalide_l_ancien_lien(srv):
    c = Client(srv).rejoindre()
    ancien = srv.jeton
    srv.nouveau_jeton()
    assert srv.jeton != ancien
    assert c.get("/api/etat")[0] == 401
    assert Client(srv).get(f"/?t={ancien}", cookie=False)[0] == 403


def test_la_session_expire_cote_serveur_apres_la_duree_du_cookie(srv):
    c = Client(srv).rejoindre()
    assert c.get("/api/etat")[0] == 200
    assert c.cookie in srv._admission
    srv._admission[c.cookie] -= serveur.COOKIE_DUREE + 1   # admis il y a plus de 12 h
    assert c.get("/api/etat")[0] == 401
    assert c.cookie not in srv._admission and srv.nb_appareils() == 0
    c2 = Client(srv).rejoindre()                            # un nouveau scan du QR code refonctionne
    assert c2.get("/api/etat")[0] == 200


def test_longueur_en_chiffres_unicode_refusee(srv):
    s = Client(srv).rejoindre()
    statut, _, _ = s.requete("POST", "/api/arreter", b"{}", {"Content-Type": "application/json", "X-Walkman": "1", "Content-Length": "\u00b2"})
    assert statut == 411   # « ² » est un chiffre pour str.isdigit() mais pas pour int()


def test_arreter_coupe_tout_et_le_prochain_demarrage_a_un_jeton_neuf(moteur, hote):
    s = serveur.ServeurWeb(moteur, hote, port=0, ecoute="127.0.0.1",
                           racine=hote.d / "envois")
    s.demarrer()
    premier, port = s.jeton, s.port
    c = Client(s).rejoindre()
    assert s.nb_appareils() == 1
    s.arreter()
    assert not s.actif and s.jeton is None and s.nb_appareils() == 0
    with pytest.raises(OSError):
        http.client.HTTPConnection("127.0.0.1", port, timeout=2).request("GET", "/")
    s.demarrer()
    try:
        assert s.jeton and s.jeton != premier
        assert c.get("/api/etat")[0] == 401   # l'ancien cookie ne vaut plus rien
    finally:
        s.arreter()


def test_post_sans_en_tete_walkman_refuse(srv):
    c = Client(srv).rejoindre()
    assert c.post("/api/arreter", walkman=False)[0] == 401
    assert c.post("/api/arreter")[0] == 200


def test_le_port_pris_est_evite(moteur, hote):
    a = serveur.ServeurWeb(moteur, hote, port=0, ecoute="127.0.0.1",
                           racine=hote.d / "envois")
    a.demarrer()
    b = serveur.ServeurWeb(moteur, hote, port=a.port, ecoute="127.0.0.1")
    try:
        b.demarrer()
        assert b.port != a.port       # Windows : pas de partage du port
    finally:
        b.arreter()
        a.arreter()


# ------------------------------------------------- fichiers envoyés au téléphone

def test_le_telephone_n_a_aucun_acces_aux_fichiers_de_l_ordinateur(srv, tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"1" * 10)
    c = Client(srv).rejoindre()
    for chemin in ("/api/bibliotheque", "/fichier/a.mp3", "/fichier/a.mp3?dl=1"):
        assert c.get(chemin)[0] == 404
    assert b"bibliotheque" not in c.get("/")[2] and b"/fichier/" not in c.get("/")[2]


@pytest.mark.parametrize("chemin", [
    "/envoi/secret.txt", "/envoi/..%2Fsecret.mp3", "/envoi/..%5Csecret.mp3",
    "/envoi/%2e%2e/%2e%2e/secret.mp3", "/envoi/a.mp3:flux", "/envoi/", "/envoi/inconnu.mp3"])
def test_aucun_chemin_ne_sort_du_dossier_d_envoi(srv, tmp_path, chemin):
    envoi = tmp_path / "envoi"
    envoi.mkdir()
    (envoi / "secret.txt").write_text("non")
    (tmp_path / "secret.mp3").write_bytes(b"hors du dossier")
    (envoi / "a.mp3").write_bytes(b"1" * 10)
    srv.travail.dossier = str(envoi)
    c = Client(srv).rejoindre()
    statut, _, corps = c.get(chemin)
    assert statut == 404 and b"hors du dossier" not in corps


def test_fichier_complet_plage_et_telechargement(srv, tmp_path):
    donnees = bytes(range(256)) * 4        # 1024 octets
    (tmp_path / "Ça - é.mp3").write_bytes(donnees)
    srv.travail.dossier = str(tmp_path)
    c = Client(srv).rejoindre()
    chemin = "/envoi/%C3%87a%20-%20%C3%A9.mp3"

    statut, r, corps = c.get(chemin)
    assert statut == 200 and corps == donnees
    assert r.getheader("Content-Type") == "audio/mpeg" and r.getheader("Accept-Ranges") == "bytes"

    statut, r, corps = c.requete("GET", chemin, entetes={"Range": "bytes=10-19"}, cookie=True)
    assert statut == 206 and corps == donnees[10:20]
    assert r.getheader("Content-Range") == "bytes 10-19/1024"

    statut, _, corps = c.requete("GET", chemin, entetes={"Range": "bytes=-5"})
    assert statut == 206 and corps == donnees[-5:]
    statut, _, corps = c.requete("GET", chemin, entetes={"Range": "bytes=1000-"})
    assert statut == 206 and corps == donnees[1000:]
    statut, r, _ = c.requete("GET", chemin, entetes={"Range": "bytes=5000-"})
    assert statut == 416 and r.getheader("Content-Range") == "bytes */1024"

    statut, r, _ = c.get(chemin + "?dl=1")
    assert statut == 200
    assert "attachment" in r.getheader("Content-Disposition")
    assert "UTF-8''%C3%87a%20-%20%C3%A9.mp3" in r.getheader("Content-Disposition")


def test_lire_plage():
    assert serveur.lire_plage(None, 100) is None
    assert serveur.lire_plage("bytes=0-9", 100) == (0, 9)
    assert serveur.lire_plage("bytes=90-", 100) == (90, 99)
    assert serveur.lire_plage("bytes=-10", 100) == (90, 99)
    assert serveur.lire_plage("bytes=50-5000", 100) == (50, 99)
    assert serveur.lire_plage("bytes=0-1,5-6", 100) is None     # plusieurs plages : on envoie tout
    assert serveur.lire_plage("n'importe quoi", 100) is None
    for mauvais in ("bytes=100-", "bytes=9-3"):
        with pytest.raises(ValueError):
            serveur.lire_plage(mauvais, 100)


# ----------------------------------------------------------- téléchargement

class FauxTelechargeur:
    """Termine quand `liberer` est levé ; le 2e titre échoue."""
    liberer = threading.Event()
    arretes = []
    qualites = []

    def __init__(self, outils, dossier, mode, filtres=None, qualite=None):
        self.stop = threading.Event()
        self.dossier = dossier
        FauxTelechargeur.qualites.append((mode, qualite))
        self.mode = mode

    def arreter(self):
        self.stop.set()
        FauxTelechargeur.arretes.append(True)

    def telecharger_tout(self, items, rappel):
        ok, echecs = 0, []
        for i, el in enumerate(items, 1):
            rappel("debut", i, len(items), el.nom)
            while not (FauxTelechargeur.liberer.is_set() or self.stop.is_set()):
                time.sleep(0.01)
            if self.stop.is_set():
                rappel("arret", el.nom)
                break
            if i == 2:
                echecs.append((el.nom, "aucun résultat trouvé"))
                rappel("echec", el.nom, "aucun résultat trouvé")
            else:
                ok += 1
                chemin = f"{self.dossier}/{el.nom}.mp3"
                with open(chemin, "wb") as f:
                    f.write(el.nom.encode())
                rappel("ok", el.nom, chemin)
            rappel("progres", i)
        return ok, echecs, len(items)


@pytest.fixture
def faux(moteur, monkeypatch):
    FauxTelechargeur.liberer = threading.Event()
    FauxTelechargeur.arretes = []
    FauxTelechargeur.qualites = []
    monkeypatch.setattr(moteur, "Telechargeur", FauxTelechargeur)
    monkeypatch.setattr(moteur, "ecrire_echecs", lambda d, e: None)
    yield FauxTelechargeur
    FauxTelechargeur.liberer.set()


def attendre(condition, delai=5):
    fin = time.time() + delai
    while time.time() < fin:
        if condition():
            return True
        time.sleep(0.02)
    return False


def etat(c, job=0, depuis=0):
    return json.loads(c.get(f"/api/etat?job={job}&depuis={depuis}")[2])["travail"]


def test_telechargement_de_bout_en_bout(srv, hote, faux):
    c = Client(srv).rejoindre()
    statut, _, corps = c.post("/api/telecharger", {"texte": "1. A - un\nB - deux\n\nC - trois", "mode": "video"})
    assert statut == 200, corps
    t = etat(c)
    assert t["actif"] and t["total"] == 3 and t["mode"] == "video"
    assert not hote.reserver()                      # la fenêtre est tenue à l'écart
    statut, _, corps = c.post("/api/telecharger", {"texte": "D - quatre"})
    assert statut == 409 and "déjà en cours" in json.loads(corps)["erreur"]

    faux.liberer.set()
    assert attendre(lambda: etat(c)["termine"])
    t = etat(c)
    assert (t["reussis"], t["fait"], t["echecs"]) == (2, 3, [["B - deux", "aucun résultat trouvé"]])
    assert t["fichiers"] == [["A - un", "A - un.mp3"], ["C - trois", "C - trois.mp3"]]
    assert t["elements"] == ["A - un", "B - deux", "C - trois"]
    assert [l[0] for l in t["journal"]][:3] == ["ok", "err", "ok"]
    assert hote.reserver()                          # libéré à la fin
    hote.liberer()
    assert any("A - un" in texte and texte.startswith("📱") for _, texte in hote.lignes)

    # le journal se lit par morceaux
    apres = etat(c, job=t["numero"], depuis=t["suivant"] - 1)
    assert len(apres["journal"]) == 1


def test_liste_vide_trop_longue_et_fenetre_occupee(srv, hote, faux):
    c = Client(srv).rejoindre()
    assert c.post("/api/telecharger", {"texte": "  \n# commentaire\n"})[0] == 409
    trop = "\n".join(f"Titre {i}" for i in range(serveur.MAX_ELEMENTS + 1))
    statut, _, corps = c.post("/api/telecharger", {"texte": trop})
    assert statut == 409 and "Trop de lignes" in json.loads(corps)["erreur"]
    assert c.post("/api/telecharger", brut=b"pas du json")[0] == 400

    assert hote.reserver()                          # la fenêtre télécharge déjà
    assert c.post("/api/telecharger", {"texte": "A - un"})[0] == 409
    hote.liberer()
    assert c.post("/api/telecharger", {"texte": "A - un"})[0] == 200


def test_arreter_coupe_le_telechargement(srv, hote, faux):
    c = Client(srv).rejoindre()
    assert c.post("/api/telecharger", {"texte": "A - un\nB - deux"})[0] == 200
    assert c.post("/api/arreter")[0] == 200
    assert attendre(lambda: etat(c)["termine"])
    assert faux.arretes and etat(c)["reussis"] == 0
    assert hote.reserver()
    hote.liberer()


def test_eteindre_le_serveur_arrete_le_telechargement_du_telephone(moteur, hote, faux):
    s = serveur.ServeurWeb(moteur, hote, port=0, ecoute="127.0.0.1",
                           racine=hote.d / "envois")
    s.demarrer()
    c = Client(s).rejoindre()
    assert c.post("/api/telecharger", {"texte": "A - un\nB - deux"})[0] == 200
    s.arreter()
    assert attendre(lambda: faux.arretes)
    assert attendre(lambda: hote.lock.acquire(blocking=False))     # réservation rendue


def test_mode_inconnu_devient_audio(srv, faux):
    c = Client(srv).rejoindre()
    c.post("/api/telecharger", {"texte": "A - un", "mode": "../../etc"})
    assert etat(c)["mode"] == "audio"


# ------------------------------------------------------------------- Gemini

def test_lecture_d_image(srv, moteur, monkeypatch):
    vus = []
    monkeypatch.setattr(moteur, "lire_titres", lambda d, mime, cle, modele: vus.append((mime, cle)) or
                        ["1. Daft Punk - One More Time", "Stromae - Alors on danse", "Daft Punk - One More Time"])
    c = Client(srv).rejoindre()
    statut, _, corps = c.post("/api/image", brut=PNG, type_="image/png")
    assert statut == 200
    assert json.loads(corps)["titres"] == ["Daft Punk - One More Time", "Stromae - Alors on danse"]
    assert vus == [("image/png", "cle-bidon")]      # la clé sert côté ordinateur seulement
    assert b"cle-bidon" not in corps


def test_image_invalide_trop_lourde_ou_sans_cle(srv, moteur, monkeypatch):
    monkeypatch.setattr(moteur, "lire_titres", lambda *a: ["A - x"])
    c = Client(srv).rejoindre()
    statut, _, corps = c.post("/api/image", brut=b"ceci n'est pas une image")
    assert statut == 400 and "PNG, JPG, WEBP" in json.loads(corps)["erreur"]
    assert c.post("/api/image", brut=PNG + b"0" * moteur.IMAGE_MAX)[0] == 413
    monkeypatch.setattr(moteur, "cle_gemini", lambda: None)
    statut, _, corps = c.post("/api/image", brut=PNG)
    assert statut == 503 and "clé Gemini" in json.loads(corps)["erreur"]
    assert json.loads(c.get("/api/etat")[2])["gemini"] is False


def test_erreur_gemini_traduite_sans_la_cle(srv, moteur, monkeypatch):
    def echec(*a):
        raise moteur.ErreurGemini("quota Gemini dépassé (429) — attends un peu")
    monkeypatch.setattr(moteur, "lire_titres", echec)
    c = Client(srv).rejoindre()
    statut, _, corps = c.post("/api/image", brut=PNG)
    assert statut == 502 and json.loads(corps)["erreur"].startswith("Quota Gemini dépassé")
    monkeypatch.setattr(moteur, "lire_titres", lambda *a: 1 / 0)
    statut, _, corps = c.post("/api/image", brut=PNG)
    assert statut == 502 and "ZeroDivisionError" in json.loads(corps)["erreur"]


def test_limite_de_lectures_d_images(srv, moteur, monkeypatch):
    monkeypatch.setattr(moteur, "lire_titres", lambda *a: ["A - x"])
    c = Client(srv).rejoindre()
    codes = [c.post("/api/image", brut=PNG)[0] for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]


def test_limite_debit():
    l = serveur.LimiteDebit(2, 0.2)
    assert l.autoriser() and l.autoriser() and not l.autoriser()
    time.sleep(0.25)
    assert l.autoriser()


# ---------------------------------------------------------- côté ordinateur

def test_filtres_depuis_la_config(moteur):
    f = moteur.filtres_depuis_cfg({}, "audio")
    assert (f.duree_max, f.duree_min, f.eviter, f.liens) == (10, 30, True, False)
    f = moteur.filtres_depuis_cfg({"duree_video": 45, "duree_min": 5, "eviter": False, "liens_aussi": True}, "video")
    assert (f.duree_max, f.duree_min, f.eviter, f.liens) == (45, 5, False, True)
    assert moteur.filtres_depuis_cfg({"filtres_duree": False, "eviter": False}, "audio") is None
    f = moteur.filtres_depuis_cfg({"filtres_duree": False}, "audio")
    assert (f.duree_max, f.duree_min, f.eviter) == (0, 0, True)
    assert moteur.filtres_depuis_cfg({"duree_audio": "beaucoup"}, "audio").duree_max == 10


def test_gemini_reessaie_sur_503_mais_pas_sur_429(moteur, monkeypatch):
    import io
    import urllib.error
    monkeypatch.setattr(moteur.time, "sleep", lambda s: None)

    def faire(codes):
        suite = iter(codes)

        class Rep(io.BytesIO):
            __enter__ = lambda self: self
            __exit__ = lambda self, *a: None

        def urlopen(req, timeout=0):
            code = next(suite)
            if code == 200:
                return Rep(b'{"ok": true}')
            raise urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b"{}"))
        monkeypatch.setattr(moteur.urllib.request, "urlopen", urlopen)

    faire([503, 503, 200])
    assert moteur.appeler_gemini({}, "k", "m") == {"ok": True}
    faire([503, 503, 503])
    with pytest.raises(moteur.ErreurGemini, match="indisponible"):
        moteur.appeler_gemini({}, "k", "m")
    faire([429, 200])
    with pytest.raises(moteur.ErreurGemini, match="quota"):
        moteur.appeler_gemini({}, "k", "m")


def test_qr_code_decrit_bien_le_lien(moteur):
    pytest.importorskip("segno")
    lien = "http://192.168.1.50:8765/?t=abcdefghijklmnopqrstuv"
    m = moteur.matrice_qr(lien)
    assert len(m) == len(m[0]) and set(sum(m, [])) == {0, 1}
    import segno
    assert m == [list(r) for r in segno.make(lien, error="m", micro=False).matrix]


def test_ip_locale_est_une_adresse():
    ip = serveur.ip_locale()
    assert len(ip.split(".")) == 4 and all(0 <= int(p) <= 255 for p in ip.split("."))


def test_le_telephone_recoit_les_fichiers_et_l_ordinateur_ne_garde_rien(srv, hote, faux, tmp_path):
    faux.liberer.set()
    c = Client(srv).rejoindre()
    statut, _, corps = c.post("/api/telecharger", {"texte": "A - un\nB - deux"})
    assert statut == 200 and json.loads(corps)["numero"] == srv.travail.numero
    assert attendre(lambda: etat(c)["termine"])
    premier = srv.travail.dossier
    assert premier.startswith(str(tmp_path / "envois"))

    statut, r, corps = c.get("/envoi/A%20-%20un.mp3?dl=1")
    assert statut == 200 and corps == b"A - un" and "attachment" in r.getheader("Content-Disposition")
    # rien dans la musique de l'ordinateur
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".mp3"]
    assert c.get("/fichier/A%20-%20un.mp3")[0] == 404
    assert c.get("/envoi/..%2F..%2Fsecret.mp3")[0] == 404

    # le téléchargement suivant efface le précédent
    assert c.post("/api/telecharger", {"texte": "C - trois"})[0] == 200
    assert attendre(lambda: etat(c)["termine"] and etat(c)["fichiers"] == [["C - trois", "C - trois.mp3"]])
    assert not __import__("os").path.exists(premier)
    assert c.get("/envoi/A%20-%20un.mp3")[0] == 404

    # éteindre efface tout
    dernier = srv.travail.dossier
    srv.arreter()
    assert not __import__("os").path.exists(dernier)


def test_sans_telechargement_rien_a_recevoir(srv):
    c = Client(srv).rejoindre()
    assert c.get("/envoi/x.mp3")[0] == 404


@pytest.mark.parametrize("mode, qualite, attendu", [
    ("video", "480", ("video", "480")), ("video", "1080", ("video", "1080")),
    ("video", "max", ("video", None)), ("video", "8000", ("video", None)),
    ("audio", "1080", ("audio", None)), ("audio", "sd", ("audio", "sd")),
    ("audio", "hd", ("audio", "hd")), ("audio", "ultra", ("audio", None)), ("video", "sd", ("video", None))])
def test_qualite_transmise(srv, faux, mode, qualite, attendu):
    faux.liberer.set()
    c = Client(srv).rejoindre()
    assert c.post("/api/telecharger", {"texte": "A - un", "mode": mode, "qualite": qualite})[0] == 200
    assert faux.qualites == [attendu]


def test_commande_yt_dlp_selon_la_qualite(moteur):
    el = moteur.Element("A - un", "ytsearch1:A - un")
    outils = {"ytdlp": "yt-dlp", "ffmpeg": None}
    for q in ("480", "1080"):
        cmd = moteur.construire_cmd(outils, el, "d", "video", None, q)
        assert cmd[cmd.index("-S") + 1] == f"res:{q},vcodec:h264,ext:mp4:m4a"
        assert cmd[cmd.index("-f") + 1] == "bv*+ba/b" and "--merge-output-format" in cmd
    for q in (None, "max"):
        cmd = moteur.construire_cmd(outils, el, "d", "video", None, q)
        assert "-S" not in cmd and cmd[cmd.index("-f") + 1].startswith("bv*[ext=mp4]")
    assert "-S" not in moteur.construire_cmd(outils, el, "d", "audio", None, "480")


@pytest.mark.parametrize("qualite, debit, frequence", [
    ("sd", "128K", "44100"), ("hd", "320K", "48000"), (None, "0", None), ("480", "0", None)])
def test_commande_yt_dlp_qualite_musique(moteur, qualite, debit, frequence):
    el = moteur.Element("A - un", "ytsearch1:A - un")
    cmd = moteur.construire_cmd({"ytdlp": "yt-dlp", "ffmpeg": None}, el, "d", "audio", None, qualite)
    assert cmd[cmd.index("--audio-quality") + 1] == debit
    if frequence:
        assert cmd[cmd.index("--postprocessor-args") + 1] == f"ExtractAudio+ffmpeg_o:-ar {frequence}"
    else:
        assert "--postprocessor-args" not in cmd


def test_tout_en_un_zip(srv, hote, faux, tmp_path):
    import io
    import zipfile
    faux.liberer.set()
    c = Client(srv).rejoindre()
    assert c.get("/envoi-tout.zip")[0] == 404                   # rien encore
    assert c.post("/api/telecharger", {"texte": "Ça - un\nB - deux\nC - trois"})[0] == 200
    assert attendre(lambda: etat(c)["termine"])
    statut, r, corps = c.get("/envoi-tout.zip")
    assert statut == 200 and r.getheader("Content-Type") == "application/zip"
    assert "attachment" in r.getheader("Content-Disposition")
    assert "Walkman%20-%202%20fichiers.zip" in r.getheader("Content-Disposition")
    with zipfile.ZipFile(io.BytesIO(corps)) as z:
        assert sorted(z.namelist()) == ["C - trois.mp3", "Ça - un.mp3"]
        assert z.read("Ça - un.mp3") == "Ça - un".encode()
    # le .zip n'est pas proposé comme un morceau, et rien ne sort du dossier d'envoi
    assert c.get("/envoi/tout_2.zip")[0] == 404
    assert [f[1] for f in etat(c)["fichiers"]] == ["Ça - un.mp3", "C - trois.mp3"]
    srv.arreter()
    assert not list((tmp_path / "envois").glob("*"))


def test_lien_distant_par_tailscale(moteur, hote, monkeypatch):
    s = serveur.ServeurWeb(moteur, hote, port=0, ecoute="127.0.0.1", racine=hote.d / "envois")
    s.demarrer()
    try:
        assert s.lien_distant() is None                     # écoute locale seulement : jamais
        s.ecoute = "0.0.0.0"
        monkeypatch.setattr(serveur.socket, "gethostbyname_ex",
                            lambda nom: (nom, [], ["192.168.1.10", "100.101.102.103"]))
        assert s.lien_distant() == f"http://100.101.102.103:{s.port}/?t={s.jeton}"
        monkeypatch.setattr(serveur.socket, "gethostbyname_ex", lambda nom: (nom, [], ["192.168.1.10"]))
        assert s.lien_distant() is None
    finally:
        s.ecoute = "127.0.0.1"
        s.arreter()
    assert s.lien_distant() is None
