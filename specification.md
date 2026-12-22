# Urban-Project-Watcher — Spécification

> Document de référence pour l'implémentation. Il complète [user-spec.md](user-spec.md) (besoin initial) avec les décisions prises lors de la revue.

## 1. Objectif

Surveiller automatiquement les annonces de projets urbanistiques publiées par les communes, les stocker, les afficher (liste + carte) et notifier les utilisateurs lorsqu'une nouvelle annonce concerne une zone qui les intéresse.

### Périmètre v1

- Une seule commune : **Liège**.
- Interface web **bilingue** : **anglais (par défaut)** et **français** (voir §7.5).
- Code, documentation technique et README **en anglais** (voir §3.1).
- Usage **privé** (quelques utilisateurs), avec comptes **admin** et **user**.
- Alertes sur **nouvelles annonces** uniquement, par **email** et **Discord**.
- Déploiement via Docker Compose, accessible en HTTP direct sur le réseau local et en HTTPS derrière un reverse proxy. On suit les conventions des logiciels self-hosted type Sonarr/Radarr (§10 à §12).

### Hors périmètre v1 (mais l'architecture ne doit pas l'empêcher)

- Autres communes (ajout prévu, voir §4.2).
- Langues d'interface autres que l'anglais et le français (voir §7.5).
- Autres canaux de notification (Telegram, ntfy…) (voir §9.4).
- Alertes sur modification d'annonce ou rappel avant fin de réclamation.
- Inscription libre, confirmation d'email, réinitialisation de mot de passe par email.

## 2. Architecture générale

```
                ┌──────────────────── conteneur urban-project-watcher ───────────────────┐
                │                                                                        │
 Site Liège ◄───┤  Scheduler ──► Connecteur Liège ──► Normalisation ──► Détection        │
                │  (APScheduler)                     + validation      nouveau/modifié/  │
                │                                                      retiré            │
                │                                                         │              │
 Nominatim ◄────┤                                       Géocodage ◄───────┤              │
                │                                                         ▼              │
                │                                                   SQLite (volume)      │
                │                                                         │              │
                │                                     Moteur d'alertes ◄──┘              │
 Gmail SMTP ◄───┤                                          │                             │
 Discord    ◄───┤                                     Notifieurs                         │
                │                                                                        │
 Proxy ────────►│  Application web (FastAPI) : liste, carte, détail, alertes, admin      │
                └────────────────────────────────────────────────────────────────────────┘
```

Un **seul conteneur** : l'application web et le scheduler tournent dans le même processus. Avec ce volume de données, un worker séparé n'apporte rien.

## 3. Stack technique

| Élément | Choix | Raison |
|---|---|---|
| Langage | Python 3.12 | Écosystème de scraping mature, simple à maintenir |
| Web | FastAPI + Jinja2 + HTMX | Rendu serveur et interactivité légère, sans build front séparé |
| Carte | Leaflet + Leaflet.markercluster, tuiles OpenStreetMap | Gratuit, léger, standard |
| HTTP / parsing | httpx + BeautifulSoup4 (lxml) | |
| Planification | APScheduler (dans le processus) | Pas de cron externe |
| ORM / migrations | SQLAlchemy 2 + Alembic | Schéma versionné ; passage à PostgreSQL possible plus tard |
| Base | **SQLite** (mode WAL) | Voir §6.1 |
| Auth | Sessions par cookie signé, mots de passe hachés en Argon2 | |
| i18n | Babel / gettext (`.po`) | Voir §7.5 |
| Tests | pytest + pages HTML de Liège enregistrées (fixtures) | Pour vérifier le parsing sans dépendre du site |

### 3.1 Conventions de langue

La présente spécification est en français. **Tout ce qui est livré dans le dépôt est en anglais**, en prévision d'une publication sur GitHub :

- code : identifiants, commentaires, docstrings ;
- messages de log et messages d'erreur techniques ;
- `README.md`, documentation technique, `.env.example`, `docker-compose.yml` commenté ;
- messages de commit ;
- noms de tables et de colonnes (déjà le cas dans §6.2).

Exceptions :

- les textes affichés à l'utilisateur passent par les catalogues de traduction (§7.5) ;
- dans un connecteur, les libellés du site source restent dans leur langue (ex. `"Num dossier"` pour Liège), puisque ce sont des données à reconnaître.

## 4. Collecte des données

### 4.1 Planification

Chaque connecteur propose deux modes d'exécution :

| Mode | Contenu | Fréquence par défaut | Sert à |
|---|---|---|---|
| **Rapide** | Première page seulement | toutes les **6 h** | Détecter les nouvelles annonces, qui apparaissent toujours en haut de la liste à Liège (§4.3) |
| **Complet** | Toutes les pages | **1 fois par jour** + import initial | Détecter les modifications d'annonces plus anciennes et les retraits |

- Les deux fréquences se règlent dans les paramètres (§11.2). Un décalage aléatoire de quelques minutes est ajouté.
- La prochaine exécution est calculée à partir de la **dernière exécution enregistrée** (y compris manuelle ou en échec), et non du démarrage de l'application : un redémarrage ne la reporte pas. Si elle est déjà en retard au démarrage, elle est lancée peu après. Une exécution complète compte aussi comme une exécution rapide. Les sauvegardes automatiques suivent la même règle, à partir de la dernière sauvegarde automatique.
- Boutons « Lancer maintenant » (rapide / complet) dans l'administration.
- Une seule exécution à la fois par commune (verrou).
- Scraping poli :
  - User-Agent générique ;
  - respect du **`Crawl-delay` du `robots.txt`** du site (120 s pour Liège) entre deux requêtes ;
  - requêtes conditionnelles (`If-None-Match` / `If-Modified-Since`) : si la page n'a pas changé, le serveur répond `304` et rien n'est retraité ;
  - timeouts et 3 tentatives avec délai croissant.

