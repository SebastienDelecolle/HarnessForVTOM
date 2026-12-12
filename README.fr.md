# Harness for VTOM

> **Projet indépendant.** Harness for VTOM n'est **ni affilié, ni approuvé, ni supporté par Absyss**. « Visual TOM » et « VTOM » sont des marques d'Absyss.

Agent IA en ligne de commande pour les exploitants VTOM. Compatible avec tout LLM.

- Se connecte à **un ou plusieurs serveurs MCP VTOM externes**. Ce projet ne contient pas de serveur MCP.
- Fonctionne avec **tout LLM supporté par LiteLLM** qui gère l'appel d'outils (cloud ou local).
- Applique la sécurité **dans le code** : modes lecture seule, supervisé (validation humaine) et autonome, par serveur.
- Masque les données sensibles (IP, noms d'hôtes, e-mails, motifs personnalisés) avant envoi au LLM.
- Écrit un journal d'audit local au format JSONL.

**État :** pré-alpha. Voir la spécification [docs/SPEC.md](docs/SPEC.md) (en anglais).

## Installation

```bash
uv tool install harness-for-vtom
```

## Configuration

1. Copie `config.example.yaml` vers `hfv.yaml`.
2. Définis le modèle LLM et les serveurs MCP.
3. Exporte les secrets en variables d'environnement. Le fichier contient seulement leurs **noms**.
4. Exécute `hfv check`.

## Utilisation

```bash
hfv chat --server vtom_test
hfv ask "Pourquoi le job BACKUP_DB est-il en erreur ?" --server vtom_prod
```

## Sécurité

- Configure les serveurs de production en `mode: read_only`.
- Utilise un compte de service VTOM dédié, avec les droits minimaux.
- Le masquage réduit l'exposition des données. Il ne garantit pas une protection totale.

## Licence

Apache 2.0.
