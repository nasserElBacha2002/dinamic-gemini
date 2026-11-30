import { describe, expect, it } from 'vitest';
import {
  canIssueProductLabels,
  isLabelPortalOnlyUser,
} from '../src/features/auth/capabilities';

describe('labels portal capabilities', () => {
  it('allows platform and company admins to issue labels', () => {
    expect(canIssueProductLabels({ role: 'platform_admin' })).toBe(true);
    expect(canIssueProductLabels({ role: 'company_admin' })).toBe(true);
  });

  it('denies readers', () => {
    expect(canIssueProductLabels({ role: 'reader' })).toBe(false);
  });

  it('identifies label portal only users', () => {
    expect(isLabelPortalOnlyUser({ role: 'label_operator' })).toBe(true);
    expect(isLabelPortalOnlyUser({ role: 'platform_admin' })).toBe(false);
  });
});