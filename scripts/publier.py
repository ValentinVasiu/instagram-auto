#!/usr/bin/env python3
"""Publication automatique sur Instagram (API Instagram avec connexion Instagram).

Le dépôt contient une file d'attente : un dossier par publication dans a-publier/,
nommé AAAA-MM-JJ_HHhMM_libelle (heure de Paris). GitHub lance « creneau » chaque
heure ; le script attend l'heure exacte puis publie.

Commandes :
  publier.py creneau [--essai] [--dossier NOM]    publie ce qui arrive dans l'heure
  publier.py verifier                              contrôle tous les dossiers de a-publier/
  publier.py liste                                 affiche la file d'attente
  publier.py ajouter SOURCE "AAAA-MM-JJ HH:MM"     (Mac) prépare un dossier (PNG -> JPEG)
  publier.py jeton FICHIER                         renouvelle le jeton Instagram

Aucune dépendance : bibliothèque standard de Python 3.9+.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    sys.exit("Python 3.9 ou plus récent est nécessaire (module zoneinfo).")

PARIS = ZoneInfo("Europe/Paris")
NOM_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})h(\d{2})(?:_([a-z0-9-]+))?$")

EXT_IMAGES = {".jpg", ".jpeg"}
EXT_VIDEOS = {".mp4", ".mov"}
FICHIERS_TEXTE = {"legende.txt", "texte-alternatif.txt"}
IGNORES = {".DS_Store", "Thumbs.db", ".gitkeep"}

# Limites de l'API (documentation Meta, vérifiée le 14/12/2026).
LEGENDE_MAX = 2200
HASHTAGS_MAX = 30
MENTIONS_MAX = 20
ALT_MAX = 1000
IMAGES_MAX = 10
IMAGE_POIDS_MAX = 8 * 1024 * 1024
VIDEO_POIDS_MAX = 100 * 1024 * 1024  # limite de GitHub (l'API accepte 300 Mo)
RATIO_MIN, RATIO_MAX = 4 / 5, 1.91
VIDEO_DUREE_MIN, VIDEO_DUREE_MAX = 3, 15 * 60


# --------------------------------------------------------------------------- #
# Réglages (lus à chaque appel pour que les tests puissent les changer)
# --------------------------------------------------------------------------- #
def racine() -> Path:
    return Path(os.environ.get("PUBLIER_RACINE") or Path(__file__).resolve().parent.parent)


def dossier_file() -> Path:
    return racine() / "a-publier"


def dossier_publie() -> Path:
    return racine() / "publie"


def dossier_manque() -> Path:
    return racine() / "manque"


def reglage_minutes(nom: str, defaut: int) -> int:
    valeur = os.environ.get(nom, "").strip()
    return int(valeur) if valeur.isdigit() else defaut


API_VERSION = "v27.0"


def api_base(jeton: str = "") -> str:
    """Adresse de l'API d'après le jeton : « IG… » = connexion Instagram (graph.instagram.com),
    sinon jeton Facebook / utilisateur système de la connexion unifiée (graph.facebook.com)."""
    explicite = os.environ.get("IG_API_BASE", "").strip()
    if explicite:
        return explicite.rstrip("/")
    hote = "graph.instagram.com" if jeton.startswith("IG") else "graph.facebook.com"
    return f"https://{hote}/{API_VERSION}"


def url_renouvellement() -> str:
    return os.environ.get("IG_REFRESH_URL", "https://graph.instagram.com/refresh_access_token")


def base_medias() -> str:
    """Adresse publique des fichiers : GitHub Pages du dépôt, sauf réglage MEDIA_BASE_URL."""
    explicite = os.environ.get("MEDIA_BASE_URL", "").strip()
    if explicite:
        return explicite.rstrip("/")
    depot = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in depot:
        return ""
    proprietaire, nom = depot.split("/", 1)
    return f"https://{proprietaire.lower()}.github.io/{nom}"


def en_ci() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


# Points d'accroche pour les tests.
def heure() -> datetime:
    return datetime.now(PARIS)


def dormir(secondes: float) -> None:
    if secondes > 0:
        time.sleep(secondes)


def dire(message: str = "") -> None:
    print(message, flush=True)


# --------------------------------------------------------------------------- #
# Lecture des fichiers
# --------------------------------------------------------------------------- #
def tri_naturel(chemin: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", chemin.name)]


def taille_jpeg(chemin: Path) -> Tuple[int, int]:
    """Largeur et hauteur d'un JPEG, lues dans son en-tête (sans bibliothèque)."""
    donnees = chemin.read_bytes()
    if donnees[:3] != b"\xff\xd8\xff":
        raise ValueError("ce n'est pas un vrai JPEG (convertir avec « ajouter »)")
    i = 2
    while i < len(donnees) - 9:
        if donnees[i] != 0xFF:
            i += 1
            continue
        marqueur = donnees[i + 1]
        if marqueur == 0xFF:
            i += 1
            continue
        if marqueur in (0xD8, 0x01) or 0xD0 <= marqueur <= 0xD7:
            i += 2
            continue
        longueur = int.from_bytes(donnees[i + 2:i + 4], "big")
        if 0xC0 <= marqueur <= 0xCF and marqueur not in (0xC4, 0xC8, 0xCC):
            hauteur = int.from_bytes(donnees[i + 5:i + 7], "big")
            largeur = int.from_bytes(donnees[i + 7:i + 9], "big")
            return largeur, hauteur
        i += 2 + longueur
    raise ValueError("dimensions introuvables dans le JPEG")


