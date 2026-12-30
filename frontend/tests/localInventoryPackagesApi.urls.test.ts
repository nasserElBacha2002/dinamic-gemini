import { describe, expect, it } from 'vitest';
import {
  localInventoryPackagesPath,
  withProvisionalClientQuery,
} from '../src/api/localInventoryPackagesApi';

describe('local inventory package API URLs', () => {
  const invId = 'e61fa059-2688-4651-9dc5-e0222f5cfbf6';
  const clientId = '1bddf0e6-8c69-4757-8ac7-472090b65c58';

  it('keeps uploads path before the provisional query', () => {
    const init = withProvisionalClientQuery(
      `${localInventoryPackagesPath(invId)}/uploads/init`,
      { provisionalClientId: clientId }
    );
    expect(init).toContain('/local-inventory-packages/uploads/init?');
    expect(init).toContain(`provisional_client_id=${encodeURIComponent(clientId)}`);
    expect(init).not.toMatch(/local-inventory-packages\?[^/]*\/uploads/);
  });
});