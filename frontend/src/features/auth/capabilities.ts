/**
 * Mirrors backend `src/application/services/observability_access.py` capability names.
 */

export const CAP_PRODUCT_LABELS_ISSUE = 'product_labels:issue';
export const CAP_LABEL_PORTAL_MANAGE = 'label_portal:manage';

export const ROLE_LABEL_OPERATOR = 'label_operator';
export const ROLE_PLATFORM_ADMIN = 'platform_admin';
export const ROLE_COMPANY_ADMIN = 'company_admin';
export const ROLE_OPERATOR = 'operator';
export const ROLE_ADMINISTRATOR_LEGACY = 'administrator';

const ROLE_CAPABILITIES: Record<string, readonly string[]> = {
  [ROLE_OPERATOR]: [CAP_PRODUCT_LABELS_ISSUE],
  [ROLE_COMPANY_ADMIN]: [CAP_PRODUCT_LABELS_ISSUE],
  [ROLE_PLATFORM_ADMIN]: [CAP_PRODUCT_LABELS_ISSUE, CAP_LABEL_PORTAL_MANAGE],
  administrator: [CAP_PRODUCT_LABELS_ISSUE, CAP_LABEL_PORTAL_MANAGE],
  admin: [CAP_PRODUCT_LABELS_ISSUE, CAP_LABEL_PORTAL_MANAGE],
  operador: [CAP_PRODUCT_LABELS_ISSUE],
  supervisor: [CAP_PRODUCT_LABELS_ISSUE],
  responsable: [CAP_PRODUCT_LABELS_ISSUE],
  [ROLE_LABEL_OPERATOR]: [CAP_PRODUCT_LABELS_ISSUE],
};

function normalizeRole(role: string | undefined | null): string {
  const key = (role ?? '').trim().toLowerCase();
  if (!key || key === ROLE_ADMINISTRATOR_LEGACY) return ROLE_PLATFORM_ADMIN;
  return key;
}

export function capabilitiesForRole(role: string | undefined | null): ReadonlySet<string> {
  const raw = (role ?? '').trim().toLowerCase();
  const caps = ROLE_CAPABILITIES[raw] ?? ROLE_CAPABILITIES[normalizeRole(role)] ?? [];
  return new Set(caps);
}

export function userHasCapability(
  user: { role?: string | null } | null | undefined,
  capability: string
): boolean {
  if (!user) return false;
  return capabilitiesForRole(user.role).has(capability);
}

export function isLabelPortalOnlyUser(user: { role?: string | null } | null | undefined): boolean {
  return normalizeRole(user?.role) === ROLE_LABEL_OPERATOR;
}

export function canIssueProductLabels(user: { role?: string | null } | null | undefined): boolean {
  return userHasCapability(user, CAP_PRODUCT_LABELS_ISSUE);
}

export function isLabelPortalDbUser(
  user: { id?: string | null } | null | undefined
): boolean {
  return (user?.id ?? '').startsWith('lpu:');
}

export function canManageLabelPortal(user: { role?: string | null } | null | undefined): boolean {
  return userHasCapability(user, CAP_LABEL_PORTAL_MANAGE);
}