def duree_video(chemin: Path) -> Optional[float]:
    """Durée en secondes lue dans la boîte mvhd d'un MP4/MOV, ou None."""
    fin_fichier = chemin.stat().st_size
    with chemin.open("rb") as f:
        def boites(debut: int, fin: int):
            pos = debut
            while pos + 8 <= fin:
                f.seek(pos)
                entete = f.read(8)
                taille, type_ = int.from_bytes(entete[:4], "big"), entete[4:8]
                longueur_entete = 8
                if taille == 1:
                    taille = int.from_bytes(f.read(8), "big")
                    longueur_entete = 16
                elif taille == 0:
                    taille = fin - pos
                if taille < longueur_entete:
                    return
                yield type_, pos + longueur_entete, pos + taille
                pos += taille

        for type_, debut, fin in boites(0, fin_fichier):
            if type_ != b"moov":
                continue
            for type2, debut2, _ in boites(debut, fin):
                if type2 != b"mvhd":
                    continue
                f.seek(debut2)
                version = f.read(4)[0]
                if version == 1:
                    f.read(16)
                    echelle = int.from_bytes(f.read(4), "big")
                    duree = int.from_bytes(f.read(8), "big")
                else:
                    f.read(8)
                    echelle = int.from_bytes(f.read(4), "big")
                    duree = int.from_bytes(f.read(4), "big")
                return duree / echelle if echelle else None
    return None


# --------------------------------------------------------------------------- #
# Analyse d'un dossier de la file d'attente
# --------------------------------------------------------------------------- #
@dataclass
class Publication:
    dossier: Path
    quand: datetime
    type: str  # IMAGE, CAROUSEL ou REELS
    images: List[Path] = field(default_factory=list)
    video: Optional[Path] = None
    couverture: Optional[Path] = None
    legende: str = ""
    alt: Optional[str] = None

    @property
    def nom(self) -> str:
        return self.dossier.name

    def resume(self) -> str:
        if self.type == "REELS":
            return "réel" + (" + couverture" if self.couverture else "")
        if self.type == "CAROUSEL":
            return f"carrousel de {len(self.images)} images"
        return "image seule"


def date_du_nom(nom: str) -> Optional[datetime]:
    m = NOM_RE.match(nom)
    if not m:
        return None
    a, mo, j, h, mi = (int(x) for x in m.groups()[:5])
    try:
        return datetime(a, mo, j, h, mi, tzinfo=PARIS)
    except ValueError:
        return None