### 4.2 Connecteurs par commune

Chaque portail communal est **complètement différent** : un connecteur ne partage **aucune logique d'extraction** avec les autres. Seul le **contrat de sortie** est commun.

```python
class Connector(Protocol):
    code: str            # "liege"
    name: str            # "Liège"
    def fetch(self, mode: Literal["quick", "full"]) -> FetchResult: ...

@dataclass
class RawAnnouncement:
    source_id: str            # identifiant stable de l'annonce SUR LE SITE (Liège : data-id "13504-g-1")
    file_number: str          # n° de dossier tel qu'affiché : "15433 - D"
    address: str              # "rue de Brumeval 10 à 4020 Jupille"
    subject: str              # objet des travaux
    claim_start: str | None   # texte brut, parsé ensuite
    claim_end: str | None
    source_url: str | None
    raw_fields: dict[str, str]  # TOUS les couples libellé/valeur trouvés, tels quels

@dataclass
class FetchResult:
    announcements: list[RawAnnouncement]
    complete: bool            # True seulement si mode "full" ET toutes les pages lues sans erreur
    pages_read: int
    not_modified: bool        # True si le serveur a répondu 304
    warnings: list[str]
```

- Un connecteur = un module dans `connectors/<code>.py`, enregistré dans un registre. Ajouter une commune revient à écrire ce module et ses tests, puis à l'activer en base.
- La normalisation, la validation, la détection des changements, le géocodage et les alertes sont **génériques** et ne dépendent pas de la commune.

### 4.3 Connecteur Liège

Analyse du site réalisée le 21/12/2026.

**Source et volume**

- URL : https://www.liege.be/mes-services/urbanisme/enquetes-publiques/annonces-de-projets. C'est un site Plone (plateforme iMio), servi via Cloudflare.
- Volume observé : **110 annonces** sur **2 pages**, soit environ 3,5 mois d'historique (enquêtes du 07/09 au 22/12/2026) et environ **30 nouvelles annonces par mois**.
- Les anciennes annonces disparaissent du site : le retrait est le **cycle de vie normal** d'une annonce, pas une exception.
- Il n'y a pas de page de détail par annonce : tout est sur la page de liste.

**Structure HTML**

```html
<div class="sortable-section sectiontext col-sm-6" data-id="15433-d">
  <a id="section-15433-d" name="section-15433-d"></a>
  <div class="container section-container ...">
    <h2 class="section-title"><a ...>Rue de Brumeval 10 à 4020 Jupille</a></h2>
    <div class="body-section ... collapse" id="body-section-15433-d">
      <div class="text" id="displayText_…">
        <p><strong>Num dossier :</strong> 15433 - D</p>
        <p><strong>Adresse de travaux :</strong> rue de Brumeval 10 à 4020 Jupille</p>
        <p><strong>Objet des travaux :</strong> rénover et transformer …</p>
        <p><strong>Date de début de la période de réclamation :</strong> 22/12/2026</p>
        <p><strong>Date de fin de la période de réclamation :</strong> 14/01/2026</p>
```

- **Une annonce = un bloc `div.sortable-section[data-id]`**.
- **`data-id`** est l'identifiant Plone de la section. Il est unique sur la page et stable : c'est le `source_id`. Exemples : `15433-d`, `copy_of_14497-d`, `13504-g-1`.
- **Champs** : chaque `<p>` contient un libellé en `<strong>` suivi de la valeur. Il faut parser **par libellé**, de façon tolérante. On a observé un espace dans le `<strong>` (`Adresse de travaux : </strong>Rue…`), une valeur collée au libellé et des espaces superflus. Tous les couples sont conservés dans `raw_fields`.
- **Blocs à ignorer** : un bloc sans libellé « Num dossier » n'est pas une annonce. Par exemple, la section `data-id="preambule"` contient les instructions pour introduire une réclamation et se trouve **au milieu de la liste**.
- Le titre `h2` reprend l'adresse, avec une casse différente. Il n'est pas utilisé, sauf en secours si le champ adresse manque.
- **Lien source** : `<url de la liste>#section-<data-id>`.

**Pagination**

