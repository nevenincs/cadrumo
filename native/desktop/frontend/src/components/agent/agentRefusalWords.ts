import type {
  AgentServiceRefusal,
  AgentServiceStatus,
} from "../../shell/agentSession";
import type { ContextFit } from "../../errors";
import type { Translate } from "../../shell/strings";

/** Why the agent service is not serving, in words; null when it is. */
export function serviceWords(
  t: Translate,
  status: AgentServiceStatus,
): string | null {
  if (status.state === "ready") return null;
  if (status.state === "starting") return t("desktop.agent.service_starting");
  if (status.state === "stopped") return t("desktop.agent.service_stopped");
  return refusalWords(t, status.code);
}

/** Refusals whose remedy lies outside the window, such as the data folder
 * sitting inside a git project: the status line says them as they arrive,
 * since nothing the agent column offers moves them on. */
const STATUS_LINE_REFUSALS: ReadonlySet<AgentServiceRefusal> = new Set([
  "agent_hosted_root_in_git_project",
]);

/** The words the status line says for the service's newest status, or null
 * when it says nothing: only a refusal of the kind above, once as it arrives. */
export function statusLineWords(
  t: Translate,
  previous: AgentServiceStatus | null,
  status: AgentServiceStatus | null,
): string | null {
  if (status?.state !== "refused" || !STATUS_LINE_REFUSALS.has(status.code))
    return null;
  if (previous?.state === "refused" && previous.code === status.code)
    return null;
  return refusalWords(t, status.code);
}

/** A refusal code of the agent's, in words where it is one we know; a model
 * that does not fit is said with the context sizes its refusal states. */
export function refusalWords(
  t: Translate,
  code: string,
  fit: ContextFit | null = null,
): string {
  switch (code) {
    case "agent_platform_unsupported":
      return t("desktop.agent.platform_unsupported");
    case "agent_service_absent":
      return t("desktop.agent.service_absent");
    case "agent_service_incompatible":
      return t("desktop.agent.service_incompatible");
    case "agent_signed_out":
      return t("desktop.agent.service_signed_out");
    case "agent_runtime_unavailable":
      return t("desktop.agent.service_runtime_unavailable");
    case "agent_provider_credential_missing":
      return t("desktop.agent.service_credential_missing");
    case "agent_service_failed":
      return t("desktop.agent.service_failed");
    case "agent_hosted_root_in_git_project":
      return t("desktop.agent.service_hosted_root_in_git_project");
    case "agent_timeout":
      return t("desktop.agent.service_timeout");
    case "agent_service_busy":
      return t("desktop.agent.service_starting");
    case "agent_catalog_unavailable":
      return t("desktop.agent.catalog_unavailable");
    case "agent_reconnecting":
      return t("desktop.account.reconnecting");
    case "agent_reply_in_progress":
      return t("desktop.agent.reply_in_progress");
    case "agent_conversation_delete_incomplete":
      return t("desktop.agent.delete_incomplete");
    case "agent_gateway_attachment_not_found":
      return t("desktop.agent.reference_missing");
    case "agent_gateway_attachment_changed":
      return t("desktop.agent.reference_changed");
    case "agent_gateway_attachment_refused":
    case "agent_gateway_attachments_invalid":
      return t("desktop.agent.reference_refused");
    case "agent_gateway_attachments_unavailable":
      return t("desktop.agent.references_unavailable");
    case "agent_gateway_conversation_deleting":
      return t("desktop.agent.conversation_deleting");
    case "agent_gateway_conversation_id_taken":
      return t("desktop.agent.conversation_id_taken");
    case "agent_gateway_model_not_installed":
      return t("desktop.agent.model_not_installed_refused");
    case "agent_gateway_model_does_not_fit":
      return fitWords(t, fit);
    case "agent_gateway_model_not_offered":
      return t("desktop.agent.model_not_offered_refused");
    case "agent_gateway_conversation_lane_fixed":
      return t("desktop.agent.lane_fixed_refused");
    case "agent_gateway_conversation_lane_unreadable":
      return t("desktop.agent.lane_unreadable_refused");
    case "agent_gateway_selection_change_unacknowledged":
      return t("desktop.agent.selection_change_refused");
    case "agent_gateway_carry_source_not_settled":
      return t("desktop.agent.carry_source_not_settled");
    case "agent_gateway_carry_source_deleting":
    case "agent_gateway_carry_source_not_found":
    case "agent_gateway_carry_source_other_workspace":
    case "agent_gateway_carry_source_unreadable":
      return t("desktop.agent.carry_source_unavailable");
    default:
      return t("desktop.agent.request_failed");
  }
}

/** Why the model does not fit, by what its refusal counted: the context the
 * conversation needs beyond the model's window, the context it could not be
 * loaded with in the memory free, or neither where the refusal says none. */
function fitWords(t: Translate, fit: ContextFit | null): string {
  const tokens = new Intl.NumberFormat(t.locale);
  if (fit?.needed_tokens !== undefined && fit.context_tokens !== undefined)
    return t("desktop.agent.model_does_not_fit_shortfall", {
      needed: tokens.format(fit.needed_tokens),
      context: tokens.format(fit.context_tokens),
    });
  if (fit?.context_tokens !== undefined)
    return t("desktop.agent.model_does_not_fit_memory", {
      context: tokens.format(fit.context_tokens),
    });
  return t("desktop.agent.model_does_not_fit_refused");
}