def analyser(dossier: Path) -> Tuple[Optional[Publication], List[str], List[str]]:
    """Retourne (publication ou None, erreurs bloquantes, avertissements)."""
    erreurs: List[str] = []
    avertissements: List[str] = []

    quand = date_du_nom(dossier.name)
    if quand is None:
        erreurs.append(
            "nom invalide : attendu AAAA-MM-JJ_HHhMM ou AAAA-MM-JJ_HHhMM_libelle "
            "(libellé en minuscules, chiffres et tirets), par ex. 2026-12-15_12h30_avis-google"
        )
        return None, erreurs, avertissements

    fichiers = sorted((p for p in dossier.iterdir() if p.name not in IGNORES), key=tri_naturel)
    images, videos, couverture, autres = [], [], None, []
    for p in fichiers:
        ext = p.suffix.lower()
        if p.is_dir():
            autres.append(p)
        elif p.stem.lower() == "couverture" and ext in EXT_IMAGES:
            couverture = p
        elif ext in EXT_IMAGES:
            images.append(p)
        elif ext in EXT_VIDEOS:
            videos.append(p)
        elif ext in {".png", ".heic", ".webp", ".gif"}:
            erreurs.append(f"{p.name} : Instagram n'accepte que le JPEG par l'API (passer par « ajouter », qui convertit)")
        elif p.name not in FICHIERS_TEXTE:
            autres.append(p)
    for p in autres:
        avertissements.append(f"{p.name} : fichier inattendu, ignoré")

    # Légende
    chemin_legende = dossier / "legende.txt"
    legende = chemin_legende.read_text(encoding="utf-8").strip() if chemin_legende.exists() else ""
    if not legende:
        erreurs.append("legende.txt manquant ou vide")
    if len(legende) > LEGENDE_MAX:
        erreurs.append(f"légende trop longue : {len(legende)} caractères (maximum {LEGENDE_MAX})")
    nb_hashtags = len(re.findall(r"(?<!\w)#\w", legende))
    if nb_hashtags > HASHTAGS_MAX:
        erreurs.append(f"{nb_hashtags} hashtags (maximum {HASHTAGS_MAX})")
    nb_mentions = len(re.findall(r"(?<![\w.])@[\w.]+", legende))
    if nb_mentions > MENTIONS_MAX:
        erreurs.append(f"{nb_mentions} mentions @ (maximum {MENTIONS_MAX})")

    # Texte alternatif (mis sur la 1re image, comme dans l'appli)
    chemin_alt = dossier / "texte-alternatif.txt"
    alt = chemin_alt.read_text(encoding="utf-8").strip() if chemin_alt.exists() else None
    if alt and len(alt) > ALT_MAX:
        erreurs.append(f"texte alternatif trop long : {len(alt)} caractères (maximum {ALT_MAX})")

    # Type de publication
    if videos and images:
        erreurs.append("un dossier contient soit une vidéo (réel), soit des images, pas les deux "
                       "(la couverture du réel doit s'appeler couverture.jpg)")
    if len(videos) > 1:
        erreurs.append(f"{len(videos)} vidéos : une seule par réel")
    if not videos and not images:
        erreurs.append("aucune image JPEG ni vidéo")
    if len(images) > IMAGES_MAX:
        erreurs.append(f"{len(images)} images : {IMAGES_MAX} au maximum par carrousel")

    ratios = []
    for p in images + ([couverture] if couverture else []):
        poids = p.stat().st_size
        if poids > IMAGE_POIDS_MAX:
            erreurs.append(f"{p.name} : {poids / 1e6:.1f} Mo (maximum 8 Mo)")
        try:
            largeur, hauteur = taille_jpeg(p)
        except ValueError as e:
            erreurs.append(f"{p.name} : {e}")
            continue
        if p is couverture:
            continue
        ratio = largeur / hauteur
        ratios.append(round(ratio, 3))
        if not (RATIO_MIN - 0.005 <= ratio <= RATIO_MAX + 0.005):
            erreurs.append(f"{p.name} : format {largeur}x{hauteur} hors des limites d'Instagram (de 4:5 à 1,91:1)")
        if largeur < 320:
            avertissements.append(f"{p.name} : largeur {largeur} px, Instagram va l'agrandir (flou)")
    if len(set(ratios)) > 1:
        avertissements.append("les images n'ont pas toutes le même format : Instagram les recadre sur la première")

    video = videos[0] if len(videos) == 1 else None
    if video:
        poids = video.stat().st_size
        if poids > VIDEO_POIDS_MAX:
            erreurs.append(f"{video.name} : {poids / 1e6:.0f} Mo, GitHub refuse les fichiers de plus de 100 Mo")
        try:
            duree = duree_video(video)
        except (OSError, IndexError):
            duree = None
        if duree is None:
            avertissements.append(f"{video.name} : durée illisible, non vérifiée")
        elif not (VIDEO_DUREE_MIN <= duree <= VIDEO_DUREE_MAX):
            erreurs.append(f"{video.name} : {duree:.1f} s, un réel dure de 3 s à 15 min")
        if alt:
            avertissements.append("texte-alternatif.txt ignoré : l'API ne le prend pas pour les réels")
    elif couverture:
        avertissements.append("couverture.jpg ignorée : elle ne sert qu'aux réels")

    if erreurs:
        return None, erreurs, avertissements

    if video:
        type_ = "REELS"
    elif len(images) == 1:
        type_ = "IMAGE"
    else:
        type_ = "CAROUSEL"
    pub = Publication(
        dossier=dossier, quand=quand, type=type_, images=images, video=video,
        couverture=couverture if video else None, legende=legende,
        alt=alt if (alt and not video) else None,
    )
    return pub, erreurs, avertissements


def file_attente() -> List[Path]:
    if not dossier_file().exists():
        return []
    return sorted(
        (p for p in dossier_file().iterdir() if p.is_dir() and not p.name.startswith(".")),
        key=lambda p: p.name,
    )


# --------------------------------------------------------------------------- #
# API Instagram
# --------------------------------------------------------------------------- #
class ErreurAPI(Exception):
    def __init__(self, message: str, code: Optional[int] = None, transitoire: bool = False):
        super().__init__(message)
        self.code = code
        self.transitoire = transitoire


