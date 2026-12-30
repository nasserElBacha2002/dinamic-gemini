import { ApiError } from './types';

export type StoredPackageManifestHint = {
  inventory_id?: string;
  inventory_provisional?: boolean;
  inventory_name?: string;
  client_id?: string;
};

function parseManifestPayload(manifest: unknown): StoredPackageManifestHint | undefined {
  if (!manifest || typeof manifest !== 'object') return;
  const record = manifest as Record<string, unknown>;
  const inventory_id =
    typeof record.inventory_id === 'string' ? record.inventory_id.trim() : undefined;
  const inventory_name =
    typeof record.inventory_name === 'string' ? record.inventory_name.trim() : undefined;
  const client_id = typeof record.client_id === 'string' ? record.client_id.trim() : undefined;
  const inventory_provisional =
    record.inventory_provisional === true ||
    record.inventory_provisional === 1 ||
    record.inventory_provisional === 'true';
  return {
    inventory_id: inventory_id || undefined,
    inventory_name: inventory_name || undefined,
    client_id: client_id || undefined,
    inventory_provisional,
  };
}

async function readManifestFromStoredZip(file: Blob): Promise<StoredPackageManifestHint | undefined> {
  const endSize = 22;
  if (file.size < endSize) return;
  const tailStart = Math.max(0, file.size - endSize - 65535);
  const tail = new DataView(await file.slice(tailStart).arrayBuffer());
  const decoder = new TextDecoder();
  for (let end = tail.byteLength - endSize; end >= 0; end--) {
    if (tail.getUint32(end, true) !== 0x06054b50 ||
        end + endSize + tail.getUint16(end + 20, true) !== tail.byteLength) continue;
    const size = tail.getUint32(end + 12, true);
    const offset = tail.getUint32(end + 16, true);
    if (size > 2 * 1024 * 1024 || offset + size > tailStart + end) return;

    const directory = new DataView(await file.slice(offset, offset + size).arrayBuffer());
    for (let entry = 0; entry + 46 <= size;) {
      if (directory.getUint32(entry, true) !== 0x02014b50) return;
      const nameSize = directory.getUint16(entry + 28, true);
      const nameEnd = entry + 46 + nameSize;
      if (nameEnd > size) return;
      const name = decoder.decode(new Uint8Array(directory.buffer, entry + 46, nameSize));
      if (name === 'manifest.json') {
        if (directory.getUint16(entry + 10, true) !== 0) return;
        const manifestSize = directory.getUint32(entry + 20, true);
        const headerOffset = directory.getUint32(entry + 42, true);
        if (manifestSize > 1024 * 1024 || headerOffset + 30 > offset) return;
        const header = new DataView(await file.slice(headerOffset, headerOffset + 30).arrayBuffer());
        if (header.getUint32(0, true) !== 0x04034b50) return;
        const start = headerOffset + 30 + header.getUint16(26, true) + header.getUint16(28, true);
        if (start + manifestSize > offset) return;
        try {
          const manifest = JSON.parse(await file.slice(start, start + manifestSize).text());
          return parseManifestPayload(manifest);
        } catch {
          return;
        }
      }
      entry = nameEnd + directory.getUint16(entry + 30, true) + directory.getUint16(entry + 32, true);
    }
    return;
  }
}

/** Read the inventory from a ZIP_STORED manifest without loading photos. */
export async function readStoredPackageInventory(file: Blob): Promise<string | undefined> {
  return (await readManifestFromStoredZip(file))?.inventory_id;
}

/** Read manifest hints used to create a provisional inventory on import. */
export async function readStoredPackageManifestHint(
  file: Blob
): Promise<StoredPackageManifestHint | undefined> {
  return readManifestFromStoredZip(file);
}

export async function assertStoredPackageInventory(file: Blob, inventoryId: string): Promise<void> {
  const actual = await readStoredPackageInventory(file);
  if (actual && actual !== inventoryId) {
    const detail = `(paquete: ${actual}, inventario abierto: ${inventoryId})`;
    throw new ApiError(detail, 422, {
      code: 'LOCAL_INVENTORY_PACKAGE_INVENTORY_MISMATCH',
      detail,
    });
  }
}