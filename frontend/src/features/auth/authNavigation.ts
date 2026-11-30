import {
  ROUTE_HOME,
  ROUTE_LABELS_PORTAL,
  ROUTE_LOGIN,
  isSafeInAppRedirect,
} from '../../constants/appRoutes';
import { isLabelPortalOnlyUser } from './capabilities';
import { isLabelsPortalHostname } from '../labels/portalHost';
import type { AuthUser } from './types';

const PORTAL_ALLOWED_NEXT_PATHS = new Set<string>([ROUTE_LABELS_PORTAL]);

export function isAllowedPostLoginRedirect(
  path: string,
  user: AuthUser | null | undefined
): boolean {
  const normalized = path.trim();
  if (!isSafeInAppRedirect(normalized) || normalized === ROUTE_LOGIN) {
    return false;
  }
  if (user && isLabelPortalOnlyUser(user)) {
    return PORTAL_ALLOWED_NEXT_PATHS.has(normalized);
  }
  if (isLabelsPortalHostname()) {
    return PORTAL_ALLOWED_NEXT_PATHS.has(normalized);
  }
  return true;
}

export function resolvePostLoginPath(user: AuthUser, nextParam: string | null | undefined): string {
  const next = (nextParam ?? '').trim();
  if (next && isAllowedPostLoginRedirect(next, user)) {
    return next;
  }
  if (isLabelPortalOnlyUser(user) || isLabelsPortalHostname()) {
    return ROUTE_LABELS_PORTAL;
  }
  return ROUTE_HOME;
}