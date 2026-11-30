/**
 * Hostnames for the standalone labels portal (same Vercel deployment as Conteo).
 * Canonical: https://etiquetas.dinamiceducation.com
 * Override locally via VITE_LABELS_PORTAL_HOST.
 */

export const LABELS_PORTAL_HOST = 'etiquetas.dinamiceducation.com';

/** Previous Vercel subdomains; still recognized until edge redirects fully replace them. */
export const LEGACY_LABELS_PORTAL_HOSTS = [
  'etiquetas.dinamic-gemini.vercel.app',
  'etiquetas.dinamic-gemini.vercel.com',
] as const;

const BUILT_IN_PORTAL_HOSTS = new Set<string>([
  LABELS_PORTAL_HOST,
  ...LEGACY_LABELS_PORTAL_HOSTS,
]);

export function isLabelsPortalHostname(hostname?: string): boolean {
  const host = (
    hostname ?? (typeof window !== 'undefined' ? window.location.hostname : '')
  )
    .trim()
    .toLowerCase();
  if (!host) return false;
  const fromEnv = (import.meta.env.VITE_LABELS_PORTAL_HOST ?? '').trim().toLowerCase();
  if (fromEnv && host === fromEnv) return true;
  return BUILT_IN_PORTAL_HOSTS.has(host);
}