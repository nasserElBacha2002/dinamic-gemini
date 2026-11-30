import { describe, expect, it } from 'vitest';
import {
  isLabelsPortalHostname,
  LABELS_PORTAL_HOST,
  LEGACY_LABELS_PORTAL_HOSTS,
} from '../src/features/labels/portalHost';

describe('portalHost', () => {
  it('matches production and legacy portal subdomains', () => {
    expect(isLabelsPortalHostname(LABELS_PORTAL_HOST)).toBe(true);
    for (const legacy of LEGACY_LABELS_PORTAL_HOSTS) {
      expect(isLabelsPortalHostname(legacy)).toBe(true);
    }
    expect(isLabelsPortalHostname('dinamic-gemini.vercel.app')).toBe(false);
  });
});