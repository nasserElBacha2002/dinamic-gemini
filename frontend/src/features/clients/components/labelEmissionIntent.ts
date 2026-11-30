/** Stable idempotency scope for one logical label print intent (DIN-563 H8). */

export interface LabelEmissionFingerprint {
  clientId: string;
  internalCode: string;
  quantity: number;
  copies: number;
}

export function buildLabelEmissionFingerprint(
  clientId: string,
  internalCode: string,
  quantity: number,
  copies: number
): string {
  return [clientId.trim(), internalCode.trim(), String(quantity), String(copies)].join('|');
}

export interface LabelEmissionIntent {
  fingerprint: string;
  idempotencyKey: string;
  operationId: number;
}

export function createLabelEmissionIntent(
  fingerprint: string,
  operationId: number
): LabelEmissionIntent {
  const idempotencyKey =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return { fingerprint, idempotencyKey, operationId };
}