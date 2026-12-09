import { Card, tdClass, thClass } from "@/components/portal/card";
import { formatDateTime } from "@/lib/format";
import type { AdminPlatformHealth, HealthSection } from "@/lib/admin/types";

/** Word first, colour second: the label carries the meaning. Anything
 * without evidence reads as grey, never green. */
const STATUS: Record<string, { label: string; tone: string }> = {
  operational: { label: "Operational", tone: "bg-[#15803d]/12 text-[#14532d]" },
  operating_normally: { label: "Operating normally (inferred)", tone: "bg-[#15803d]/12 text-[#14532d]" },
  reported: { label: "Reported", tone: "bg-[#1d4ed8]/12 text-[#1e3a8a]" },
  delayed: { label: "Delayed", tone: "bg-[#a16207]/14 text-[#713f12]" },
  attention: { label: "Needs attention", tone: "bg-[#a16207]/14 text-[#713f12]" },
  stale: { label: "Stale", tone: "bg-[#a16207]/14 text-[#713f12]" },
  elevated_failures: { label: "Elevated provider failures (inferred)", tone: "bg-[#9f1239]/12 text-[#881337]" },
  unreachable: { label: "Unreachable", tone: "bg-[#9f1239]/12 text-[#881337]" },
  insufficient_data: { label: "Insufficient data", tone: "bg-[#475569]/12 text-[#1e293b]" },
  unknown: { label: "Unknown", tone: "bg-[#475569]/12 text-[#1e293b]" },
  not_configured: { label: "Not configured", tone: "bg-[#475569]/12 text-[#1e293b]" },
};

export function HealthStatus({ status }: { status: string }) {
  const meta = STATUS[status] ?? STATUS.unknown;
  return (
    <span className={`inline-block rounded-full px-2.5 py-1 text-xs font-semibold ${meta.tone}`}>{meta.label}</span>
  );
}

function Row({ name, section }: { name: string; section: HealthSection }) {
  return (
    <tr className="border-t border-outline-variant align-top">
      <td className={`${tdClass} font-medium text-on-surface`}>{name}</td>
      <td className={tdClass}>
        <HealthStatus status={section.status} />
      </td>
      <td className={`${tdClass} text-on-surface-variant text-xs`}>{section.evidence ?? "—"}</td>
      <td className={`${tdClass} text-on-surface-variant text-xs whitespace-nowrap`}>
        {section.checked_at ? formatDateTime(section.checked_at) : "—"}
      </td>
    </tr>
  );
}

function pct(rate: number | null): string {
  return rate === null ? "—" : `${Math.round(rate * 1000) / 10}%`;
}

export function PlatformHealthView({ health }: { health: AdminPlatformHealth }) {
  const { providers } = health;
  const breaker = providers.selcom_circuit_breaker;
  const webhookDetail =
    health.webhook_delivery.sample_size !== undefined && health.webhook_delivery.sample_size > 0
      ? ` ${health.webhook_delivery.delivered ?? 0} delivered, ${health.webhook_delivery.pending_or_retrying ?? 0} pending or retrying, ${health.webhook_delivery.failed_after_all_attempts ?? 0} failed after every attempt (n=${health.webhook_delivery.sample_size}).`
      : "";
  const reconDetail =
    health.reconciliation.unresolved_payments !== undefined
      ? ` ${health.reconciliation.unresolved_payments} unresolved. Reconciliation sweep ${health.reconciliation.reconciliation_scheduled ? "is" : "is NOT"} scheduled on this deployment.`
      : "";

  return (
    <div className="space-y-6">
      <Card padded={false}>
        <div className="p-5 pb-3">
          <h2 className="text-lg font-semibold text-on-surface">Platform</h2>
          <p className="text-xs text-on-surface-variant">
            Generated {formatDateTime(health.generated_at)}. Traffic windows cover the last {health.window_minutes} minutes.
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left">
            <thead>
              <tr className="border-t border-outline-variant text-xs font-semibold text-on-surface-variant">
                <th className={thClass}>Component</th>
                <th className={thClass}>Status</th>
                <th className={thClass}>Evidence</th>
                <th className={thClass}>Checked</th>
              </tr>
            </thead>
            <tbody className="text-sm">
              <Row name="API" section={health.api} />
              <Row
                name="Database"
                section={{
                  ...health.database,
                  evidence: `${health.database.evidence ?? ""}${health.database.latency_ms !== undefined ? ` ${health.database.latency_ms} ms.` : ""}`,
                }}
              />
              {health.workers.map((worker) => (
                <Row key={worker.name} name={`Worker: ${worker.name}`} section={worker} />
              ))}
              <Row
                name="Webhook delivery"
                section={{ ...health.webhook_delivery, evidence: `${health.webhook_delivery.evidence ?? ""}${webhookDetail}` }}
              />
              <Row
                name="Reconciliation"
                section={{ ...health.reconciliation, evidence: `${health.reconciliation.evidence ?? ""}${reconDetail}` }}
              />
            </tbody>
          </table>
        </div>
      </Card>

      <Card padded={false}>
        <div className="space-y-1 p-5 pb-3">
          <h2 className="text-lg font-semibold text-on-surface">Payment networks</h2>
          <p className="text-xs text-on-surface-variant">
            Inferred from InfinityPay&apos;s own payment outcomes, not an official provider statement.{" "}
            {providers.official_status_note} No inference is made below {providers.minimum_sample} finished payments,
            and only provider-side failure reasons count; customer reasons such as insufficient balance do not.
          </p>
          <p className="text-xs text-on-surface-variant">
            Sample: {providers.sample_size ?? 0} payments in the last {health.window_minutes} minutes.
            {providers.latest_payment_at ? ` Latest at ${formatDateTime(providers.latest_payment_at)}.` : " No recent payments."}
            {breaker
              ? ` Selcom circuit breaker: ${breaker.state} (${breaker.consecutive_failures}/${breaker.failure_threshold} consecutive failures, ${breaker.scope}).`
              : ""}
          </p>
        </div>
        {providers.operators.length === 0 ? (
          <p className="px-5 pb-5 text-sm text-on-surface-variant">
            <HealthStatus status="unknown" /> No payments in the window, so nothing can be inferred.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-left">
              <thead>
                <tr className="border-t border-outline-variant text-xs font-semibold text-on-surface-variant">
                  <th className={thClass}>Network</th>
                  <th className={thClass}>Status</th>
                  <th className={thClass}>Finished</th>
                  <th className={thClass}>Successful</th>
                  <th className={thClass}>Provider-side failures</th>
                  <th className={thClass}>Customer-side failures</th>
                  <th className={thClass}>Pending</th>
                  <th className={thClass}>Provider failure rate</th>
                </tr>
              </thead>
              <tbody className="text-sm tabular-nums">
                {providers.operators.map((op) => (
                  <tr key={op.name} className="border-t border-outline-variant">
                    <td className={`${tdClass} font-medium text-on-surface`}>{op.name}</td>
                    <td className={tdClass}>
                      <HealthStatus status={op.status} />
                    </td>
                    <td className={tdClass}>{op.finished}</td>
                    <td className={tdClass}>{op.successful}</td>
                    <td className={tdClass}>{op.failed_provider_side}</td>
                    <td className={tdClass}>{op.failed_customer_side}</td>
                    <td className={tdClass}>{op.pending}</td>
                    <td className={tdClass}>{pct(op.provider_failure_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card>
        <h2 className="text-sm font-semibold text-on-surface">Routing controls</h2>
        <p className="mt-1 text-sm text-on-surface-variant">{health.route_controls.note}</p>
      </Card>
    </div>
  );
}
