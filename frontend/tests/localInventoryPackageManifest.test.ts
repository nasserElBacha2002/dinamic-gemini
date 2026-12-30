import { File as NodeFile } from 'node:buffer';
import { webcrypto } from 'node:crypto';
import { describe, expect, it, vi } from 'vitest';
import { uploadLocalInventoryPackage } from '../src/api/localInventoryPackagesApi';
import {
  readStoredPackageInventory,
  readStoredPackageManifestHint,
} from '../src/api/localInventoryPackageManifest';

function storedManifest(
  inventoryId: string,
  extra: Record<string, unknown> = {}
): File {
  const encoder = new TextEncoder();
  const name = encoder.encode('manifest.json');
  const body = encoder.encode(JSON.stringify({ inventory_id: inventoryId, ...extra }));
  const centralOffset = 30 + name.length + body.length;
  const centralSize = 46 + name.length;
  const zip = new Uint8Array(centralOffset + centralSize + 22);
  const view = new DataView(zip.buffer);
  view.setUint32(0, 0x04034b50, true);
  view.setUint16(26, name.length, true);
  zip.set(name, 30);
  zip.set(body, 30 + name.length);
  view.setUint32(centralOffset, 0x02014b50, true);
  view.setUint32(centralOffset + 20, body.length, true);
  view.setUint16(centralOffset + 28, name.length, true);
  zip.set(name, centralOffset + 46);
  const end = centralOffset + centralSize;
  view.setUint32(end, 0x06054b50, true);
  view.setUint32(end + 12, centralSize, true);
  view.setUint32(end + 16, centralOffset, true);
  return new NodeFile([zip], 'package.zip') as unknown as File;
}

describe('stored ZIP manifest preflight', () => {
  it('reads the package inventory from the ZIP', async () => {
    await expect(readStoredPackageInventory(storedManifest('inv-1'))).resolves.toBe('inv-1');
  });

  it('reads provisional manifest hints from the ZIP', async () => {
    await expect(
      readStoredPackageManifestHint(
        storedManifest('inv-prov', {
          inventory_provisional: true,
          inventory_name: 'Local capture',
          client_id: 'client-1',
        })
      )
    ).resolves.toMatchObject({
      inventory_id: 'inv-prov',
      inventory_provisional: true,
      inventory_name: 'Local capture',
      client_id: 'client-1',
    });
  });

  it('rejects a different inventory before any network request', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch');
    try {
      await expect(uploadLocalInventoryPackage('inv-1', storedManifest('inv-2'), vi.fn()))
        .rejects.toMatchObject({ data: { code: 'LOCAL_INVENTORY_PACKAGE_INVENTORY_MISMATCH' } });
      expect(fetch).not.toHaveBeenCalled();
    } finally {
      fetch.mockRestore();
    }
  });

  it('reports browser upload progress and retries the same block', async () => {
    const file = storedManifest('inv-1');
    const firstBlockSize = file.size - 1;
    const paths: string[] = [];
    let failed = false;
    class FakeXhr {
      readonly upload: { onprogress?: (event: { loaded: number }) => void } = {};
      timeout = 0;
      status = 200;
      statusText = '';
      responseText = '{}';
      path = '';
      onerror?: () => void;
      onload?: () => void;

      open(_method: string, path: string) { this.path = path; }
      setRequestHeader() {}
      send(chunk: Blob) {
        paths.push(this.path);
        this.upload.onprogress?.({ loaded: chunk.size });
        if (!failed) {
          failed = true;
          this.onerror?.();
        } else {
          this.onload?.();
        }
      }
    }
    const response = { package_id: 'package-1' };
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        upload_id: 'upload-1',
        chunk_bytes: firstBlockSize,
      })))
      .mockResolvedValueOnce(new Response(JSON.stringify(response)));
    const progress = vi.fn();
    vi.stubGlobal('crypto', webcrypto);
    vi.stubGlobal('XMLHttpRequest', FakeXhr);
    vi.stubGlobal('fetch', fetch);
    try {
      await expect(uploadLocalInventoryPackage('inv-1', file, progress)).resolves.toEqual(response);
      expect(paths.map((path) => path.split('/').at(-1))).toEqual(['0', '0', '1']);
      expect(progress).toHaveBeenCalledWith(expect.objectContaining({
        block: 1, totalBlocks: 2, attempt: 2, sentBytes: firstBlockSize,
        bytesPerSecond: expect.any(Number),
      }));
      expect(progress).toHaveBeenLastCalledWith(expect.objectContaining({
        block: 2, totalBlocks: 2, sentBytes: file.size, totalBytes: file.size,
      }));
      expect(fetch.mock.calls[1]?.[0]).toMatch(/\/upload-1\/complete$/);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
