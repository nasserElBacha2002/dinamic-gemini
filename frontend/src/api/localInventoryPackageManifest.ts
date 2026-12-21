import { ApiError } from './types';

/** Read the inventory from a ZIP_STORED manifest without loading photos. */
export async function readStoredPackageInventory(file: Blob): Promise<string | undefined> {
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
          return typeof manifest?.inventory_id === 'string' ? manifest.inventory_id.trim() : undefined;
        } catch {
          return;
        }
      }
      entry = nameEnd + directory.getUint16(entry + 30, true) + directory.getUint16(entry + 32, true);
    }
    return;
  }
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
