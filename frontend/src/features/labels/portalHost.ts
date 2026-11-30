/**
 * Hostnames for the standalone labels portal (same Vercel deployment as Conteo).
 * Custom prod domain can be added here; override locally via VITE_LABELS_PORTAL_HOST.
 */

export const LABELS_PORTAL_HOST_VERCEL = 'etiquetas.dinamic-gemini.vercel.app';
export const LABELS_PORTAL_HOST_PRODUCTION = 'etiquetas.dinamiceducation.com';

const BUILT_IN_PORTAL_HOSTS = new Set<string>([
  LABELS_PORTAL_HOST_VERCEL,
  LABELS_PORTAL_HOST_PRODUCTION,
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

/** Primary hostname documented for operators (Vercel until custom DNS). */
export const LABELS_PORTAL_HOST = LABELS_PORTAL_HOST_VERCEL;