def requete_json(url: str, methode: str = "GET", donnees: Optional[Dict[str, str]] = None,
                 delai: int = 60) -> dict:
    corps = urllib.parse.urlencode(donnees).encode() if donnees is not None else None
    req = urllib.request.Request(url, data=corps, method=methode)
    if corps is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=delai) as rep:
            texte = rep.read().decode("utf-8", "replace")
            statut = rep.status
    except urllib.error.HTTPError as e:
        texte = e.read().decode("utf-8", "replace")
        statut = e.code
        e.close()
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ErreurAPI(f"réseau : {e}", transitoire=True) from None
    try:
        reponse = json.loads(texte) if texte else {}
    except json.JSONDecodeError:
        raise ErreurAPI(f"réponse illisible (HTTP {statut}) : {texte[:200]}", transitoire=statut >= 500) from None
    if statut >= 400 or "error" in reponse:
        err = reponse.get("error", {}) if isinstance(reponse, dict) else {}
        message = err.get("error_user_msg") or err.get("message") or f"HTTP {statut}"
        code = err.get("code")
        transitoire = statut >= 500 or bool(err.get("is_transient")) or code in (1, 2, 4, 17, 32, 613)
        raise ErreurAPI(f"{message} (code {code}, HTTP {statut})", code=code, transitoire=transitoire)
    return reponse


class API:
    def __init__(self, jeton: str):
        self.jeton = jeton
        self.base = api_base(jeton)

    def appel(self, methode: str, chemin: str, **params) -> dict:
        params = {k: str(v) for k, v in params.items() if v is not None}
        params["access_token"] = self.jeton
        url = f"{self.base}/{chemin.lstrip('/')}"
        for essai in range(4):
            try:
                if methode == "GET":
                    return requete_json(f"{url}?{urllib.parse.urlencode(params)}")
                return requete_json(url, "POST", params)
            except ErreurAPI as e:
                if not e.transitoire or essai == 3:
                    raise
                pause = 5 * 3 ** essai
                dire(f"  incident passager ({e}), nouvel essai dans {pause} s")
                dormir(pause)
        raise AssertionError("inaccessible")

    def get(self, chemin: str, **params) -> dict:
        return self.appel("GET", chemin, **params)

    def post(self, chemin: str, **params) -> dict:
        return self.appel("POST", chemin, **params)


def compte(api: API) -> Tuple[str, str]:
    """Identifiant du compte Instagram à publier, et son nom d'utilisateur."""
    impose = os.environ.get("IG_USER_ID", "").strip()
    if impose:
        return impose, api.get(impose, fields="username").get("username", "?")
    if api.jeton.startswith("IG"):  # connexion Instagram : /me est le compte lui-même
        moi = api.get("me", fields="user_id,username")
        ig_id = str(moi.get("user_id") or moi.get("id") or "")
        if ig_id:
            return ig_id, moi.get("username", "?")
    else:  # jeton Facebook : on cherche le compte Instagram relié
        pages = api.get("me/accounts", fields="instagram_business_account{id,username}", limit=50)
        for page in pages.get("data", []):
            ig = page.get("instagram_business_account")
            if ig and ig.get("id"):
                return str(ig["id"]), ig.get("username", "?")
    raise ErreurAPI("compte Instagram introuvable avec ce jeton : renseigner la variable IG_USER_ID "
                    "(LISEZMOI, étape 3)")


def verifier_acces(api: API) -> bool:
    """Essai : le jeton ouvre-t-il le compte, et le droit de publier est-il là ?"""
    try:
        ig_id, pseudo = compte(api)
    except ErreurAPI as e:
        dire(f"! Compte Instagram inaccessible : {e}")
        return False
    dire(f"Jeton accepté, compte : @{pseudo} ({ig_id})")
    try:
        quota = api.get(f"{ig_id}/content_publishing_limit", fields="quota_usage,config").get("data", [{}])[0]
        total = quota.get("config", {}).get("quota_total", "?")
        dire(f"Droit de publier : oui ({quota.get('quota_usage', 0)} publication(s) sur {total} ces dernières 24 h)")
    except ErreurAPI as e:
        dire(f"! Droit de publier non confirmé : {e}")
        return False
    return True


def attendre_conteneur(api: API, conteneur: str, pas: int, maximum: int) -> None:
    ecoule = 0  # compté en pas d'attente (pas en horloge réelle) : testable et prévisible
    while True:
        etat = api.get(conteneur, fields="status_code,status")
        code = etat.get("status_code")
        if code in ("FINISHED", "PUBLISHED"):
            return
        if code in ("ERROR", "EXPIRED"):
            raise ErreurAPI(f"Instagram a refusé le média ({code}) : {etat.get('status', 'sans détail')}")
        if ecoule >= maximum:
            raise ErreurAPI(f"traitement trop long ({maximum // 60} min), dernier état : {code}")
        dormir(pas)
        ecoule += pas


def normaliser(texte: str) -> str:
    return re.sub(r"\s+", " ", texte or "").strip()


