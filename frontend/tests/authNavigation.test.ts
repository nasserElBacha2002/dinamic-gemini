import { describe, expect, it } from 'vitest';
import { isAllowedPostLoginRedirect, resolvePostLoginPath } from '../src/features/auth/authNavigation';
import { ROUTE_HOME, ROUTE_LABELS_PORTAL } from '../src/constants/appRoutes';
import type { AuthUser } from '../src/features/auth/types';

const portalUser: AuthUser = {
  id: 'labels_portal',
  username: 'portal',
  role: 'label_operator',
  client_id: 'c1',
};

describe('authNavigation', () => {
  it('rejects open redirect for portal-only users', () => {
    expect(isAllowedPostLoginRedirect('https://evil.test', portalUser)).toBe(false);
    expect(isAllowedPostLoginRedirect('/inventories', portalUser)).toBe(false);
    expect(isAllowedPostLoginRedirect(ROUTE_LABELS_PORTAL, portalUser)).toBe(true);
  });

  it('defaults portal user to etiquetas', () => {
    expect(resolvePostLoginPath(portalUser, '/inventories')).toBe(ROUTE_LABELS_PORTAL);
    expect(resolvePostLoginPath(portalUser, ROUTE_LABELS_PORTAL)).toBe(ROUTE_LABELS_PORTAL);
  });

  it('allows admin home redirect', () => {
    const admin: AuthUser = { id: 'admin', username: 'admin', role: 'platform_admin' };
    expect(resolvePostLoginPath(admin, null)).toBe(ROUTE_HOME);
    expect(isAllowedPostLoginRedirect('/clientes', admin)).toBe(true);
  });
});