"""User interface messages in English and French (config: ui.language).

Only the interactive texts of the CLI are translated. Error details that come from
libraries, servers or the LLM stay in their original language."""

from __future__ import annotations

from typing import Any

EN: dict[str, str] = {
    "error": "Error:",
    "warning": "WARNING",
    "model_not_declared": "{model} does not declare function calling support. "
    "Results may be wrong.",
    "check_env_ok": "configuration and environment variables",
    "check_fc_ok": "{model}: function calling supported",
    "check_fc_forced": "{model}: function calling not declared",
    "servers_title": "VTOM MCP servers",
    "col_id": "id",
    "col_label": "label",
    "col_mode": "mode",
    "col_status": "status",
    "col_contract": "contract",
    "col_vtom": "VTOM",
    "col_tools": "tools",
    "col_reason": "reason",
    "col_name": "name",
    "col_tier": "harness tier",
    "col_in_contract": "contract",
    "col_description": "description",
    "yes": "yes",
    "no": "no",
    "status_online": "online",
    "status_offline": "offline",
    "status_rejected": "rejected",
    "status_connecting": "connecting",
    "server_status": "Server {label}: {status} {reason}",
    "profile": "Profile: {name}",
    "tools_title": "Tools of {label}",
    "connecting": "Connecting to VTOM MCP servers...",
    "thinking": "Thinking...",
    "no_server_available": "no VTOM server is available.",
    "no_server_selected": "no server selected. Use --server or set default_server.",
    "choose_server": "Server ({choices}): ",
    "active_server": "Active server: {server}",
    "type_help": "Type /help for commands.",
    "interrupted": "Interrupted.",
    "approval_required": "Approval required on {server}",
    "approval_tool": "  Tool: {tool}",
    "approval_arguments": "  Arguments:",
    "approval_prompt": "[y] approve once / [n] deny: ",
    "tool": "tool",
    "outcome_ok": "ok",
    "outcome_error": "error",
    "outcome_denied": "denied",
    "outcome_rejected": "rejected",
    "usage_line": "LLM usage: {values}",
    "usage_values": "{requests} request(s), {input} input tokens, {output} output tokens, {cost}",
    "cost_known": "cost ${cost:.4f}",
    "cost_partial": "cost at least ${cost:.4f} (price unknown for some requests)",
    "cost_unknown": "cost unknown",
    "context_line": "Context: about {tokens} tokens used, budget {budget} tokens",
    "cleared": "Conversation cleared.",
    "summarising": "Summarising the conversation for the new server...",
    "summary_kept": "Summary kept for the new server:",
    "summary_failed": "No summary ({error}). The conversation is cleared.",
    "use_usage": "Usage: /use <id>",
    "unknown_command": "Unknown command: {command}. Type /help.",
    "help": """\
Commands:
  /use <id>   Change the active server (keeps a summary of the conversation)
  /servers    Show servers
  /usage      Show LLM tokens, cost and context size
  /clear      Clear the conversation, its summary and the masking map
  /export [--masked] [FILE]
              Write the session report in Markdown
  /help       Show this help
  /exit       End the session
Ctrl+C stops the current answer. Ctrl+D (Ctrl+Z then Enter on Windows) ends the session.""",
    "report_title": "Harness for VTOM session report",
    "report_field": "Field",
    "report_value": "Value",
    "report_started": "Session start",
    "report_exported": "Export",
    "report_model": "Model",
    "report_servers": "Servers",
    "report_turns": "Questions",
    "report_actions": "Actions",
    "report_action_counts": "{total} ({ok} ok, {error} error, {denied} denied, "
    "{rejected} rejected, {approved} approved by the user)",
    "report_usage": "LLM usage",
    "report_version": "Harness version",
    "report_masked_note": "Sensitive values are masked (<HOST_1>, <IP_1>...).",
    "report_empty": "No question in this session.",
    "report_turn_meta": "{start} - {end} · server {server} ({mode})",
    "report_question": "Question",
    "report_answer": "Answer",
    "report_notice": "Notice:",
    "report_no_answer": "No answer.",
    "report_time": "time",
    "report_decision": "approval",
    "report_outcome": "outcome",
    "report_duration": "duration",
    "report_approved": "approved",
    "report_action": "Action {number}: {tool}",
    "report_arguments": "Arguments",
    "report_invalid_arguments": "Invalid arguments (not a JSON object).",
    "report_result": "Result",
    "report_cut": "[report: {count} characters omitted]",
    "report_written": "Report written: {path}",
    "export_usage": "Usage: /export [--masked] [FILE]",
    "web_export": "Export",
    "dash_title": "Dashboard",
    "dash_refresh": "Refresh",
    "dash_updated": "Updated at {time}, every {seconds} s",
    "dash_loading": "Refreshing...",
    "dash_empty": "No widget for this server. Add a dashboard section to the server "
    "in the configuration file (see docs/DASHBOARD.md).",
    "dash_no_server": "Choose a server to see its dashboard.",
    "dash_health": "Servers",
    "dash_rows": "{shown} of {total} rows",
    "dash_ask_hint": "Click a row to ask the assistant about it.",
    "dash_chat": "Assistant",
    "web_title": "Harness for VTOM",
    "web_placeholder": "Ask a question about VTOM (Shift+Enter: new line)",
    "web_send": "Send",
    "web_stop": "Stop",
    "web_clear": "New conversation",
    "web_server": "Server",
    "web_approve": "Approve once",
    "web_deny": "Deny",
    "web_approved": "Approved",
    "web_denied": "Denied",
    "web_disconnected": "Disconnected. Is hfv web still running?",
    "web_busy": "an answer is already in progress.",
    "web_no_server": "no active server. Choose a server.",
    "web_started": "Web interface: {url}",
    "web_stop_hint": "Press Ctrl+C to stop the web interface.",
}

