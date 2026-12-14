# Publication automatique sur Instagram

Ce dépôt publie tout seul sur @valentinvasiu, à l'heure prévue, même si le Mac est éteint.
Tout se passe sur les serveurs de GitHub.

## Le principe

```
a-publier/                         ← la file d'attente : un dossier par publication
  2026-12-21_12h30_avis-google/    ← date et heure de Paris, puis un libellé libre
    01.jpg 02.jpg … 10.jpg         ← carrousel (une seule image = post simple)
    legende.txt
    texte-alternatif.txt           ← facultatif, mis sur la 1re image
  2026-12-21_18h30_reel-du-soir/
    reel.mp4
    couverture.jpg                 ← facultatif
    legende.txt
publie/                            ← rempli par GitHub après chaque publication
  journal.md                       ← date, dossier et lien de chaque publication
manque/                            ← créneaux ratés de plus de 2 h (rien n'est publié en retard)
```

GitHub se réveille **chaque heure à :45**. S'il trouve une publication prévue dans l'heure qui suit,
il attend l'heure pile, l'envoie à Instagram, puis range le dossier dans `publie/`.
Les heures sont en heure de Paris : le passage à l'heure d'été se fait tout seul.

## Au quotidien

Préparer une publication depuis un dossier de semaine (convertit les PNG en JPEG) :

```bash
python3 scripts/publier.py ajouter ../semaine-14-19-dec/1-lun14-carrousel-demarrer-4-semaines "2026-12-21 12:30"
```

Voir la file d'attente, puis tout contrôler :

```bash
python3 scripts/publier.py liste
```

```bash
python3 scripts/publier.py verifier
```

Envoyer à GitHub (c'est ce geste qui programme les publications) :

```bash
git add -A && git commit -m "Semaine du 21 décembre" && git push
```

- **Corriger** une légende : modifier `legende.txt` et pousser avant l'heure.
- **Annuler** : supprimer le dossier et pousser.
- **Décaler** : renommer le dossier et pousser.
- **Publier tout de suite** : onglet *Actions* → *Publier sur Instagram* → *Run workflow*,
  indiquer le nom du dossier et décocher *Essai*.

En cas d'échec, GitHub envoie un e-mail. Le détail est dans l'onglet *Actions*.

## Mise en route (une seule fois)

### 1. GitHub Pages

Instagram va chercher les images et la vidéo à une adresse publique : celle de GitHub Pages.
*Settings* → *Pages* → *Source : Deploy from a branch* → branche `main`, dossier `/ (root)` → *Save*.

### 2. Compte Instagram professionnel

Dans l'appli Instagram : le compte doit être **Créateur** ou **Entreprise**
(Paramètres → Type de compte et outils).

### 3. Jeton Instagram → secret `IG_TOKEN`

Depuis fin 2026, les nouvelles apps Meta passent par la **connexion unifiée** (Facebook Login for Business).
Son jeton d'utilisateur système **n'expire jamais**.

1. App Meta « Publication auto VV » (developers.facebook.com), rattachée au portefeuille business
   « Valentin Vasiu ». Cas d'utilisation : *Gérer les messages et les contenus sur Instagram*.
2. *Rôles dans l'application* → @valentinvasiu en **Testeur(se) Instagram**, invitation acceptée dans
   Instagram → Paramètres → *Applications et sites web* → *Invitations de testeur*.
3. *Cas d'utilisation* → *API setup with Unified login* → *2. Générez des tokens d'accès* → *Ajouter un compte*.
   Autorisations nécessaires : `instagram_basic` et `instagram_content_publish`.
4. Copier le jeton, puis dans ce dépôt : *Settings* → *Secrets and variables* → *Actions*
   → *New repository secret* → nom `IG_TOKEN`, valeur : le jeton.
5. Si l'essai (étape 5) dit « compte Instagram introuvable » : *Variables* → `IG_USER_ID` = l'identifiant
   du compte Instagram professionnel.

Le script reconnaît le type de jeton : `EAA…` (connexion unifiée, graph.facebook.com) ou `IG…`
(ancienne connexion Instagram, graph.instagram.com).

### 4. Renouvellement du jeton (seulement pour un jeton `IG…`)

Inutile avec la connexion unifiée. Avec un jeton `IG…` (60 jours), le workflow
*Renouveler le jeton Instagram* le prolonge chaque lundi s'il peut réécrire le secret :
créer un jeton GitHub ([github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new),
ce dépôt seulement, *Secrets : Read and write*) et l'enregistrer comme secret `GH_PAT`.

### 5. Premier essai

*Actions* → *Publier sur Instagram* → *Run workflow* avec *Essai* coché :
le script vérifie le jeton, les dossiers et l'accès aux fichiers en ligne, **sans rien publier**.

## Bon à savoir

- **Pas de musique sur les réels** : l'API ne le permet pas (comme la programmation sur instagram.com).
- **JPEG uniquement**, 10 images au maximum, format entre 4:5 et 1,91:1 ;
  réel de 3 s à 15 min, moins de 100 Mo (limite de GitHub).
- **Doublons impossibles** : avant de publier, le script regarde les dernières publications du compte ;
  une légende identique publiée dans les 36 h n'est pas republiée.
- **Retard toléré** : 2 h par défaut. Pour changer : *Settings* → *Variables* → `RETARD_MAX_MIN`.
- **Les fichiers sont publics** sur GitHub Pages dès qu'ils sont poussés, donc avant leur publication.
  Après publication, les images et vidéos sont retirées de `publie/` (seuls les textes restent).
- Le dépôt grossit d'environ 1 Go par an d'historique au rythme de 2 publications par jour.
  Au-delà de 2 Go, repartir d'un dépôt neuf (copier `scripts/`, `.github/`, `tests/`, ce fichier).

## Pour le développeur

`scripts/publier.py` n'a aucune dépendance (Python 3.9+). Tests contre une fausse API Instagram :

```bash
python3 -m unittest discover -s tests -v
```

API utilisée : API Instagram, `graph.facebook.com/v27.0` (connexion unifiée) ou `graph.instagram.com/v27.0`
(version à mettre à jour vers 2028 : constante `API_VERSION` dans le script, ou variable `IG_API_BASE`).