- Paramètre Plone `?b_start:int=70` : **70 sections par page**, préambule compris.
- On suit le lien `li.page-item.next > a` tant qu'il existe, avec un plafond de sécurité de 20 pages.
- Une page hors limite renvoie `200` avec une liste vide, pas d'erreur. Il faut donc s'arrêter sur l'absence du lien « suivant », pas sur un code HTTP.
- Le paramètre `b_size` est ignoré par le site : impossible de tout récupérer en une seule requête.
- **Ordre** : du plus récent au plus ancien (par date de début), avec de légères irrégularités dues à la saisie manuelle. Les nouvelles annonces sont insérées en tête, ce qui justifie le mode rapide « page 1 ».
- Pendant les 120 s entre deux pages, une insertion en tête décale les annonces d'une page à l'autre : une annonce peut apparaître deux fois (dédoublonnage par `source_id`) ou être manquée (d'où la règle des 2 exécutions complètes pour les retraits, §4.5).

**`robots.txt`** (servi par `static.imio.be/robots.txt`)

- `Crawl-delay: 120`, respecté.
- **`Disallow: /*?b_start*`** : la pagination est interdite aux robots. **Décision : on pagine quand même** (mode complet), compte tenu du très faible volume : 2 requêtes par jour, espacées de 120 s.
- Le paramètre **« Pagination (mode complet) »** (§11.2), activé par défaut, permet de la **désactiver** au besoin. Désactivé, seul le mode rapide tourne : les nouvelles annonces sont toujours détectées, mais plus les retraits ni les modifications au-delà de la page 1, et l'import initial se limite à la page 1. L'interface l'indique par un avertissement.

**Cache HTTP** : la page renvoie `ETag` et `Last-Modified` (`s-maxage=900`), ce qui permet les requêtes conditionnelles de §4.1.

### 4.4 Normalisation et validation

**N° de dossier**

- Formats observés : `15433 - D`, `14172 -D`, `19475-C`. On les normalise en `15433-D` (chiffres, tiret, lettre en majuscule) et on conserve la valeur d'origine.
- Ce **n'est pas une clé d'unicité** : voir §4.5.

**Dates**

- **Parsing tolérant** : format attendu `dd/mm/yyyy`, mais on accepte aussi `-` ou `.` comme séparateur, un jour ou un mois sur un chiffre, une année sur 2 chiffres, la date en toutes lettres (`22 décembre 2026`) et du texte autour (`du 22/12/2026`). Une date illisible est stockée à `NULL` avec une anomalie (§4.8).
- **Contrôle de vraisemblance**, après le parsing : une période est **plausible** si
  - la durée (fin − début) est comprise entre 7 et 60 jours ;
  - le début est proche de la date de détection : au plus 60 jours avant, au plus 30 jours après.

  Durées observées à Liège : 14 à 23 jours (les enquêtes qui couvrent les fêtes sont plus longues).
- **Correction automatique**, si la période n'est pas plausible :
  - on essaie des corrections d'**une seule** date à la fois : année ±1 sur la fin ou sur le début, inversion jour/mois si elle donne une date valide ;
  - si **exactement une** correction rend la période plausible, elle est appliquée et l'annonce est marquée « date corrigée » ;
  - sinon (aucune correction ou plusieurs possibles), les dates sont gardées telles quelles et l'annonce est marquée `data_warning`.
- **Cas réel** : 5 annonces sur 110 ont une fin antérieure au début, avec une erreur d'année (22/12/2026 → 14/01/2026, au lieu de 14/01/2027). La règle les corrige en ajoutant un an à la fin.
- Le texte brut est toujours conservé, et chaque correction ou incohérence est enregistrée comme anomalie. Si la commune corrige ensuite sa page, une nouvelle version est simplement créée.

**Adresse**

- Conservée brute. Une forme normalisée est calculée pour la recherche et le matching : minuscules, sans accents ni ponctuation, abréviations développées (`r.` → `rue`, `av.` → `avenue`, `bd` → `boulevard`…).
- Code postal et localité : extraits après le **dernier** ` à ` suivi de 4 chiffres. Le ` à ` sert aussi pour des plages de numéros (`Bd Trimorin 35 à 39 à 4000 LIEGE`).
- Localités observées : Liège (écrit aussi `LIEGE` ou `LIÈGE`), Grivegnée, Jupille, Angleur, Rocourt, Wandre, Sclessin, Bressoux, Chênée. Ce sont les anciennes communes fusionnées, utiles comme filtre.
- **Adresses multiples** (environ 15 % des annonces), découpées au mieux en sous-adresses :
  - `La Clairlenoy 28 et 29` : une rue, plusieurs numéros ;
  - `rue Saint-Monlenoy 438, 440 et 442` ;
  - `Bd Trimorin 35 à 39` : plage de numéros ;
  - `rue de Rolombrin 26 et rue Salumiel 37` : plusieurs rues ;
  - `rues du Tournevent, 58 et Firmin Testard, 1` : type de voie au pluriel, partagé par les deux rues ;
  - `rue de Triveffroy, 808` : virgule avant le numéro.
  
  Le découpage produit une liste de sous-adresses (rue, numéro(s)), toutes rattachées au même code postal et à la même localité. Si le découpage échoue, l'adresse complète forme une seule sous-adresse.

### 4.5 Détection des changements

**Le n° de dossier ne permet pas d'identifier une annonce.** Trois cas réels :

| Dossier | Constat | Interprétation |
|---|---|---|
| `14815-G` | 2 annonces, même adresse, enquêtes du 01/10 et du 04/11 | **Nouvelle enquête** pour le même dossier : c'est une nouvelle annonce, qui doit déclencher les alertes |
| `13504-G` | 2 annonces avec des adresses et objets différents (rue Brulistre 334 / rue d'Otrimaquin 23) | Probablement une erreur de saisie de la commune : ce sont deux annonces distinctes |
| `19941-D` | 2 sections (`19941-d` et `copy_of_19941-d`) au contenu identique | **Doublon** de publication |

Règles :

- **Identité d'une annonce** : `(commune, source_id)`. Le n° de dossier normalisé est un attribut indexé qui sert à regrouper les annonces d'un même dossier.
- **Doublon** : un nouveau `source_id` dont le dossier, l'adresse et les dates sont identiques à ceux d'une annonce existante est rattaché à celle-ci comme alias (`source_aliases`). Il ne crée pas d'annonce et n'envoie pas d'alerte.
- **Remplacement** : la commune peut supprimer une section et la recréer pour corriger une erreur, ce qui produit un nouveau `source_id`. On traite comme une **correction** un nouveau `source_id` qui remplit trois conditions :
  - même dossier normalisé et même adresse normalisée qu'une annonce existante ;
  - période de réclamation qui **chevauche** celle de l'annonce existante ;
  - annonce existante absente du site ou retirée depuis moins de 30 jours.

  Le nouveau `source_id` devient l'identifiant principal, l'ancien passe en alias, et une nouvelle version est créée. Il n'y a pas d'alerte.
- À l'inverse, une période qui commence **après la fin** de la précédente correspond à une **nouvelle enquête** (cas `14815-G`) : nouvelle annonce, avec alertes.
- Une annonce est considérée **présente** sur le site si son `source_id` **ou l'un de ses alias** est présent.

| Situation | Action |
|---|---|
| `source_id` inconnu, pas un doublon | Création de l'annonce + version 1. `first_seen_at` = maintenant. **Déclenche les alertes** (sauf import initial). |
| `source_id` connu, contenu identique | Mise à jour de `last_seen_at`. |
| `source_id` connu, contenu différent | Nouvelle **version** (historique complet conservé), annonce mise à jour, re-géocodage si l'adresse a changé. Pas d'alerte en v1. |
| Annonce connue absente du site | Marquée **retirée** (`removed_at`) seulement après **2 exécutions complètes consécutives** (`complete = true`) où elle est absente. Cela évite les faux retraits dus à une erreur de page ou au décalage de pagination. |
| Annonce retirée qui réapparaît | `removed_at` remis à `NULL`, événement consigné dans l'historique. |

Chaque version conserve le **contenu brut extrait** (JSON) pour garder le maximum d'informations.

### 4.6 Import initial

Lors de la première exécution complète réussie d'une commune, toutes les annonces trouvées sont importées et marquées `initial_import = true`. **Aucune alerte n'est envoyée** pour elles. Pour Liège, cela représente environ 110 annonces.

### 4.7 Surveillance du scraper

L'admin est notifié (sur ses canaux, voir §9) quand :

- une exécution échoue (erreur réseau, HTTP, parsing) ;
- une exécution réussie ne trouve **aucune annonce**, signe probable d'un changement de structure du site ;
- le nombre d'annonces d'une exécution complète chute fortement par rapport à la précédente (ex. −50 %) ;
- un bloc ressemble à une annonce mais il manque des champs obligatoires, ou une date a été corrigée ou est incohérente (§4.4).

Pour éviter le spam, une même anomalie n'est notifiée qu'une fois, jusqu'au retour à la normale, qui fait lui aussi l'objet d'une notification.

Chaque exécution est journalisée dans `scrape_run`, consultable dans l'administration.

### 4.8 Robustesse face aux erreurs de la source

Le site de Liège contient déjà plusieurs types d'erreurs (années, doublons, numéros de dossier réutilisés, fautes de frappe comme « régularisatio » ou « moidification »). D'autres apparaîtront. Plutôt que de traiter chaque cas séparément, la collecte suit cinq principes.

**1. Ne jamais perdre une annonce à cause d'une erreur**

- Chaque bloc est traité **isolément** : une exception sur une annonce est consignée comme anomalie et n'interrompt pas l'exécution.
- Un bloc incomplet est **conservé** dès qu'il a un `source_id` et au moins une adresse ou un n° de dossier. Les champs manquants sont stockés à `NULL` et l'annonce est marquée `data_warning`. Elle apparaît dans la liste et peut déclencher les alertes texte.
- Un bloc sans aucun champ reconnaissable n'est pas importé. Il est consigné comme anomalie, avec son HTML.

**2. Parser de façon tolérante**

- **Extraction par libellés sur le texte du bloc**, et non sur la structure `<p><strong>` : le texte complet est découpé sur les libellés connus. Le parsing résiste ainsi à un `<br>` à la place des `<p>`, à des balises imbriquées ou à tous les champs dans un seul paragraphe.
- **Libellés reconnus par synonymes**, normalisés (casse, accents, ponctuation, espaces insécables). Par exemple « Num dossier » = « N° de dossier » = « Numéro de dossier ». Un libellé inconnu est conservé dans `raw_fields` et signalé comme anomalie : c'est souvent le premier signe d'une évolution du site.
- Nettoyage systématique des espaces insécables, entités HTML et espaces multiples.
- **`source_id` de secours** : si `data-id` venait à manquer, un identifiant est calculé à partir du dossier et de l'adresse normalisés, avec une anomalie.

**3. Protéger contre les erreurs de masse (disjoncteurs)**

Une erreur du site ou du parser ne doit pas se transformer en avalanche de notifications, ni effacer l'historique.

| Situation | Seuil par défaut | Réaction |
|---|---|---|
| Trop de **nouvelles annonces** en une exécution (renommage massif des sections, migration du site, parser cassé) | > 15 (observé : environ 1 par jour) | Les annonces sont créées, mais leurs alertes sont **retenues** (statut `held`). L'admin est notifié et choisit dans l'interface : **envoyer** ou **ignorer**. |
| Trop de **retraits** en une exécution complète (lien « suivant » cassé, page partielle) | > 20 % des annonces actives ou > 15 | Les retraits **ne sont pas appliqués** et l'admin est notifié. Ils seront appliqués si les exécutions suivantes confirment. |
| Page de maintenance, page de challenge Cloudflare, page vide | 0 annonce, ou absence des marqueurs attendus | L'exécution est marquée `failed` : pas de création, pas de retrait. |

Les seuils sont réglables dans les paramètres (§11.2).

**4. Pouvoir rejouer après correction**

- Le **HTML brut de chaque page** récupérée est archivé (compressé, rétention 60 jours, table `scrape_page`).
- Après une correction du parser, la commande d'administration **« Retraiter »** relance la normalisation sur les pages archivées, sans requête vers le site. Les annonces sont mises à jour par versions, **sans alertes**.
- Les **corpus de test** contiennent les pages réelles de Liège et un fichier de cas tordus (une ligne par anomalie rencontrée). Chaque nouvelle anomalie découverte en production y est ajoutée avec le comportement attendu.

**5. Permettre la correction manuelle**

- L'admin peut **corriger** dans l'interface le n° de dossier, l'adresse, les dates et la position d'une annonce. Les corrections sont stockées à part (`field_overrides`) et priment sur la valeur de la source.
- Si la commune modifie ensuite la valeur d'origine d'un champ corrigé à la main, la correction est conservée mais une anomalie le signale à l'admin, qui choisit de la garder ou non.
- Une page **Anomalies** recense toutes les anomalies ouvertes (date corrigée, champ manquant, libellé inconnu, disjoncteur déclenché, géocodage hors commune…), avec un lien vers l'annonce et un bouton « Acquitter ».
- Les annonces dont une date a été corrigée automatiquement le signalent aussi dans les notifications (« date corrigée automatiquement, valeur publiée : … »).

## 5. Géocodage

- Service : **Nominatim (OpenStreetMap)**, en respectant sa politique d'utilisation : 1 requête/s maximum, User-Agent identifiant l'application (générique, sans donnée personnelle), cache des résultats. Avec environ 30 annonces par mois, la charge est négligeable.
- **Chaque sous-adresse** (§4.4) est géocodée séparément, avec un plafond de 5 par annonce. Pour une plage `35 à 39`, seul le premier numéro est géocodé.
- Requête structurée (rue, n°, code postal, localité, `countrycodes=be`). La localité est une ancienne commune (Grivegnée, Rocourt…) : en cas d'échec, nouvel essai avec « Liège » comme ville, puis sur la rue seule, qui donne une précision « rue ».
- **Contrôle de cohérence** : la recherche est limitée à l'emprise de la commune (`viewbox` + `bounded`). Tout résultat hors du territoire de la commune est rejeté, avec une anomalie, ce qui évite de placer une « rue de la Loi » à Bruxelles. Si le code postal renvoyé diffère de celui de l'annonce, le résultat est classé `approximate`.
- Si la requête structurée échoue (faute de frappe dans le nom de rue), on fait un dernier essai en recherche libre, limitée à la commune.
- Statut stocké par sous-adresse : `ok` (adresse), `approximate` (rue / localité), `failed`, `manual`.
- Le **point principal** d'une annonce est celui de la première sous-adresse géocodée. La carte et la mini-carte l'utilisent ; le détail affiche toutes les sous-adresses.
- Les annonces sans aucun point restent visibles dans la liste mais pas sur la carte. Elles sont recensées dans l'administration, où l'admin peut **placer le point à la main** sur une carte.
- Les échecs sont retentés automatiquement lors des exécutions suivantes (nombre limité de tentatives).


## 6. Données

### 6.1 Choix de SQLite

- Volume très faible : environ 350 annonces par an pour Liège (§4.3).
- Un seul fichier dans un volume : pas de second conteneur, sauvegarde triviale, adapté à un petit serveur.
- Recherche plein texte intégrée (FTS5). Le calcul de distance pour les alertes par rayon se fait dans l'application (haversine).
- Mode WAL activé pour que l'interface puisse lire pendant que le scraper écrit.
- Grâce à SQLAlchemy + Alembic, une migration vers PostgreSQL/PostGIS reste possible si l'usage change d'échelle.

### 6.2 Modèle

```
municipality
  id, code (unique), name, connector_code, enabled, created_at

announcement
  id, municipality_id → municipality
  source_id                                -- unique (municipality_id, source_id)
  source_aliases (JSON)                    -- source_id des doublons rattachés
  file_number_raw, file_number_key         -- indexé, NON unique (§4.5)
  address_raw, address_normalized, postcode, locality
  subject
  claim_start (date, null), claim_end (date, null)
  claim_start_raw, claim_end_raw, date_corrected (bool)
  source_url
  latitude, longitude                      -- point principal (copie de la 1re sous-adresse géocodée)
  first_seen_at, last_seen_at, removed_at (null), missing_full_runs (int)
  initial_import (bool), data_warning (text, null)
  field_overrides (JSON)                   -- corrections manuelles de l'admin (§4.8)
  current_version

announcement_address                       -- sous-adresses (§4.4)
  id, announcement_id → announcement, position
  raw, street, numbers, street_normalized
  latitude, longitude, geocode_status, geocode_precision, geocode_attempts

announcement_version
  id, announcement_id → announcement, version
  file_number_raw, address_raw, subject, claim_start, claim_end, source_url
  raw_payload (JSON), change_type (created | updated | removed | reappeared)
  detected_at, scrape_run_id → scrape_run

scrape_run
  id, municipality_id, mode (quick | full), started_at, finished_at
  status (success | not_modified | partial | failed), pages_read
  found, created, updated, removed, warnings (JSON), error
  breaker_tripped (null | new_flood | removal_flood)

scrape_page                                -- archive du HTML brut (§4.8), rétention 60 j
  id, scrape_run_id → scrape_run, url, http_status, fetched_at
  etag, last_modified, content_gzip (blob)

anomaly
  id, municipality_id, announcement_id (null), scrape_run_id (null)
  kind (date_corrected | date_inconsistent | missing_field | unknown_label | unparsable_block
        | geocode_out_of_area | breaker | override_conflict | ...)
  details (JSON), created_at, acknowledged_at (null), acknowledged_by

user
  id, email (unique), display_name, password_hash
  role (admin | user), locale (en | fr, défaut = langue par défaut), is_active
  must_change_password, created_at, last_login_at

notification_channel
  id, user_id → user, type (email | discord)
  target (adresse email ou URL de webhook), label, enabled, verified_at
  locale (en | fr, initialisée à la langue du compte du propriétaire)
  include_link (lien vers l'application dans les messages, vrai par défaut)

alert
  id, user_id → user, name, enabled
  municipality_id (null = toutes)
  match_type (text | radius)
  query_text, query_normalized              -- si text
  center_label, latitude, longitude, radius_m -- si radius
  created_at

alert_channel
  alert_id → alert, channel_id → notification_channel

notification
  id, alert_id, announcement_id, channel_id
  status (pending | held | sent | failed | discarded), attempts, error, sent_at
  -- unique (alert_id, announcement_id, channel_id) : jamais deux fois la même notification
```

Toutes les dates/heures sont stockées en **UTC** et affichées dans le fuseau `Europe/Brussels`.

## 7. Interface web

### 7.1 Liste

- Tableau paginé : n° de dossier, adresse, objet, période de réclamation, date de détection, badges (« nouveau », « en cours », « retiré », « ⚠ données »).
- Tri par date de détection (défaut), début ou fin de réclamation.
- **Export CSV et JSON** de toutes les annonces correspondant aux filtres et au tri en cours (pas seulement la page affichée). Colonnes : identifiant, commune, n° de dossier, adresse, code postal, localité, objet, début et fin de réclamation (ISO 8601), état, retirée, latitude, longitude, précision de la position, dates de détection / dernière vue / retrait (UTC), lien source, lien vers la fiche. Le JSON ajoute les sous-adresses avec leur position, ainsi que la date d'export et les filtres appliqués. Le CSV est en UTF-8 avec BOM, séparateur virgule, et neutralise les valeurs qui seraient interprétées comme des formules par un tableur.

### 7.2 Filtres (communs à la liste et à la carte)

- **Plage de dates**, au choix sur : date de détection, début ou fin de réclamation.
- **Raccourci « Enquêtes en cours »** : aujourd'hui ∈ [début, fin].
- **Adresse** et **objet des travaux** : recherche texte **insensible à la casse et aux accents** (« grivegnee » trouve « Grivegnée »).
- Commune (masqué tant qu'il n'y en a qu'une), et **localité** (Grivegnée, Jupille, Angleur…).
- Inclure ou exclure les annonces retirées du site. Elles sont **incluses par défaut** : à Liège, une annonce ne reste en ligne qu'environ 3 mois, et l'historique fait partie de l'intérêt de l'outil.
- Les filtres sont reflétés dans l'URL pour pouvoir partager ou mettre en favori une vue.

### 7.3 Carte

- Carte Leaflet centrée sur Liège, marqueurs regroupés (clustering).
- Couleur de marqueur selon l'état (en cours / à venir / terminée).
- Popup au clic : résumé + lien vers le détail.
- Les annonces au géocodage approximatif sont signalées comme telles.

### 7.4 Détail d'une annonce

- Tous les champs, lien vers la source, dates de détection / dernière vue / retrait.
- **Mini-carte** centrée sur l'emplacement, avec un marqueur par sous-adresse géocodée.
- Mention « date corrigée » (avec la valeur publiée par la commune) le cas échéant.
- **Autres annonces du même dossier** (même n° normalisé), par exemple une nouvelle enquête.
- Historique des versions (ce qui a changé et quand).
- Bouton « Créer une alerte autour de ce lieu ».

### 7.5 Internationalisation

- Toutes les chaînes de l'interface, des emails et des messages Discord passent par gettext. Aucun texte en dur dans les templates.
- Les chaînes source (`msgid`) sont écrites **en anglais** dans le code.
- Deux langues en v1 : **anglais (`en`, langue par défaut)** et **français (`fr`)**. Pour ajouter une langue, il suffit d'ajouter un catalogue `.po`.
- Choix de la langue :
  1. la préférence de l'utilisateur connecté (`user.locale`, modifiable dans son profil) ;
  2. sinon (page de connexion, assistant de premier lancement), l'en-tête `Accept-Language` du navigateur s'il correspond à une langue disponible ;
  3. sinon, la langue par défaut du paramètre §11.2 (`en`).
- Un sélecteur de langue est visible sur la page de connexion. Un compte nouvellement créé prend la langue par défaut.
- Les emails et messages Discord sont rédigés dans la langue du **canal** : elle est enregistrée sur le canal, choisie à l'ajout (langue du compte proposée par défaut) et modifiable ensuite dans la liste des canaux. Changer la langue du compte ne modifie pas celle des canaux existants. Cela permet, par exemple, d'envoyer en français sur un salon Discord partagé alors que le compte est en anglais. Les notifications de surveillance (§4.7) suivent la même règle, sur chaque canal des admins. Les messages de test utilisent la langue du canal testé.
- Dates et nombres sont formatés selon la langue (Babel) : `12/22/2026` ou `Dec 22, 2026` en anglais, `22/12/2026` en français.
- Les données des annonces restent dans leur langue d'origine (non traduites). Les libellés autour d'elles (« Claim period », « Période de réclamation »…) sont traduits.
- Les tests vérifient que les deux catalogues sont complets (aucune chaîne manquante).

## 8. Comptes et rôles

- Pas d'inscription libre : **l'admin crée les comptes** avec un mot de passe provisoire, à changer à la première connexion.
- **Premier lancement** (comme les *arr) : tant qu'aucun compte n'existe, toute requête redirige vers une page de configuration initiale qui crée le **premier admin**. Il n'y a ni identifiant par défaut ni mot de passe dans des variables d'environnement.
- Pas de réinitialisation par email : l'admin peut redéfinir le mot de passe d'un utilisateur.

| Fonction | user | admin |
|---|:-:|:-:|
| Consulter liste, carte, détails | ✅ | ✅ |
| Gérer ses canaux et ses alertes | ✅ | ✅ |
| Changer son mot de passe / sa langue | ✅ | ✅ |
| Gérer les utilisateurs | | ✅ |
| Voir les exécutions du scraper, lancer un scraping | | ✅ |
| Corriger une annonce (champs, position) | | ✅ |
| Page Anomalies, alertes retenues (envoyer / ignorer), « Retraiter » | | ✅ |
| Activer / désactiver une commune | | ✅ |
| Recevoir les notifications de surveillance | | ✅ |

Sécurité de base : protection CSRF sur les formulaires, cookies `HttpOnly`/`SameSite=Lax` (et `Secure` en HTTPS, voir §12.3), limitation des tentatives de connexion. L'option « Authentification désactivée pour les adresses locales » (§11.2) est désactivée par défaut.

## 9. Alertes

### 9.1 Types de zone

- **Texte** : un fragment d'adresse, aussi vague (« rue de Brumeval ») ou précis (« rue de Brumeval 10 ») que souhaité. Il est comparé à l'adresse normalisée (§4.4), ce qui absorbe les variantes de casse, d'accents et d'abréviations. Le type de voie (rue, avenue, place, quai…) est ignoré à la comparaison, pour que « rue Firmin Testard » corresponde à `rues du Tournevent, 58 et Firmin Testard, 1`.
- **Rayon** : un point choisi en saisissant une adresse (géocodée) ou en cliquant sur la carte, plus un rayon (100 m à 5 km, 300 m par défaut). Une annonce correspond si **l'une de ses sous-adresses** géolocalisées est à une distance ≤ rayon. La zone est affichée sur une carte lors de la création.

Une alerte peut être limitée à une commune ou s'appliquer à toutes.

Cliquer sur une alerte ouvre un **aperçu** : toutes les annonces enregistrées qui y correspondent aujourd'hui (y compris anciennes, terminées ou retirées), avec une carte (zone de l'alerte par rayon et points colorés par état), la distance au centre pour une alerte par rayon et un repère « Notifiée » quand une notification a été créée. L'aperçu sert à tester l'alerte ; il ne change pas les règles d'envoi (§9.2). Un bouton **Modifier** y est présent, ainsi que dans la liste des alertes. Après enregistrement, l'utilisateur est renvoyé vers l'aperçu.

L'aperçu propose aussi **« Envoyer une notification de test »** : le message réel que produirait l'alerte pour l'annonce correspondante la plus récente est envoyé sur les canaux actifs de l'alerte, avec un titre préfixé « [Test] » et une mention indiquant que l'annonce n'est pas nouvelle. Rien n'est enregistré : pas de notification en base, aucun effet sur les envois futurs.

### 9.2 Déclenchement

- Après chaque exécution, les annonces **nouvelles** (hors import initial) sont confrontées à toutes les alertes actives.
- Les alertes par rayon sont évaluées **après le géocodage**. Une annonce dont le géocodage échoue ne peut déclencher que des alertes texte. Si elle est géolocalisée plus tard (retry ou correction manuelle), les alertes par rayon sont réévaluées à ce moment.
- Si plusieurs alertes d'un même utilisateur correspondent à la même annonce sur le même canal, **un seul message** est envoyé, qui cite les alertes concernées.
- Les envois en échec sont retentés (3 tentatives) puis marqués `failed`, visibles par l'utilisateur.

### 9.3 Canaux v1

**Email par SMTP**, préconfiguré pour Gmail :

- Serveur `smtp.gmail.com`, port `587`, STARTTLS.
- Authentification avec un **mot de passe d'application** (nécessite la validation en 2 étapes sur le compte Google). Il est conseillé d'en créer un **dédié** à cette application pour pouvoir le révoquer séparément.
- L'expéditeur est l'adresse Gmail elle-même. La limite d'environ 500 emails/jour est largement suffisante.
- Configuré dans Administration → Paramètres → Email (§11.2). L'adresse SMTP sert aussi à l'envoi vers n'importe quel destinataire (canal « email » de chaque utilisateur).

**Discord** : par **webhook**.

- L'utilisateur crée un webhook dans un salon Discord (Paramètres du salon → Intégrations → Webhooks) et colle l'URL dans l'interface.
- Message sous forme d'*embed* : objet, adresse, période de réclamation, lien vers la fiche dans l'application.
- L'URL est validée par un message de test lors de l'ajout du canal.

Les deux canaux ont un bouton **« Envoyer un test »**.

Quand l'annonce est géolocalisée, la notification (email et Discord) contient aussi un **lien OpenStreetMap** vers l'endroit concerné, avec un marqueur sur le point principal (§5). Le libellé précise « emplacement approximatif » si la position n'est pas au numéro.

### 9.4 Extensibilité

Les notifieurs implémentent une interface commune (`send(channel, message)`). Ajouter un canal (Telegram, ntfy…) revient à ajouter une classe et une valeur de `type`, sans toucher au moteur d'alertes. WhatsApp est écarté : son API officielle impose un compte Business vérifié, des modèles de messages validés et un coût par conversation, et les solutions non officielles violent ses conditions d'utilisation.

## 10. Système : journaux, sauvegardes, état

Inspiré des pages « System » de Sonarr/Radarr, accessibles à l'admin.

- **Journaux** : sortie standard (visible avec `docker compose logs`) **et** fichiers rotatifs dans `/config/logs/` (ex. 5 × 1 Mo). Ils sont consultables et téléchargeables depuis l'interface. Le niveau de log (info / debug / trace) se règle dans les paramètres.
- **Sauvegardes** : automatiques (quotidiennes par défaut), avec l'API de backup SQLite, qui reste cohérente même en cours d'écriture. Chaque sauvegarde est une archive `.zip` (base + configuration) dans `/config/backups/`, avec rétention configurable (14 par défaut). Une sauvegarde est aussi faite au démarrage avant chaque migration de la base (§12.1) ; elle compte dans la rétention comme les autres. Depuis l'interface : lancer une sauvegarde manuelle, télécharger une archive, **restaurer** une archive (upload), ce qui redémarre l'application.
- **État** : version de l'application, durée de fonctionnement, taille de la base, chemin des données, prochaine exécution de chaque tâche planifiée (scraping, sauvegarde, nouveaux essais de géocodage), avec un bouton « Exécuter maintenant ».
- Le dossier `/config` peut être inclus dans Hyper Backup.

## 11. Configuration

On suit les conventions des logiciels self-hosted type Sonarr/Radarr : **presque tout se règle dans l'interface**. Le conteneur n'a besoin que de quelques variables d'environnement.

### 11.1 Variables du conteneur

| Variable | Défaut | Rôle |
|---|---|---|
| `PUID` / `PGID` | `1000` / `1000` | Utilisateur / groupe propriétaire des fichiers de `/config` |
| `UMASK` | `022` | Droits des fichiers créés |
| `TZ` | `Europe/Brussels` | Fuseau horaire |

### 11.2 Paramètres de l'application (Administration → Paramètres)

Ils sont stockés dans `/config`. Chacun peut être **forcé par une variable d'environnement** préfixée `UPW__` (ex. `UPW__SERVER__PORT=8785`). Un paramètre forcé ainsi est affiché en lecture seule dans l'interface, avec la mention « défini par l'environnement ».

| Section | Paramètre | Défaut | Rôle |
|---|---|---|---|
| Serveur | Port | `8785` | Port d'écoute dans le conteneur |
| Serveur | URL Base | *(vide)* | Sous-chemin si l'application est servie derrière un proxy sous un chemin (ex. `/urbanisme`) |
| Serveur | **URL externe** (`BASE_URL`) | *(vide)* | Adresse publique utilisée dans les liens des notifications (ex. `https://urbanisme.example.org`). Voir ci-dessous. |
| Serveur | Proxys de confiance | boucle locale et réseaux Docker (`127.0.0.0/8`, `::1`, `172.16.0.0/12`) | Sources dont les en-têtes `X-Forwarded-*` sont acceptés. Les clients du LAN n'en font pas partie : ils ne peuvent pas usurper une adresse via `X-Forwarded-For`. |
| Sécurité | Authentification requise | Toujours | `Toujours` ou `Désactivée pour les adresses locales` (option habituelle des *arr) |
| Général | Langue par défaut | `en` | `en` ou `fr` (§7.5) |
| Collecte | Intervalle du mode rapide | `6` h | §4.1 |
| Collecte | Pagination (mode complet) : activée / intervalle | activée / `24` h | §4.1, §4.3 |
| Collecte | Disjoncteurs : max nouvelles annonces / max retraits | `15` / `20 %` ou `15` | §4.8 |
| Collecte | Rétention des pages HTML archivées | `60` jours | §4.8 |
| Géocodage | URL Nominatim | `https://nominatim.openstreetmap.org` | |
| Email | Serveur, port, chiffrement, utilisateur, mot de passe, expéditeur | `smtp.gmail.com`, `587`, STARTTLS | Avec bouton « Envoyer un email de test » |
| Système | Niveau de log | `info` | |
| Système | Intervalle et rétention des sauvegardes | 1 jour / 14 | |

**URL externe.** Les pages de l'application n'utilisent que des liens **relatifs** : elle fonctionne donc indifféremment via `http://<ip-du-serveur>:8785` ou via le domaine HTTPS, sans configuration. L'URL externe ne sert qu'aux **liens absolus des notifications** (emails, Discord). Si elle est vide, les notifications sont envoyées sans lien. Chaque canal peut aussi refuser ce lien (option « Inclure un lien vers Urban Project Watcher », activée par défaut) ; tant que l'URL externe est vide, l'option est grisée et ne peut pas être modifiée. Les autres liens (OpenStreetMap) restent toujours présents.

**Secrets.** La clé de signature des sessions est **générée automatiquement** au premier démarrage et conservée dans `/config`. Le mot de passe SMTP et les URLs de webhooks Discord sont stockés dans `/config`, comme le font les *arr. Le dossier ne doit donc pas être partagé. Aucun secret dans l'image ni dans le dépôt.

## 12. Livraison et déploiement

### 12.1 Image

- `Dockerfile` multi-stage basé sur `python:3.12-slim`. Les dépendances sont verrouillées dans `uv.lock` et installées avec `uv sync --frozen` : chaque build installe les mêmes versions.
- Point d'entrée : ajuste les droits de `/config` selon `PUID`/`PGID`/`UMASK`, puis lance l'application sous cet utilisateur (jamais en root).
- Au démarrage : si une migration est en attente, sauvegarde de la base (`upw_backup_pre_migration_…`, voir §10), puis migrations Alembic ; si la sauvegarde échoue, la base n'est pas migrée et l'application ne démarre pas. Ensuite, génération de la clé secrète si absente, puis lancement d'uvicorn (1 worker, nécessaire pour le scheduler in-process).
- Un seul volume, **`/config`** : base, paramètres, journaux, sauvegardes.
- `HEALTHCHECK` sur `/ping` (pas d'authentification, répond `{"status":"OK"}`).
- Image publiée sur **GitHub Container Registry** (`ghcr.io/gamax42/urban-project-watcher`) par GitHub Actions, après les tests et une vérification du démarrage : `X.Y.Z`, `X.Y` et `latest` pour un tag `vX.Y.Z` (`latest` désigne donc la dernière version publiée, pas `main`) ; `edge` et `sha-<commit>` à chaque push sur `main`. Architecture cible : **amd64**.

### 12.2 docker-compose.yml (principe)

```yaml
services:
  urban-project-watcher:
    image: ghcr.io/gamax42/urban-project-watcher:latest
    container_name: urban-project-watcher
    restart: unless-stopped
    environment:
      - PUID=1000
      - PGID=1000
      - UMASK=022
      - TZ=Europe/Brussels
    volumes:
      - ./config:/config
    ports:
      - "8785:8785"
```

Le port par défaut `8785` est choisi pour éviter le très courant `8080`. Il se change dans les paramètres ou via `UPW__SERVER__PORT`, en adaptant le mapping.

### 12.3 Accès direct et via un reverse proxy

- **Accès direct sur le réseau local** : `http://<ip-du-serveur>:8785`.
- **Accès HTTPS** : le reverse proxy pointe sur ce port et transmet les en-têtes `X-Forwarded-For` et `X-Forwarded-Proto`.
- **Cookies** : l'attribut `Secure` n'est posé que si la requête arrive en HTTPS, d'après le schéma direct ou `X-Forwarded-Proto` venant d'un proxy de confiance. La connexion fonctionne donc aussi en HTTP direct sur le LAN.

## 13. Points ouverts

- **URL externe** (nom de domaine) : se règle dans l'interface quand tu le souhaites. Elle ne bloque ni l'implémentation ni l'installation.