FR: dict[str, str] = {
    "error": "Erreur :",
    "warning": "ATTENTION",
    "model_not_declared": "{model} ne déclare pas l'appel d'outils. "
    "Les résultats peuvent être faux.",
    "check_env_ok": "configuration et variables d'environnement",
    "check_fc_ok": "{model} : appel d'outils pris en charge",
    "check_fc_forced": "{model} : appel d'outils non déclaré",
    "servers_title": "Serveurs MCP VTOM",
    "col_id": "id",
    "col_label": "libellé",
    "col_mode": "mode",
    "col_status": "état",
    "col_contract": "contrat",
    "col_vtom": "VTOM",
    "col_tools": "outils",
    "col_reason": "raison",
    "col_name": "nom",
    "col_tier": "niveau",
    "col_in_contract": "contrat",
    "col_description": "description",
    "yes": "oui",
    "no": "non",
    "status_online": "en ligne",
    "status_offline": "hors ligne",
    "status_rejected": "rejeté",
    "status_connecting": "connexion",
    "server_status": "Serveur {label} : {status} {reason}",
    "profile": "Profil : {name}",
    "tools_title": "Outils de {label}",
    "connecting": "Connexion aux serveurs MCP VTOM...",
    "thinking": "Réflexion...",
    "no_server_available": "aucun serveur VTOM n'est disponible.",
    "no_server_selected": "aucun serveur choisi. Utilisez --server ou définissez default_server.",
    "choose_server": "Serveur ({choices}) : ",
    "active_server": "Serveur actif : {server}",
    "type_help": "Tapez /help pour la liste des commandes.",
    "interrupted": "Interrompu.",
    "approval_required": "Validation requise sur {server}",
    "approval_tool": "  Outil : {tool}",
    "approval_arguments": "  Arguments :",
    "approval_prompt": "[o] valider une fois / [n] refuser : ",
    "tool": "outil",
    "outcome_ok": "ok",
    "outcome_error": "erreur",
    "outcome_denied": "interdit",
    "outcome_rejected": "refusé",
    "usage_line": "Usage LLM : {values}",
    "usage_values": "{requests} requête(s), {input} tokens en entrée, "
    "{output} tokens en sortie, {cost}",
    "cost_known": "coût {cost:.4f} $",
    "cost_partial": "coût d'au moins {cost:.4f} $ (prix inconnu pour certaines requêtes)",
    "cost_unknown": "coût inconnu",
    "context_line": "Contexte : environ {tokens} tokens utilisés, budget {budget} tokens",
    "cleared": "Conversation effacée.",
    "summarising": "Résumé de la conversation pour le nouveau serveur...",
    "summary_kept": "Résumé conservé pour le nouveau serveur :",
    "summary_failed": "Pas de résumé ({error}). La conversation est effacée.",
    "use_usage": "Utilisation : /use <id>",
    "unknown_command": "Commande inconnue : {command}. Tapez /help.",
    "help": """\
Commandes :
  /use <id>   Change le serveur actif (garde un résumé de la conversation)
  /servers    Affiche les serveurs
  /usage      Affiche les tokens, le coût et la taille du contexte
  /clear      Efface la conversation, son résumé et la table de masquage
  /export [--masked] [FICHIER]
              Écrit le compte rendu de la session en Markdown
  /help       Affiche cette aide
  /exit       Termine la session
Ctrl+C arrête la réponse en cours. Ctrl+D (Ctrl+Z puis Entrée sous Windows) termine la session.""",
    "report_title": "Compte rendu de session du harnais VTOM",
    "report_field": "Champ",
    "report_value": "Valeur",
    "report_started": "Début de session",
    "report_exported": "Export",
    "report_model": "Modèle",
    "report_servers": "Serveurs",
    "report_turns": "Questions",
    "report_actions": "Actions",
    "report_action_counts": "{total} ({ok} ok, {error} en erreur, {denied} interdite(s), "
    "{rejected} refusée(s), {approved} validée(s) par l'utilisateur)",
    "report_usage": "Usage LLM",
    "report_version": "Version du harnais",
    "report_masked_note": "Les valeurs sensibles sont masquées (<HOST_1>, <IP_1>...).",
    "report_empty": "Aucune question dans cette session.",
    "report_turn_meta": "{start} - {end} · serveur {server} ({mode})",
    "report_question": "Question",
    "report_answer": "Réponse",
    "report_notice": "Avis :",
    "report_no_answer": "Pas de réponse.",
    "report_time": "heure",
    "report_decision": "validation",
    "report_outcome": "résultat",
    "report_duration": "durée",
    "report_approved": "validée",
    "report_action": "Action {number} : {tool}",
    "report_arguments": "Arguments",
    "report_invalid_arguments": "Arguments invalides (pas un objet JSON).",
    "report_result": "Résultat",
    "report_cut": "[compte rendu : {count} caractères omis]",
    "report_written": "Compte rendu écrit : {path}",
    "export_usage": "Utilisation : /export [--masked] [FICHIER]",
    "web_export": "Exporter",
    "dash_title": "Tableau de bord",
    "dash_refresh": "Rafraîchir",
    "dash_updated": "Mis à jour à {time}, toutes les {seconds} s",
    "dash_loading": "Rafraîchissement...",
    "dash_empty": "Aucun widget pour ce serveur. Ajoutez une section dashboard au serveur "
    "dans le fichier de configuration (voir docs/DASHBOARD.md).",
    "dash_no_server": "Choisissez un serveur pour voir son tableau de bord.",
    "dash_health": "Serveurs",
    "dash_rows": "{shown} lignes sur {total}",
    "dash_ask_hint": "Cliquez sur une ligne pour interroger l'assistant.",
    "dash_chat": "Assistant",
    "web_title": "Harnais VTOM",
    "web_placeholder": "Question sur VTOM (Maj+Entrée : nouvelle ligne)",
    "web_send": "Envoyer",
    "web_stop": "Arrêter",
    "web_clear": "Nouvelle conversation",
    "web_server": "Serveur",
    "web_approve": "Valider une fois",
    "web_deny": "Refuser",
    "web_approved": "Validé",
    "web_denied": "Refusé",
    "web_disconnected": "Déconnecté. hfv web est-il toujours lancé ?",
    "web_busy": "une réponse est déjà en cours.",
    "web_no_server": "aucun serveur actif. Choisissez un serveur.",
    "web_started": "Interface web : {url}",
    "web_stop_hint": "Appuyez sur Ctrl+C pour arrêter l'interface web.",
}

CATALOGS: dict[str, dict[str, str]] = {"en": EN, "fr": FR}


class Messages:
    """Return the message for a key in the configured language."""

    def __init__(self, language: str = "en") -> None:
        self.language = language.lower().split("-")[0].split("_")[0]
        self._catalog = CATALOGS.get(self.language, EN)
        if self.language not in CATALOGS:
            self.language = "en"

    def __call__(self, key: str, **values: Any) -> str:
        template = self._catalog.get(key) or EN[key]
        return template.format(**values) if values else template
