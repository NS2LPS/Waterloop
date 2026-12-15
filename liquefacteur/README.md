# Supervision du liquéfacteur

L’application fonctionne indépendamment du suivi de l’eau et de l’oxygène. Le PC où tourne PcVue 9 lit les mesures configurées par OPC DA et les envoie directement au serveur Linux. Le serveur stocke les valeurs dans la base MySQL principale et fournit les courbes et le journal en français. Aucune modification de `sensor_poll.py`, des autres services ou de l’automate n’est nécessaire.

## Mise en route sur Linux

1. Placer ce dossier dans `waterloop/liquefacteur`, à côté de `waterloop_app.py` et de `o2_level_app.py`. Utiliser Python 3.10 ou supérieur avec les dépendances de Waterloop.
2. Depuis le dossier `liquefacteur`, vérifier la configuration et lancer un seul processus. Ces commandes supposent que le projet parent utilise le dossier `.venv`.

```bash
test -f liquefacteur.env || cp liquefacteur.env.example liquefacteur.env
../.venv/bin/python3 liquefacteur_app.py
```

Si l’environnement est neuf, installer les dépendances de `requirements.txt` dans cet environnement. Pour éviter de changer les dépendances du projet parent, il est aussi possible de créer un environnement Python propre au liquéfacteur.

3. Ouvrir `http://nom-du-serveur:8082/` depuis le réseau local. Le port est configurable. Le modèle `liquefacteur.service` reprend le chemin Linux du service oxygène. Vérifier le compte et les chemins avant de l’utiliser. Les notifications et l’archivage continuent quand les navigateurs sont fermés.
4. Le serveur accepte les mesures sans authentification. Réserver l’accès au réseau prévu et limiter les POST au PC émetteur dans l’infrastructure réseau. Le serveur ne commande aucun équipement.

## Deux listes de mesures indépendantes

Les deux listes se rejoignent sur le nom court PcVue, par exemple `PT612`. L’émetteur lit sa liste localement, y compris lorsque le serveur est indisponible. Le serveur ne reçoit ni les adresses OPC ni les réglages de Windows.

| Fichier | Où le modifier | Effet |
|---|---|---|
| `windows/emetteur.ini` | PC Windows | Mesures à lire et à envoyer, adresses OPC et unités du CSV local |
| `parametres.json` | Serveur Linux | Mesures acceptées en base, descriptions, unités, alarmes, courbes et publication Cloudflare |
| `windows/destination.txt` | PC Windows | URL de réception des POST |
| `liquefacteur.env` | Serveur Linux | Connexion MySQL, port, délais, mode de démonstration et notifications |

### Sur Windows

Chaque ligne de `emetteur.ini` associe un nom court à une adresse OPC complète et à une unité. Conserver l’encodage UTF-8. Les lignes commençant par # sont des commentaires.

```ini
PT612 = MACHINE1.PT612.PV ; bar
LT607 = MACHINE1.LT607.PV ; %
PT120 = MACHINE1.PT120.PV ; bar
```

Relancer l’émetteur après modification de la liste. Une recompilation n’est nécessaire que si le code de l’émetteur change. Le fichier ne contient aucun seuil.

### Sur Linux

Dans `parametres.json`, chaque clé identifie un paramètre à enregistrer, dans l’ordre d’affichage souhaité. Cet exemple illustre une alarme basse seule et une mesure sans alarme ni courbe sur l’accueil. Les valeurs sont fictives.

```json
{
  "PT612": {
    "unite": "bar",
    "description": "Pression du réservoir d’hélium liquide",
    "alarme": true,
    "seuil_bas": 1.2,
    "tracer": true,
    "cloudflare": true,
    "decimales": 3
  },
  "PT120": {
    "unite": "bar",
    "description": "Pression mesurée par le transmetteur PT120",
    "alarme": false,
    "tracer": false,
    "cloudflare": false
  }
}
```