def deja_publie(api: API, ig_id: str, legende: str) -> Optional[dict]:
    """Évite un doublon si une publication est partie mais n'a pas été enregistrée."""
    try:
        recents = api.get(f"{ig_id}/media", fields="id,caption,timestamp,permalink", limit=10)
    except ErreurAPI as e:
        dire(f"  (contrôle des doublons impossible : {e})")
        return None
    cible = normaliser(legende)
    limite = datetime.now(timezone.utc) - timedelta(hours=36)
    for media in recents.get("data", []):
        try:
            date = datetime.strptime(media.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            continue
        if date >= limite and normaliser(media.get("caption", "")) == cible:
            return {"media_id": media.get("id"), "permalink": media.get("permalink"), "doublon_evite": True}
    return None


def url_publique(chemin: Path) -> str:
    relatif = chemin.resolve().relative_to(racine().resolve()).as_posix()
    return f"{base_medias()}/{urllib.parse.quote(relatif)}"


def verifier_urls(urls: List[str], patience: int = 600) -> None:
    """Attend que GitHub Pages serve les fichiers (déploiement après un push)."""
    ecoule = 0
    restantes = list(urls)
    while restantes:
        encore = []
        for url in restantes:
            try:
                req = urllib.request.Request(url, method="HEAD")
                with urllib.request.urlopen(req, timeout=30) as rep:
                    type_ = rep.headers.get("Content-Type", "")
                    if not (type_.startswith("image/jpeg") or type_.startswith("video/")):
                        dire(f"  attention : {url} est servi en « {type_} »")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if isinstance(e, urllib.error.HTTPError):
                    e.close()
                encore.append((url, e))
        if not encore:
            return
        if ecoule >= patience:
            url, e = encore[0]
            raise ErreurAPI(f"fichier introuvable en ligne : {url} ({e}). GitHub Pages est-il activé ?")
        dire(f"  {len(encore)} fichier(s) pas encore en ligne (GitHub Pages se met à jour), nouvel essai dans 30 s")
        dormir(30)
        ecoule += 30
        restantes = [u for u, _ in encore]


def creer_image(api: API, ig_id: str, url: str, **extra) -> str:
    """Crée un conteneur d'image ; si alt_text est refusé, réessaie sans."""
    try:
        return api.post(f"{ig_id}/media", image_url=url, **extra)["id"]
    except ErreurAPI as e:
        if "alt_text" not in extra or e.transitoire:
            raise
        dire(f"  texte alternatif refusé ({e}), envoi sans")
        extra.pop("alt_text")
        return api.post(f"{ig_id}/media", image_url=url, **extra)["id"]


def publier(api: API, ig_id: str, pub: Publication) -> dict:
    medias = pub.images + ([pub.video] if pub.video else []) + ([pub.couverture] if pub.couverture else [])
    urls = {p: url_publique(p) for p in medias}
    verifier_urls(list(urls.values()))

    if pub.type == "IMAGE":
        conteneur = creer_image(api, ig_id, urls[pub.images[0]], caption=pub.legende, alt_text=pub.alt)
        attendre_conteneur(api, conteneur, pas=3, maximum=180)
    elif pub.type == "CAROUSEL":
        enfants = []
        for i, image in enumerate(pub.images):
            extra = {"is_carousel_item": "true"}
            if i == 0 and pub.alt:
                extra["alt_text"] = pub.alt
            enfant = creer_image(api, ig_id, urls[image], **extra)
            attendre_conteneur(api, enfant, pas=3, maximum=180)
            enfants.append(enfant)
            dire(f"  image {i + 1}/{len(pub.images)} reçue par Instagram")
        conteneur = api.post(f"{ig_id}/media", media_type="CAROUSEL", children=",".join(enfants),
                             caption=pub.legende)["id"]
        attendre_conteneur(api, conteneur, pas=3, maximum=180)
    else:
        conteneur = api.post(
            f"{ig_id}/media", media_type="REELS", video_url=urls[pub.video], caption=pub.legende,
            share_to_feed="true", cover_url=urls[pub.couverture] if pub.couverture else None,
        )["id"]
        dire("  vidéo envoyée, Instagram la traite…")
        attendre_conteneur(api, conteneur, pas=20, maximum=15 * 60)

    media_id = api.post(f"{ig_id}/media_publish", creation_id=conteneur)["id"]
    resultat = {"media_id": media_id, "permalink": None}
    try:
        resultat["permalink"] = api.get(media_id, fields="permalink").get("permalink")
    except ErreurAPI as e:
        dire(f"  publié, mais lien introuvable pour l'instant ({e})")
    return resultat


# --------------------------------------------------------------------------- #
# Rangement après coup
# --------------------------------------------------------------------------- #
def destination_libre(parent: Path, nom: str) -> Path:
    cible, n = parent / nom, 2
    while cible.exists():
        cible, n = parent / f"{nom}-{n}", n + 1
    return cible


def archiver(pub: Publication, resultat: dict) -> Path:
    """Déplace le dossier dans publie/ et retire les médias (le site reste léger)."""
    dossier_publie().mkdir(exist_ok=True)
    cible = destination_libre(dossier_publie(), pub.nom)
    shutil.move(str(pub.dossier), str(cible))
    for p in cible.iterdir():
        if p.suffix.lower() in EXT_IMAGES | EXT_VIDEOS:
            p.unlink()
    resultat = dict(resultat, type=pub.type, prevue=pub.quand.isoformat(),
                    publiee=heure().isoformat(timespec="seconds"))
    (cible / "resultat.json").write_text(json.dumps(resultat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    journal = dossier_publie() / "journal.md"
    if not journal.exists():
        journal.write_text("# Journal des publications\n\n| Prévue | Publiée | Dossier | Lien |\n|---|---|---|---|\n",
                           encoding="utf-8")
    lien = resultat.get("permalink") or resultat.get("media_id") or ""
    with journal.open("a", encoding="utf-8") as f:
        f.write(f"| {pub.quand:%d/%m/%Y %H:%M} | {heure():%d/%m/%Y %H:%M} | {pub.nom} | {lien} |\n")
    return cible


def ranger_manquee(dossier: Path, quand: datetime) -> Path:
    dossier_manque().mkdir(exist_ok=True)
    cible = destination_libre(dossier_manque(), dossier.name)
    shutil.move(str(dossier), str(cible))
    (cible / "raison.txt").write_text(
        f"Non publiée : le créneau du {quand:%d/%m/%Y à %H:%M} était dépassé de plus de "
        f"{reglage_minutes('RETARD_MAX_MIN', 120)} min quand GitHub s'est réveillé.\n"
        "Pour la publier quand même, renommer le dossier avec une nouvelle date et le remettre dans a-publier/.\n",
        encoding="utf-8",
    )
    return cible


def rafraichir_depot() -> None:
    """Après une longue attente, récupère les changements poussés entre-temps."""
    if not en_ci():
        return
    r = subprocess.run(["git", "pull", "--ff-only", "--quiet"], cwd=racine(), capture_output=True, text=True)
    if r.returncode != 0:
        dire(f"  (mise à jour du dépôt impossible, on garde la version du début : {r.stderr.strip()})")


def resume_ci(lignes: List[str]) -> None:
    chemin = os.environ.get("GITHUB_STEP_SUMMARY")
    if chemin and lignes:
        with open(chemin, "a", encoding="utf-8") as f:
            f.write("\n".join(lignes) + "\n")


# --------------------------------------------------------------------------- #
# Commandes
# --------------------------------------------------------------------------- #
def cmd_creneau(args) -> int:
    essai = args.essai
    retard_max = reglage_minutes("RETARD_MAX_MIN", 120)
    avance_max = reglage_minutes("AVANCE_MAX_MIN", 60)
    maintenant = heure()
    dire(f"Réveil à {maintenant:%d/%m/%Y %H:%M} (heure de Paris){' — ESSAI, rien ne sera publié' if essai else ''}")

    a_faire: List[Tuple[datetime, Path]] = []
    manquees: List[Tuple[datetime, Path]] = []
    for dossier in file_attente():
        quand = date_du_nom(dossier.name)
        if args.dossier:
            if dossier.name == args.dossier:
                a_faire.append((maintenant, dossier))
            continue
        if quand is None:
            dire(f"! {dossier.name} : nom invalide, ignoré (lancer « verifier »)")
            continue
        ecart = (quand - maintenant).total_seconds() / 60
        if ecart < -retard_max:
            manquees.append((quand, dossier))
        elif ecart <= avance_max:
            a_faire.append((quand, dossier))
    if args.dossier and not a_faire:
        dire(f"! Dossier introuvable dans a-publier/ : {args.dossier}")
        return 1

    resume: List[str] = []
    echecs = 0
    for quand, dossier in manquees:
        dire(f"! {dossier.name} : créneau dépassé de plus de {retard_max} min, non publiée")
        if not essai:
            ranger_manquee(dossier, quand)
        resume.append(f"- ⚠️ **{dossier.name}** : créneau manqué, rangée dans `manque/`")

    if not a_faire:
        suivantes = [p.name for p in file_attente() if (date_du_nom(p.name) or maintenant) > maintenant]
        dire(f"Rien à publier dans les {avance_max} prochaines minutes."
             + (f" Prochaine : {suivantes[0]}" if suivantes else " La file est vide."))
        if essai and os.environ.get("IG_TOKEN", "").strip():
            if not verifier_acces(API(os.environ["IG_TOKEN"].strip())):
                return 1
        resume_ci(resume)
        return 1 if manquees else 0

    api, ig_id = None, ""
    jeton = os.environ.get("IG_TOKEN", "").strip()
    if jeton:
        api = API(jeton)
        try:
            ig_id, pseudo = compte(api)
        except ErreurAPI as e:
            dire(f"! Compte Instagram inaccessible : {e}")
            dire("  Jeton expiré ou incomplet : voir LISEZMOI, étape 3.")
            resume_ci(resume + [f"- ❌ jeton refusé par Instagram : {e}"])
            return 1
        dire(f"Compte : @{pseudo}")
        if essai and not verifier_acces(api):
            return 1
    elif not essai:
        dire("! Secret IG_TOKEN absent : impossible de publier (voir LISEZMOI, étape 3).")
        return 1

    for quand, dossier in sorted(a_faire):
        attente = (quand - heure()).total_seconds()
        if attente > 0:
            dire(f"{dossier.name} : attente jusqu'à {quand:%H:%M} ({attente / 60:.0f} min)")
            if not essai:
                dormir(attente)
                rafraichir_depot()
        if not dossier.exists():
            dire(f"{dossier.name} : retiré de la file pendant l'attente, rien à faire")
            continue
        pub, erreurs, avertissements = analyser(dossier)
        for a in avertissements:
            dire(f"  attention : {a}")
        if pub is None:
            echecs += 1
            dire(f"✗ {dossier.name} : dossier invalide")
            for e in erreurs:
                dire(f"    - {e}")
            resume.append(f"- ❌ **{dossier.name}** : dossier invalide ({'; '.join(erreurs)})")
            continue
        dire(f"→ {pub.nom} : {pub.resume()}")
        if essai:
            if base_medias():
                medias = pub.images + [p for p in (pub.video, pub.couverture) if p]
                try:
                    verifier_urls([url_publique(p) for p in medias], patience=0)
                    dire("  fichiers bien en ligne sur GitHub Pages")
                except ErreurAPI as e:
                    dire(f"  ! {e}")
                    echecs += 1
            resume.append(f"- 🧪 **{pub.nom}** : essai, {pub.resume()}, non publié")
            continue
        try:
            resultat = deja_publie(api, ig_id, pub.legende)
            if resultat:
                dire("  déjà en ligne (publication précédente non enregistrée) : pas de doublon")
            else:
                resultat = publier(api, ig_id, pub)
            archiver(pub, resultat)
            lien = resultat.get("permalink") or resultat.get("media_id")
            dire(f"✓ {pub.nom} publiée : {lien}")
            resume.append(f"- ✅ **{pub.nom}** ({pub.resume()}) : {lien}")
        except ErreurAPI as e:
            echecs += 1
            dire(f"✗ {pub.nom} : {e}")
            resume.append(f"- ❌ **{pub.nom}** : {e}")

    resume_ci(resume)
    return 1 if (echecs or manquees) else 0


def cmd_verifier(args) -> int:
    dossiers = file_attente()
    if not dossiers:
        dire("La file a-publier/ est vide.")
        return 0
    maintenant = heure()
    total_erreurs, vus = 0, {}
    for dossier in dossiers:
        pub, erreurs, avertissements = analyser(dossier)
        quand = date_du_nom(dossier.name)
        if quand:
            if quand in vus:
                erreurs.append(f"même créneau que {vus[quand]}")
            vus[quand] = dossier.name
            if quand < maintenant:
                avertissements.append("créneau déjà passé")
        statut = "✗" if erreurs else ("!" if avertissements else "✓")
        detail = pub.resume() if pub and not erreurs else ""
        dire(f"{statut} {dossier.name}  {detail}")
        for e in erreurs:
            dire(f"    erreur : {e}")
        for a in avertissements:
            dire(f"    attention : {a}")
        total_erreurs += len(erreurs)
    for p in dossier_file().iterdir():
        if p.is_file() and p.name not in IGNORES:
            dire(f"! {p.name} : fichier posé directement dans a-publier/, il faut un dossier par publication")
    dire(f"\n{len(dossiers)} dossier(s), {total_erreurs} erreur(s).")
    return 1 if total_erreurs else 0


def cmd_liste(args) -> int:
    maintenant = heure()
    dossiers = file_attente()
    if not dossiers:
        dire("La file a-publier/ est vide.")
        return 0
    for dossier in dossiers:
        pub, erreurs, _ = analyser(dossier)
        quand = date_du_nom(dossier.name)
        jour = quand.strftime("%a %d/%m %H:%M") if quand else "?"
        passe = "  (passé)" if quand and quand < maintenant else ""
        dire(f"{jour}  {dossier.name}  {pub.resume() if pub else 'ERREUR : ' + erreurs[0]}{passe}")
    return 0


def lire_quand(texte: str) -> datetime:
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})[ T_]+(\d{1,2})[:h](\d{2})\s*$", texte)
    if not m:
        raise SystemExit(f"Date illisible : « {texte} » (attendu par ex. « 2026-12-15 12:30 »)")
    a, mo, j, h, mi = (int(x) for x in m.groups())
    return datetime(a, mo, j, h, mi, tzinfo=PARIS)


def libelle_depuis(nom: str) -> str:
    nom = re.sub(r"^\d+[a-z]?-(lun|mar|mer|jeu|ven|sam|dim)\d{1,2}-", "", nom.lower())
    nom = (nom.replace("é", "e").replace("è", "e").replace("ê", "e").replace("à", "a")
              .replace("ç", "c").replace("ô", "o").replace("î", "i").replace("û", "u"))
    return re.sub(r"[^a-z0-9]+", "-", nom).strip("-")[:60]


def vers_jpeg(source: Path, cible: Path) -> None:
    if source.suffix.lower() in EXT_IMAGES:
        shutil.copy2(source, cible)
        return
    if not shutil.which("sips"):
        raise SystemExit("Conversion en JPEG impossible : « sips » (macOS) introuvable.")
    r = subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", str(source), "--out", str(cible)],
                       capture_output=True, text=True)
    if r.returncode != 0 or not cible.exists():
        raise SystemExit(f"Échec de la conversion de {source.name} : {r.stderr.strip()}")


