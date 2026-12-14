# Harness for VTOM

> **Projet indépendant.** Harness for VTOM n'est **ni affilié, ni approuvé, ni supporté par Absyss**. « Visual TOM » et « VTOM » sont des marques d'Absyss.

Agent IA en ligne de commande pour les exploitants VTOM. Compatible avec tout LLM.

- Se connecte à **un ou plusieurs serveurs MCP VTOM externes**. Ce projet ne contient pas de serveur MCP.
- Fonctionne avec **tout LLM supporté par LiteLLM** qui gère l'appel d'outils (cloud ou local).
- Applique la sécurité **dans le code** : modes lecture seule, supervisé (validation humaine) et autonome, par serveur.
- Masque les données sensibles (IP, noms d'hôtes, e-mails, motifs personnalisés) avant envoi au LLM.
- Écrit un journal d'audit local au format JSONL.

**État :** alpha. Voir la spécification [docs/SPEC.md](docs/SPEC.md) (en anglais).

## Installation

Le paquet n'est pas publié sur PyPI. Installe-le depuis GitHub. Git n'est pas nécessaire : remplace l'URL `git+https` par `https://github.com/SebastienDelecolle/HarnessForVTOM/archive/refs/heads/main.zip`.

Python n'est pas nécessaire sur le poste : [uv](https://docs.astral.sh/uv/) télécharge son propre Python géré.

### Linux et macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv tool install --python 3.12 git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
hfv --help
```

### Windows (PowerShell)

Aucun droit administrateur n'est nécessaire.

1. Installe uv :
   ```powershell
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   ```
2. Ferme PowerShell, puis ouvre une nouvelle fenêtre.
3. Installe le harnais :
   ```powershell
   uv tool install --python 3.12 git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
   ```
4. Si `hfv` est introuvable, exécute `uv tool update-shell`, puis ouvre une nouvelle fenêtre.
5. Vérifie l'installation : `hfv --help`.

Derrière un proxy d'entreprise, définis `HTTPS_PROXY` avant l'étape 3. Si le proxy remplace les certificats TLS, ajoute `--native-tls` à la commande.

### Mise à jour et désinstallation

```bash
uv tool install --python 3.12 --reinstall --refresh git+https://github.com/SebastienDelecolle/HarnessForVTOM@main
uv tool uninstall harness-for-vtom
```

### Version figée

La branche `main` reçoit chaque changement. Pour installer une version étiquetée, par exemple `v0.2.0` :

```bash
uv tool install --python 3.12 --reinstall git+https://github.com/SebastienDelecolle/HarnessForVTOM@v0.2.0
```

Notes de version : [CHANGELOG.md](CHANGELOG.md) (en anglais).

## Configuration

1. Copie `config.example.yaml` vers `hfv.yaml` (dossier courant), ou vers `%APPDATA%\harness-for-vtom\config.yaml` sous Windows, ou vers `~/.config/harness-for-vtom/config.yaml` sous Linux et macOS.
2. Définis le modèle LLM et les serveurs MCP.
3. Exporte les secrets en variables d'environnement. Le fichier contient seulement leurs **noms**.
4. Exécute `hfv check`.

Sous Windows (PowerShell) :

```powershell
$env:HFV_LLM_API_KEY = "..."
$env:HFV_VTOM_TEST_AUTH = "Bearer ..."
hfv check
```

Pour garder une variable entre les sessions, utilise `setx NOM "valeur"`, puis ouvre une nouvelle fenêtre.

## Utilisation

```bash
hfv chat --server vtom_test
hfv ask "Pourquoi le job BACKUP_DB est-il en erreur ?" --server vtom_prod
hfv web            # interface web locale dans le navigateur
```

`hfv web` ouvre une page sur `http://127.0.0.1:8765` : un tableau de bord VTOM (moteurs, agents, jobs par statut, jobs en erreur...) à côté du chat. Les widgets sont des requêtes du fichier de configuration ; voir [docs/DASHBOARD.md](docs/DASHBOARD.md) (en anglais). `hfv dashboard` les teste dans le terminal. La page écoute seulement sur ce PC et exige le jeton aléatoire de l'URL de démarrage. Options : `--port`, `--server`, `--no-browser`. Ctrl+C dans le terminal l'arrête.

Le bouton **Paramètres** modifie toute la configuration : modèle de langage, serveurs VTOM et leurs en-têtes, widgets, sécurité, interface, YAML brut. Les boutons **Tester** vérifient le modèle et chaque serveur avant l'enregistrement. Les valeurs secrètes vont dans le coffre du système (Gestionnaire d'identification Windows), jamais dans le fichier. `hfv web` démarre aussi sans fichier de configuration : créez-le depuis la page. Le bouton de thème bascule entre mode clair et mode sombre.

