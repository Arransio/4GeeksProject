/**
 * HealthCore backoffice telemetry client contract.
 *
 * Runtime applications load the JavaScript implementation at
 * uis/backoffice/src/services/telemetry.js and call track() only.
 */

export const TELEMETRY_SCHEMA_VERSION = "1.0";

interface HealthCoreTelemetryRuntime {
  track(eventType: string, properties: Record<string, unknown>): void;
}

declare global {
  interface Window {
    HealthCoreTelemetry?: HealthCoreTelemetryRuntime;
  }
}

export function track(
  eventType: string,
  properties: Record<string, unknown>,
): void {
  window.HealthCoreTelemetry?.track(eventType, properties);
}