- Renseigner `unite`, `description`, `alarme` et `tracer` pour chaque repère. Utiliser des noms courts de 1 à 20 caractères, en lettres latines non accentuées, chiffres, tirets ou tirets bas. Le tiret initial et le nom GLOBAL sont réservés. La casse est ignorée.
- Si `alarme` vaut `true`, indiquer au moins une borne numérique. Omettre la clé `seuil_bas` ou `seuil_haut` non utilisée ou lui donner la valeur `null`. Utiliser le point décimal en JSON. Si `alarme` vaut `false`, les seuils restent inactifs et le capteur ne participe pas au retour commun.
- Si `tracer` vaut `false`, la valeur courante reste affichée sur l’accueil. L’enregistrement, les alarmes éventuelles et la consultation dans les archives restent disponibles. La courbe des 24 heures est masquée.
- `cloudflare` est facultatif. Seule la valeur booléenne `true` autorise la publication publique. Avec `false` ou un champ absent, les nouvelles mesures restent locales. Les courbes, les alarmes et l’archivage locaux restent inchangés. Redémarrer le service Linux après modification.
- `decimales` est facultatif et vaut 2 par défaut. Il règle l’affichage de 0 à 9 décimales. La valeur stockée conserve sa précision.

Pour ajouter une mesure, compléter d’abord le JSON sur Linux, valider le fichier et redémarrer l’application. Ajouter ensuite la ligne correspondante sur Windows et relancer l’émetteur. Pour modifier uniquement un seuil ou une courbe, seule l’application Linux doit être redémarrée. Aligner les unités des deux fichiers sur celles fournies par PcVue. Aucune conversion automatique n’est réalisée.

Pour contrôler la configuration sans ouvrir de connexion à la base, lancer depuis le dossier du serveur la commande suivante.

```bash
../.venv/bin/python3 -c 'from configuration import load_settings; print(*load_settings().sensors)'
```

Un nom envoyé par Windows mais absent du JSON est refusé avec HTTP 400. Un nom prévu sur Linux mais jamais reçu apparaît sans mesure. Retirer un nom du JSON conserve ses mesures en base, mais le retire du sélecteur d’archives. Le rétablir permet de retrouver son historique.

**Mise à jour de la première version.** Sauvegarder les réglages de connexion existants et conserver les fichiers locaux `liquefacteur.env` et `destination.txt`. Transférer les seuils personnalisés dans le JSON et retirer les anciennes clés de seuils `LIQUEFACTEUR_<repère>_MIN` et `_MAX` de la configuration générale et de l’environnement. Remplacer le code Windows une fois et exécuter `Lancer.cmd` pour compiler la version qui lit `emetteur.ini`. Les tables existantes restent utilisables.

## Configuration générale et stockage

Les paramètres `LIQUEFACTEUR_*` de l’environnement ont priorité sur `liquefacteur.env`. Le serveur reprend uniquement les paramètres de connexion MySQL `WATERLOOP_DB_HOST`, `PORT`, `USER`, `PASSWORD` et `NAME` du projet parent si les réglages équivalents du liquéfacteur ne sont pas définis. Le fichier `liquefacteur.env` est privé et ignoré par Git. Redémarrer le service après modification.

La base doit exister. Au premier lancement, l’application crée quatre tables InnoDB dédiées. Le compte MySQL doit pouvoir les créer, les lire et y insérer, modifier et supprimer des lignes.

| Table | Rôle |
|---|---|
| `liquefacteur_mesures` | Mesures récentes, heure de réception du serveur, qualité, heures Windows et OPC |
| `liquefacteur_mesures_archive` | Points anciens conservés à leur précision d’origine |
| `liquefacteur_etats` | Dernier état de chaque capteur et suivi du retour commun au vert |
| `liquefacteur_alarmes` | Dépassements confirmés, retours globaux et état des notifications |

Les mesures de plus de quatre jours passent en archive par lots de 2 000, au démarrage puis toutes les six heures. La copie et la suppression du lot sont transactionnelles. L’archivage réduit la taille de la table courante. Il ne supprime pas l’historique de la base. Les tables des autres applications restent intactes.

## Émission depuis le PC Windows 7

### Exécutable et service Windows

Avec le paquet précompilé, conserver ensemble `Envoi.exe`, `Envoi.exe.config`, `emetteur.ini` et `destination.txt`. Vérifier les fichiers avec `Envoi.exe --check`, puis lancer `Envoi.exe 1` pour une lecture locale. Le service natif `PcVueLiquefacteur` lance le binaire sans argument. Pour un gestionnaire tiers qui lance un programme console, utiliser uniquement le mode `Envoi.exe 3`. Voir [le guide du service](windows/Service-Windows.txt) pour les commandes, les droits et la validation de la collecte. Le démarrage du service lance les envois réels.

### Compilation depuis les sources et menu de test