**Environnements**, en haut du tableau de bord, choisit les environnements surveillés ; le choix est enregistré dans la configuration. **Paramètres > Tableau de bord > Ajouter les widgets recommandés** crée les widgets moteurs, agents et jobs en erreur : l'assistant lit l'API VTOM, écrit chaque requête et la teste (serveurs en Code Mode). Un clic sur les moteurs, les agents ou un statut de jobs affiche la liste des objets. La cloche signale les nouveaux jobs en erreur et les moteurs ou agents arrêtés, avec notifications du bureau en option. **Analyser** sur un job en erreur donne la cause probable et l'action proposée (aussi `hfv diagnose JOB --env ENV --app APP`). Chaque widget affiche une courbe des 24 dernières heures. **Chercher un job** trouve un job par son nom et affiche ses dernières exécutions et le log de la dernière. **Bilan de poste** rédige la note de fin de poste (aussi `hfv handover`).

En session `chat` : `/use <id>`, `/servers`, `/usage`, `/export`, `/clear`, `/help`, `/exit`. Ctrl+C arrête la réponse en cours.

`/use <id>` (ou la liste des serveurs de `hfv web`) garde un court résumé de la conversation pour le nouveau serveur. Le LLM l'écrit à partir de la conversation masquée. Mettez `agent.on_server_switch: clear` pour repartir d'une conversation vide.

Une longue session reste dans la fenêtre de contexte du modèle : les échanges les plus anciens sont retirés en premier, avec un message. `/usage` affiche les tokens, le coût et la taille du contexte.

`/export [--masked] [FICHIER]` écrit un compte rendu Markdown de la session : questions, actions avec arguments et résultats, validations, réponses. Utilisez-le pour un compte rendu d'incident. Le compte rendu contient les valeurs réelles ; `--masked` remplace les noms d'hôtes, adresses IP et e-mails par des marqueurs. Aussi : `hfv ask ... --report FICHIER` et le bouton **Exporter** de `hfv web`.

Sur un serveur `supervised`, chaque outil d'action (par exemple `hold_job`) demande une validation : `[y] approve once / [n] deny`.

`hfv ask` peut servir dans un script. Sans terminal interactif, chaque action à valider est refusée. Codes de sortie : `0` succès, `1` erreur inattendue, `2` erreur de configuration ou aucun serveur choisi, `3` LLM incompatible, `4` aucun serveur VTOM disponible, `5` évaluation en échec.

Définis `ui.language: fr` dans la configuration pour afficher les messages du harnais en français. Le LLM répond dans la langue de la question.

Options : `--config CHEMIN`, `--server ID`, `--force` (accepte un modèle qui ne déclare pas l'appel d'outils), `--no-color`, `--verbose`.

### Lancer comme service (Linux)

Pour démarrer l'interface web au démarrage d'un serveur partagé (systemd), depuis un clone du dépôt :

```bash
sudo ./deploy/install-service.sh --allowed-host 192.168.1.10 --allowed-host vtom-ia
```

Le script affiche l'URL de la page avec son jeton fixe. Configuration et secrets (clés API) : la page **Paramètres**, enregistrés dans `/var/lib/harness-for-vtom/config.yaml` et `secrets.env`. Réglages réseau et jeton d'accès : `/etc/harness-for-vtom/hfv.env` ; `HFV_WEB_NO_TOKEN=1` y ouvre la page sans jeton (réseau de confiance seulement). `systemctl restart harness-for-vtom` applique un changement ; `journalctl -u harness-for-vtom` affiche les journaux. Relancez le script pour mettre à jour. La page est en HTTP simple : gardez-la sur un réseau de confiance ou derrière un proxy inverse TLS. Détails : [SPEC §10.13](docs/SPEC.md) (en anglais).

## Serveurs MCP VTOM acceptés

- Serveurs qui respectent le **contrat VTOM MCP** : voir [docs/SPEC.md §5.3](docs/SPEC.md#53-vtom-mcp-contract).
- Serveurs en **Code Mode** (outils `vtom_search`, `vtom_schema`, `vtom_execute`) : voir [docs/SPEC.md §5.4](docs/SPEC.md#54-code-mode-profile). Avec `mode: autonomous`, seuls les droits du token VTOM limitent l'agent.

`hfv tools <id>` affiche tous les outils d'un serveur, même rejeté.

## Sécurité

- Configure les serveurs de production en `mode: read_only`.
- Utilise un compte de service VTOM dédié, avec les droits minimaux.
- Le masquage réduit l'exposition des données. Il ne garantit pas une protection totale.

## Évaluer un modèle

`hfv eval` rejoue des incidents VTOM anonymisés avec votre LLM et un serveur VTOM simulé, puis vérifie les appels d'outils et les réponses. Utilisez-le pour comparer des modèles : `hfv eval --model fournisseur/modèle --repeat 3 --report eval.md`. Chaque exécution consomme des tokens. Guide et format des scénarios : [docs/EVALUATION.md](docs/EVALUATION.md) (en anglais).

## Licence

Apache 2.0.
