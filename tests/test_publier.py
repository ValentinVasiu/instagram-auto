"""Tests du script contre une fausse API Instagram et un faux GitHub Pages (en local)."""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import publier  # noqa: E402

PARIS = publier.PARIS


def fabriquer_jpeg(largeur, hauteur):
    """JPEG minimal : SOI + APP0 + SOF0 + EOI (suffisant pour l'analyse d'en-tête)."""
    app0 = b"\xff\xe0" + (16).to_bytes(2, "big") + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = (b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + hauteur.to_bytes(2, "big")
           + largeur.to_bytes(2, "big") + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01")
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def fabriquer_mp4(secondes):
    ftyp = (16).to_bytes(4, "big") + b"ftypisom" + b"\x00\x00\x02\x00"
    mvhd_corps = b"\x00\x00\x00\x00" + b"\x00" * 8 + (1000).to_bytes(4, "big") + (secondes * 1000).to_bytes(4, "big")
    mvhd = (8 + len(mvhd_corps)).to_bytes(4, "big") + b"mvhd" + mvhd_corps
    moov = (8 + len(mvhd)).to_bytes(4, "big") + b"moov" + mvhd
    return ftyp + moov


class FausseAPI:
    """Imite graph.instagram.com et GitHub Pages ; garde la trace des appels."""

    def __init__(self, racine):
        self.racine = racine
        self.appels = []
        self.medias_recents = []
        self.statuts = {}          # conteneur -> liste d'états à renvoyer
        self.pannes = 0            # nombre de 500 à renvoyer avant de répondre
        self.refuser_alt = False
        self.compteur = 100
        api = self

        class Gestion(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def repondre(self, code, corps, type_="application/json"):
                donnees = corps if isinstance(corps, bytes) else json.dumps(corps).encode()
                self.send_response(code)
                self.send_header("Content-Type", type_)
                self.send_header("Content-Length", str(len(donnees)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(donnees)

            def fichier(self):
                chemin = api.racine / urllib.parse.unquote(self.path[len("/pages/"):])
                if not chemin.is_file():
                    return self.repondre(404, b"absent", "text/plain")
                type_ = "video/mp4" if chemin.suffix == ".mp4" else "image/jpeg"
                return self.repondre(200, chemin.read_bytes(), type_)

            def do_HEAD(self):
                return self.fichier()

            def do_GET(self):
                if self.path.startswith("/pages/"):
                    return self.fichier()
                url = urllib.parse.urlparse(self.path)
                params = dict(urllib.parse.parse_qsl(url.query))
                return self.traiter("GET", url.path, params)

            def do_POST(self):
                longueur = int(self.headers.get("Content-Length", 0))
                params = dict(urllib.parse.parse_qsl(self.rfile.read(longueur).decode()))
                return self.traiter("POST", urllib.parse.urlparse(self.path).path, params)

            def traiter(self, methode, chemin, params):
                api.appels.append((methode, chemin, params))
                if api.pannes:
                    api.pannes -= 1
                    return self.repondre(500, {"error": {"message": "panne", "code": 2}})
                if chemin == "/refresh_access_token":
                    return self.repondre(200, {"access_token": "NOUVEAU", "token_type": "bearer", "expires_in": 5184000})
                if params.get("access_token") != "JETON":
                    return self.repondre(400, {"error": {"message": "Invalid OAuth access token", "code": 190}})
                morceaux = chemin.split("/")[2:]  # après /v27.0/
                if morceaux == ["me"]:
                    return self.repondre(200, {"user_id": "1789", "username": "valentinvasiu"})
                if morceaux == ["me", "accounts"]:
                    return self.repondre(200, {"data": [{"id": "P1"}, {"id": "P2", "instagram_business_account": {"id": "1789", "username": "valentinvasiu"}}]})
                if morceaux == ["1789"]:
                    return self.repondre(200, {"id": "1789", "username": "valentinvasiu"})
                if morceaux == ["1789", "media"] and methode == "GET":
                    return self.repondre(200, {"data": api.medias_recents})
                if morceaux == ["1789", "media"]:
                    if api.refuser_alt and "alt_text" in params:
                        return self.repondre(400, {"error": {"message": "Invalid parameter alt_text", "code": 100}})
                    api.compteur += 1
                    return self.repondre(200, {"id": f"C{api.compteur}"})
                if morceaux == ["1789", "content_publishing_limit"]:
                    return self.repondre(200, {"data": [{"quota_usage": 2, "config": {"quota_total": 50, "quota_duration": 86400}}]})
                if morceaux == ["1789", "media_publish"]:
                    return self.repondre(200, {"id": "M" + params["creation_id"]})
                if len(morceaux) == 1 and morceaux[0].startswith("C"):
                    file_ = api.statuts.get(morceaux[0]) or ["FINISHED"]
                    etat = file_.pop(0) if len(file_) > 1 else file_[0]
                    return self.repondre(200, {"status_code": etat, "id": morceaux[0]})
                if len(morceaux) == 1 and morceaux[0].startswith("M"):
                    return self.repondre(200, {"permalink": f"https://www.instagram.com/p/{morceaux[0]}/"})
                return self.repondre(404, {"error": {"message": f"inconnu {chemin}", "code": 100}})

        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), Gestion)
        self.port = self.serveur.server_address[1]
        threading.Thread(target=self.serveur.serve_forever, daemon=True).start()

    def creations(self):
        return [p for m, c, p in self.appels if m == "POST" and c.endswith("/media")]

    def publications(self):
        return [p for m, c, p in self.appels if c.endswith("/media_publish")]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "a-publier").mkdir()
        self.api = FausseAPI(self.tmp)
        self.env = {
            "PUBLIER_RACINE": str(self.tmp),
            "IG_API_BASE": f"http://127.0.0.1:{self.api.port}/v27.0",
            "IG_REFRESH_URL": f"http://127.0.0.1:{self.api.port}/refresh_access_token",
            "MEDIA_BASE_URL": f"http://127.0.0.1:{self.api.port}/pages",
            "IG_TOKEN": "JETON",
            "GITHUB_ACTIONS": "",
            "GITHUB_STEP_SUMMARY": "",
        }
        self.ancien_env = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.maintenant = datetime(2026, 12, 15, 11, 45, tzinfo=PARIS)
        self.sommeils = []
        self.vrai_heure, self.vrai_dormir = publier.heure, publier.dormir

        def dormir(s):
            self.sommeils.append(s)
            self.maintenant += timedelta(seconds=s)

        publier.heure = lambda: self.maintenant
        publier.dormir = dormir

    def tearDown(self):
        publier.heure, publier.dormir = self.vrai_heure, self.vrai_dormir
        for k, v in self.ancien_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.api.serveur.shutdown()
        self.api.serveur.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def dossier(self, nom, images=0, ratio=(1080, 1350), video=None, couverture=False,
                legende="Une légende #ia", alt=None, png=False):
        d = self.tmp / "a-publier" / nom
        d.mkdir()
        for i in range(1, images + 1):
            (d / f"{i:02d}.jpg").write_bytes(fabriquer_jpeg(*ratio))
        if png:
            (d / "slide-1.png").write_bytes(b"\x89PNG")
        if video is not None:
            (d / "reel.mp4").write_bytes(fabriquer_mp4(video))
        if couverture:
            (d / "couverture.jpg").write_bytes(fabriquer_jpeg(1080, 1920))
        if legende is not None:
            (d / "legende.txt").write_text(legende, encoding="utf-8")
        if alt:
            (d / "texte-alternatif.txt").write_text(alt, encoding="utf-8")
        return d

    def lancer(self, *argv):
        sortie = io.StringIO()
        with redirect_stdout(sortie):
            code = publier.main(list(argv))
        self.sortie = sortie.getvalue()
        return code


class Analyse(Base):
    def test_carrousel_valide(self):
        pub, erreurs, _ = publier.analyser(self.dossier("2026-12-15_12h30_test", images=6, alt="Description"))
        self.assertEqual(erreurs, [])
        self.assertEqual(pub.type, "CAROUSEL")
        self.assertEqual([p.name for p in pub.images], [f"{i:02d}.jpg" for i in range(1, 7)])
        self.assertEqual(pub.quand, datetime(2026, 12, 15, 12, 30, tzinfo=PARIS))

    def test_tri_naturel(self):
        d = self.dossier("2026-12-15_12h30", images=0)
        for n in (1, 2, 10):
            (d / f"slide-{n}.jpg").write_bytes(fabriquer_jpeg(1080, 1350))
        pub, _, _ = publier.analyser(d)
        self.assertEqual([p.name for p in pub.images], ["slide-1.jpg", "slide-2.jpg", "slide-10.jpg"])

    def test_png_refuse(self):
        pub, erreurs, _ = publier.analyser(self.dossier("2026-12-15_12h30", images=1, png=True))
        self.assertIsNone(pub)
        self.assertTrue(any("JPEG" in e for e in erreurs))

    def test_format_hors_limites(self):
        _, erreurs, _ = publier.analyser(self.dossier("2026-12-15_12h30", images=1, ratio=(1080, 1920)))
        self.assertTrue(any("hors des limites" in e for e in erreurs))

    def test_reel(self):
        pub, erreurs, avert = publier.analyser(self.dossier("2026-12-15_18h30", video=30, couverture=True, alt="x"))
        self.assertEqual(erreurs, [])
        self.assertEqual(pub.type, "REELS")
        self.assertIsNotNone(pub.couverture)
        self.assertIsNone(pub.alt)
        self.assertTrue(any("texte-alternatif" in a for a in avert))

    def test_reel_trop_court(self):
        _, erreurs, _ = publier.analyser(self.dossier("2026-12-15_18h30", video=2))
        self.assertTrue(any("3 s" in e for e in erreurs))

    def test_melange_et_legende(self):
        _, erreurs, _ = publier.analyser(self.dossier("2026-12-15_18h30", images=2, video=30, legende=None))
        self.assertTrue(any("pas les deux" in e for e in erreurs))
        self.assertTrue(any("legende.txt" in e for e in erreurs))

    def test_noms(self):
        for nom in ("2026-12-15-12h30", "2026-02-30_12h30", "2026-12-15_12h30_Avec Espace"):
            d = self.tmp / "a-publier" / nom
            d.mkdir()
            pub, erreurs, _ = publier.analyser(d)
            self.assertIsNone(pub, nom)
            self.assertTrue(erreurs, nom)

    def test_trop_de_hashtags(self):
        legende = " ".join(f"#mot{i}" for i in range(31))
        _, erreurs, _ = publier.analyser(self.dossier("2026-12-15_12h30", images=1, legende=legende))
        self.assertTrue(any("hashtags" in e for e in erreurs))

    def test_verifier_creneau_double(self):
        self.dossier("2026-12-15_12h30_a", images=1)
        self.dossier("2026-12-15_12h30_b", images=1)
        self.assertEqual(self.lancer("verifier"), 1)
        self.assertIn("même créneau", self.sortie)

    def test_heure_ete(self):
        # 12 h 30 à Paris = 10 h 30 UTC en été, 11 h 30 UTC en hiver.
        ete = publier.date_du_nom("2027-07-01_12h30")
        hiver = publier.date_du_nom("2027-01-01_12h30")
        self.assertEqual(ete.utcoffset(), timedelta(hours=2))
        self.assertEqual(hiver.utcoffset(), timedelta(hours=1))


class Creneau(Base):
    def test_carrousel_attend_puis_publie(self):
        self.dossier("2026-12-15_12h30_carrousel", images=3, alt="Texte alternatif")
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        self.assertEqual(self.sommeils[0], 45 * 60)  # 11 h 45 -> 12 h 30
        creations = self.api.creations()
        self.assertEqual(len(creations), 4)  # 3 images + le carrousel
        self.assertEqual(creations[0]["alt_text"], "Texte alternatif")
        self.assertNotIn("alt_text", creations[1])
        self.assertTrue(all(c["is_carousel_item"] == "true" for c in creations[:3]))
        self.assertTrue(creations[0]["image_url"].endswith("/pages/a-publier/2026-12-15_12h30_carrousel/01.jpg"))
        self.assertEqual(creations[3]["media_type"], "CAROUSEL")
        self.assertEqual(creations[3]["children"].count(","), 2)
        self.assertEqual(creations[3]["caption"], "Une légende #ia")
        self.assertEqual(len(self.api.publications()), 1)
        archive = self.tmp / "publie" / "2026-12-15_12h30_carrousel"
        self.assertFalse((self.tmp / "a-publier" / "2026-12-15_12h30_carrousel").exists())
        self.assertFalse(list(archive.glob("*.jpg")))  # médias retirés
        resultat = json.loads((archive / "resultat.json").read_text())
        self.assertTrue(resultat["permalink"].startswith("https://www.instagram.com/p/M"))
        self.assertIn("2026-12-15_12h30_carrousel", (self.tmp / "publie" / "journal.md").read_text())

    def test_reel_attend_le_traitement(self):
        self.maintenant = datetime(2026, 12, 15, 18, 30, 5, tzinfo=PARIS)
        self.dossier("2026-12-15_18h30_reel", video=30, couverture=True)
        self.api.statuts["C101"] = ["IN_PROGRESS", "IN_PROGRESS", "FINISHED"]
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        creation = self.api.creations()[0]
        self.assertEqual(creation["media_type"], "REELS")
        self.assertTrue(creation["video_url"].endswith("/reel.mp4"))
        self.assertTrue(creation["cover_url"].endswith("/couverture.jpg"))
        self.assertEqual(creation["share_to_feed"], "true")
        self.assertEqual(self.sommeils, [20, 20])
        self.assertEqual(self.api.publications()[0]["creation_id"], "C101")

    def test_image_seule(self):
        self.maintenant = datetime(2026, 12, 15, 12, 31, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1, alt="Alt")
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        creation = self.api.creations()[0]
        self.assertNotIn("media_type", creation)
        self.assertEqual(creation["alt_text"], "Alt")
        self.assertEqual(self.sommeils, [])  # en retard d'une minute : publie tout de suite

    def test_rien_a_faire(self):
        self.dossier("2026-12-15_18h30", images=1)
        self.assertEqual(self.lancer("creneau"), 0)
        self.assertIn("Rien à publier", self.sortie)
        self.assertEqual(self.api.appels, [])

    def test_creneau_manque(self):
        self.maintenant = datetime(2026, 12, 15, 15, 0, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30_vieux", images=1)
        self.assertEqual(self.lancer("creneau"), 1)
        self.assertTrue((self.tmp / "manque" / "2026-12-15_12h30_vieux" / "raison.txt").exists())
        self.assertEqual(self.api.publications(), [])

    def test_doublon_evite(self):
        self.maintenant = datetime(2026, 12, 15, 12, 35, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=2, legende="Même   légende\n#ia")
        self.api.medias_recents = [{
            "id": "M999", "caption": "Même légende #ia", "permalink": "https://www.instagram.com/p/X/",
            "timestamp": (self.maintenant - timedelta(minutes=4)).astimezone(publier.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000"),
        }]
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        self.assertEqual(self.api.creations(), [])
        self.assertTrue((self.tmp / "publie" / "2026-12-15_12h30" / "resultat.json").exists())

    def test_panne_passagere(self):
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        self.api.pannes = 2
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        self.assertEqual(self.sommeils[:2], [5, 15])
        self.assertEqual(len(self.api.publications()), 1)

    def test_alt_refuse_sur_carrousel(self):
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=2, alt="Alt")
        self.api.refuser_alt = True
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        self.assertEqual(len(self.api.publications()), 1)

    def test_media_refuse(self):
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        self.api.statuts["C101"] = ["ERROR"]
        self.assertEqual(self.lancer("creneau"), 1)
        self.assertIn("refusé", self.sortie)
        self.assertTrue((self.tmp / "a-publier" / "2026-12-15_12h30").exists())  # reste dans la file

    def test_fichier_pas_en_ligne(self):
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        os.environ["MEDIA_BASE_URL"] = f"http://127.0.0.1:{self.api.port}/pages/ailleurs"
        self.assertEqual(self.lancer("creneau"), 1)
        self.assertIn("GitHub Pages", self.sortie)
        self.assertEqual(self.api.creations(), [])

    def test_essai_ne_publie_rien(self):
        self.dossier("2026-12-15_12h30", images=2)
        self.assertEqual(self.lancer("creneau", "--essai"), 0, self.sortie)
        self.assertEqual(self.api.creations(), [])
        self.assertEqual(self.sommeils, [])
        self.assertIn("bien en ligne", self.sortie)

    def test_essai_verifie_le_jeton_meme_file_vide(self):
        self.assertEqual(self.lancer("creneau", "--essai"), 0, self.sortie)
        self.assertIn("Jeton accepté, compte : @valentinvasiu", self.sortie)
        self.assertIn("2 publication(s) sur 50", self.sortie)

    def test_essai_jeton_refuse(self):
        os.environ["IG_TOKEN"] = "MAUVAIS"
        self.assertEqual(self.lancer("creneau", "--essai"), 1)
        self.assertIn("inaccessible", self.sortie)

    def test_dossier_force(self):
        self.dossier("2026-12-20_12h30_plus-tard", images=1)
        self.assertEqual(self.lancer("creneau", "--dossier", "2026-12-20_12h30_plus-tard"), 0, self.sortie)
        self.assertEqual(len(self.api.publications()), 1)
        self.assertEqual(self.sommeils, [])

    def test_jeton_absent(self):
        os.environ["IG_TOKEN"] = ""
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        self.assertEqual(self.lancer("creneau"), 1)
        self.assertIn("IG_TOKEN", self.sortie)

    def test_jeton_invalide(self):
        os.environ["IG_TOKEN"] = "MAUVAIS"
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        self.assertEqual(self.lancer("creneau"), 1)
        self.assertIn("Compte Instagram inaccessible", self.sortie)
        self.assertTrue((self.tmp / "a-publier" / "2026-12-15_12h30").exists())


class Connexions(Base):
    def test_adresse_selon_le_jeton(self):
        os.environ.pop("IG_API_BASE")
        self.assertEqual(publier.api_base("IGAAabc"), "https://graph.instagram.com/v27.0")
        self.assertEqual(publier.api_base("EAAGabc"), "https://graph.facebook.com/v27.0")

    def test_compte_par_les_pages(self):
        appels_avant = len(self.api.appels)
        ig_id, pseudo = publier.compte(publier.API("JETON"))
        self.assertEqual((ig_id, pseudo), ("1789", "valentinvasiu"))
        self.assertEqual(self.api.appels[appels_avant][1], "/v27.0/me/accounts")

    def test_compte_impose(self):
        os.environ["IG_USER_ID"] = "1789"
        try:
            self.assertEqual(publier.compte(publier.API("JETON")), ("1789", "valentinvasiu"))
        finally:
            os.environ.pop("IG_USER_ID")

    def test_publication_jeton_facebook(self):
        self.maintenant = datetime(2026, 12, 15, 12, 30, tzinfo=PARIS)
        self.dossier("2026-12-15_12h30", images=1)
        self.assertEqual(self.lancer("creneau"), 0, self.sortie)
        self.assertEqual(len(self.api.publications()), 1)


class Jeton(Base):
    def test_jeton_permanent(self):
        os.environ["IG_TOKEN"] = "EAAGpermanent"
        cible = self.tmp / "jeton"
        self.assertEqual(self.lancer("jeton", str(cible)), 0)
        self.assertFalse(cible.exists())
        self.assertIn("n'expire pas", self.sortie)

    def test_renouvellement(self):
        os.environ["IG_TOKEN"] = "IGJETON"
        cible = self.tmp / "jeton"
        self.assertEqual(self.lancer("jeton", str(cible)), 0)
        self.assertEqual(cible.read_text(), "NOUVEAU")
        self.assertIn("60 jours", self.sortie)
        self.assertNotIn("NOUVEAU", self.sortie)


if __name__ == "__main__":
    unittest.main()