def cmd_ajouter(args) -> int:
    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"Dossier introuvable : {source}")
    quand = lire_quand(args.quand)
    libelle = libelle_depuis(args.nom or source.name)
    nom = f"{quand:%Y-%m-%d_%Hh%M}" + (f"_{libelle}" if libelle else "")
    for existant in file_attente():
        if date_du_nom(existant.name) == quand:
            raise SystemExit(f"Ce créneau est déjà pris par {existant.name}")
    cible = dossier_file() / nom
    cible.mkdir(parents=True)

    fichiers = sorted((p for p in source.iterdir() if p.is_file() and p.name not in IGNORES), key=tri_naturel)
    images = [p for p in fichiers if p.suffix.lower() in {".png", ".jpg", ".jpeg"} and p.stem.lower() != "couverture"]
    videos = [p for p in fichiers if p.suffix.lower() in EXT_VIDEOS]
    couverture = next((p for p in fichiers if p.stem.lower() == "couverture"), None)
    try:
        if videos:
            shutil.copy2(videos[0], cible / f"reel{videos[0].suffix.lower()}")
            if couverture:
                vers_jpeg(couverture, cible / "couverture.jpg")
        else:
            for i, image in enumerate(images, 1):
                vers_jpeg(image, cible / f"{i:02d}.jpg")
        for texte in FICHIERS_TEXTE:
            if (source / texte).exists():
                shutil.copy2(source / texte, cible / texte)
    except BaseException:
        shutil.rmtree(cible, ignore_errors=True)
        raise

    pub, erreurs, avertissements = analyser(cible)
    dire(f"{'✓' if pub else '✗'} a-publier/{nom}  {pub.resume() if pub else ''}")
    for e in erreurs:
        dire(f"    erreur : {e}")
    for a in avertissements:
        dire(f"    attention : {a}")
    return 0 if pub else 1