1. Copier le dossier `windows` sur le PC dans un emplacement où le compte courant peut écrire. Laisser PcVue ouvert.
2. Vérifier `emetteur.ini`. Si `destination.txt` est absent, copier `destination.exemple.txt` sous ce nom. Y écrire l’URL complète du serveur Linux, par exemple `http://mon-serveur:8082/api/data`. Le nom générique `serveur` est refusé pour éviter un envoi involontaire. Ne pas utiliser localhost sur ce PC.
3. Double-cliquer sur `Lancer.cmd`. Le lanceur compile `Envoi.cs` en 32 bits avec le compilateur .NET Framework 4.x ou 2.0 déjà présent. Le mode 1 fait une lecture locale. Le mode 2 effectue un envoi ponctuel. Vérifier le résultat sur la page Supervision. Le mode 3 répète le cycle toutes les 60 secondes. Ctrl+C l’arrête. Pour un lancement ultérieur, utiliser `Envoi.exe 3` depuis ce dossier après démarrage de PcVue.
4. Les mesures et codes de réponse sont enregistrés dans `journal/mesures-AAAAMMJJ.csv`. Les valeurs invalides ne sont pas envoyées. En cas de panne HTTP, l’émetteur reprend au prochain cycle sans réinjecter les anciennes valeurs comme des mesures actuelles. Les CSV restent disponibles pour un rattrapage séparé. Aucune installation de service ni tâche de démarrage n’est créée.

## API et dates

Le PC envoie un POST JSON par capteur vers `/api/data`. L’API accepte les repères de `parametres.json` (initialement PT612, LT607 et PT120), sans distinction de casse, avec le préfixe facultatif `pcvue_`. La valeur est un nombre ou une chaîne numérique à point décimal. Les métadonnées OPC sont facultatives. Si la qualité est fournie, elle doit être bonne.

```json
{
  "sensor": "PT120",
  "value": "86.1417846679688",
  "qualite_opc": 192,
  "lecture_utc": "2026-12-14T16:27:42.2919726Z",
  "horodatage_opc_utc": "2026-12-14T16:27:02.7680000Z"
}
```

La réponse HTTP 200 confirme l’insertion. Le code 400 indique un capteur inconnu, 422 une mesure invalide et 503 une indisponibilité de la base. Le serveur utilise l’heure de réception pour les courbes et la fraîcheur. Une valeur OPC inchangée peut conserver une date plus ancienne. Les horodatages d’origine restent accessibles dans la base et dans l’infobulle de la ligne de réception. L’affichage suit l’heure de Paris.

## Publication sur Cloudflare

