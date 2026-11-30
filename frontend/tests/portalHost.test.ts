import { describe, expect, it } from 'vitest';
import {
  isLabelsPortalHostname,
  LABELS_PORTAL_HOST_PRODUCTION,
  LABELS_PORTAL_HOST_VERCEL,
} from '../src/features/labels/portalHost';

describe('portalHost', () => {
  it('matches Vercel and custom production subdomains', () => {
    expect(isLabelsPortalHostname(LABELS_PORTAL_HOST_VERCEL)).toBe(true);
    expect(isLabelsPortalHostname(LABELS_PORTAL_HOST_PRODUCTION)).toBe(true);
    expect(isLabelsPortalHostname('dinamic-gemini.vercel.app')).toBe(false);
  });
});