def cmd_jeton(args) -> int:
    jeton = os.environ.get("IG_TOKEN", "").strip()
    if not jeton:
        dire("Secret IG_TOKEN absent.")
        return 1
    if not jeton.startswith("IG"):
        dire("Jeton de la connexion unifiée (utilisateur système) : il n'expire pas, rien à renouveler.")
        return 0
    url = f"{url_renouvellement()}?{urllib.parse.urlencode({'grant_type': 'ig_refresh_token', 'access_token': jeton})}"
    try:
        reponse = requete_json(url)
    except ErreurAPI as e:
        dire(f"Renouvellement refusé : {e}")
        dire("Si le jeton a expiré, il faut en générer un nouveau (LISEZMOI, étape 3).")
        return 1
    nouveau = reponse.get("access_token", "")
    if not nouveau:
        dire("Réponse sans jeton.")
        return 1
    if en_ci():
        print(f"::add-mask::{nouveau}", flush=True)
    chemin = Path(args.fichier)
    chemin.write_text(nouveau, encoding="utf-8")
    chemin.chmod(0o600)
    jours = int(reponse.get("expires_in", 0)) / 86400
    dire(f"Jeton renouvelé, valable {jours:.0f} jours.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parseur = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sous = parseur.add_subparsers(dest="commande", required=True)

    p = sous.add_parser("creneau", help="publie ce qui arrive dans l'heure")
    p.add_argument("--essai", action="store_true", help="tout vérifier sans rien publier")
    p.add_argument("--dossier", help="publier ce dossier tout de suite, sans regarder l'heure")
    p.set_defaults(fonction=cmd_creneau)

    sous.add_parser("verifier", help="contrôle la file d'attente").set_defaults(fonction=cmd_verifier)
    sous.add_parser("liste", help="affiche la file d'attente").set_defaults(fonction=cmd_liste)

    p = sous.add_parser("ajouter", help="prépare un dossier depuis un dossier de semaine (Mac)")
    p.add_argument("source")
    p.add_argument("quand", help="« AAAA-MM-JJ HH:MM », heure de Paris")
    p.add_argument("--nom", help="libellé (sinon tiré du nom du dossier source)")
    p.set_defaults(fonction=cmd_ajouter)

    p = sous.add_parser("jeton", help="renouvelle le jeton Instagram")
    p.add_argument("fichier", help="où écrire le nouveau jeton")
    p.set_defaults(fonction=cmd_jeton)

    args = parseur.parse_args(argv)
    return args.fonction(args)


if __name__ == "__main__":
    sys.exit(main())