Le serveur Linux peut transmettre les nouvelles mesures au [tableau de bord public du liquéfacteur](https://remote-dashboard.waterloop-liquefier.workers.dev/liquefier). Le PC Windows conserve son adresse locale et sa configuration. Les mesures et leurs heures de réception publiées sont accessibles sans authentification.

1. Déployer ensemble `liquefacteur_app.py`, `publication.py`, `configuration.py`, `parametres.py` et `requirements.txt`. Dans le fichier `parametres.json` du serveur, ajouter `"cloudflare": true` aux repères à publier en conservant les seuils locaux. Dans le dossier `liquefacteur`, exécuter `../.venv/bin/python3 -m pip install -r requirements.txt` pour installer notamment `httpx`.
2. Définir `PUBLISH_TOKEN` dans l’environnement du service Linux ou dans son fichier privé `liquefacteur.env`. Le service donne priorité à l’environnement. Garder ce jeton hors du dépôt, du navigateur et du PC Windows. Sans jeton, le serveur journalise un avertissement et poursuit la collecte locale.
3. Régler si besoin `LIQUEFACTEUR_PUBLISH_SECONDS` dans `liquefacteur.env` entre 1 et 120 secondes. La valeur par défaut est 30. Redémarrer le service Linux et conserver un seul processus.
4. Après le premier envoi réussi de chaque repère, le serveur relit [les mesures publiques](https://remote-dashboard.waterloop-liquefier.workers.dev/api/liquefier/data) sans jeton. Chercher « Publication Cloudflare vérifiée » dans le journal du service. Le contrôle porte sur les valeurs, la présence de `received_at` et l’état de PT612. Un échec de lecture ne provoque aucune réémission du lot accepté.

La configuration fournie active PT612 (bar), LT607 (%) et PT120 (bar). Le serveur vérifie les unités de ces trois repères. Avant d’activer un nouveau repère, vérifier que le Worker accepte son nom et son unité pour éviter le rejet du lot. Chaque clé courte contient `value` et, si la surveillance est activée, `alarm`. Le booléen correspond au voyant rouge dès le dépassement d’un seuil dans `parametres.json`, même avant confirmation pour ntfy. **Les seuils livrés sont des exemples et s’appliquent aussi à la publication en mode démonstration.** En l’absence de règle active, PT612 est omis et les autres capteurs concernés sont envoyés comme nombres seuls.

Si le Worker refuse le lot avec HTTP 400 ou 422, un seul nouvel essai conserve l’alarme PT612 et envoie les autres mesures comme nombres. En cas de succès, ce mode reste actif jusqu’au redémarrage du service et un avertissement indique quelles alarmes sont omises. Pour retenter les trois alarmes après mise à jour du Worker, redémarrer le service.

La publication fonctionne sans navigateur après validation et écriture MySQL. Un seul envoi a lieu à la fois, avec un délai maximal de 10 secondes par requête. Chaque période regroupe les dernières lectures reçues, même si leur valeur est inchangée. À la cadence actuelle du PC, un nouveau jeu de mesures arrive chaque minute. Aucun envoi à vide ni relecture de l’historique. En cas de panne, les essais sont espacés en tenant compte de `Retry-After`. Une nouvelle lecture remplace celle en attente pour le même repère. Les mesures non transmises sont conservées en mémoire au plus trois minutes, ou moins si `LIQUEFACTEUR_STALE_SECONDS` est inférieur.

## Pages

- **Supervision** sur `/` présente les dernières valeurs et les courbes des 24 dernières heures. Actualisation toutes les 30 secondes. Chaque série possède sa propre échelle. Les intervalles vides interrompent la courbe.
- **Alarmes** sur `/alarmes` affiche les dernières alarmes en rouge et les retours communs en vert. La période initiale couvre 24 heures. Le sélecteur propose aussi 7, 30 ou 365 jours et toutes les dates. Le serveur applique le filtre de période et de capteur ou de type avant de renvoyer les 500 derniers événements correspondants, par pages de 25. Cliquer sur un en-tête pour trier les lignes. Le bouton Actualiser rétablit les événements les plus récents en premier. La page se met à jour toutes les 15 secondes.
- **Archives** sur `/archive` interroge les mesures courantes et archivées avec une plage de dates et un filtre par capteur. Les courbes montrent des moyennes calculées en base, avec au plus 2 000 points par capteur. Un seuil franchi brièvement peut être masqué par une moyenne. Consulter le journal pour les événements confirmés.

## Alarmes et notifications

**Les seuils livrés sont fictifs.** Ils permettent de vérifier l’affichage et ne constituent pas des limites d’exploitation.

| Repère | Unité | Minimum de démonstration | Maximum de démonstration |
|---|---|---:|---:|
| PT612 | bar | 1,20 | 1,60 |
| LT607 | % | 20 | 80 |
| PT120 | bar | 60 | 110 |

Les bornes sont inclusives. Une valeur égale à la borne reste dans la plage normale. Le voyant est rouge dès le dépassement et vert dans la plage. Une donnée absente ou vieille de plus de cinq minutes ne vaut jamais confirmation du retour au vert.

Deux mesures successives hors plage du même côté déclenchent une alarme. Une alarme persistante ne produit pas une notification chaque minute. Après une ou plusieurs alarmes confirmées, un seul **Retour à la normale** est créé quand tous les capteurs surveillés ont de nouveau une mesure récente dans leur plage. Le délai de stabilité `LIQUEFACTEUR_RECOVERY_MINUTES` vaut zéro par défaut. Pour attendre dix minutes comme dans Waterloop, mettre 10. Un dépassement ou un trou de mesure réinitialise ce délai.

Pour activer les notifications, remplacer les limites de démonstration par des seuils validés, mettre `LIQUEFACTEUR_DEMO=false` puis renseigner `LIQUEFACTEUR_NTFY_SERVER` avec la racine du serveur ntfy et `LIQUEFACTEUR_NTFY_TOPIC` avec le canal choisi. Redémarrer. Aucun canal du projet parent n’est utilisé automatiquement. Le message global nécessite au moins une alerte transmise avec succès. Les messages en échec sont réessayés jusqu’à cinq tentatives. L’état d’envoi figure dans le journal.

## Tests

Dans un environnement avec les dépendances, lancer `python -m unittest discover -s tests -v`. Les tests isolent les données dans SQLite en mémoire, adaptent le dialecte SQL et simulent ntfy et le Worker Cloudflare. Ils ne contactent pas les installations réelles.

La commande `node tests/test_dashboard.cjs` vérifie séparément le tri, la pagination, les filtres et les courbes avec une interface simulée. Elle nécessite Node.js 18 ou ultérieur uniquement pour ce test.
