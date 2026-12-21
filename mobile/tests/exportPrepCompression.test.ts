import * as FileSystem from 'expo-file-system';
import { manipulateAsync } from 'expo-image-manipulator';
import { sha256BytesHex } from '../src/core/payloadFingerprint';
import { compressExportPhotos } from '../src/features/exportPrep/compressExportPhotos';
import type { ResolvedExportPhoto } from '../src/features/exportPrep/exportPhotoResolver';

jest.mock('expo-file-system', () => ({
  EncodingType: { Base64: 'base64' },
  readAsStringAsync: jest.fn(),
}));
jest.mock('expo-image-manipulator', () => ({
  SaveFormat: { JPEG: 'jpeg' },
  manipulateAsync: jest.fn(),
}));

const original: ResolvedExportPhoto = {
  capturePhotoId: 'photo-1',
  captureSessionId: 'session-1',
  source: 'VALIDATED_STAGING',
  uri: 'file:///staging/photo.jpg',
  exportFileName: '0001_photo-1.jpg',
  sizeBytes: 1_400_000,
  sha256: 'original',
  sequenceNumber: 1,
  displayName: 'photo.jpg',
  freezeId: 'freeze-1',
  freezeGeneration: 1,
  mimeType: 'image/jpeg',
  width: 2560,
  height: 1920,
  clientFileId: 'file-1',
  getBytes: jest.fn(),
};

test('the export descriptor refers to the compressed bytes and preserves capture identity', async () => {
  const uri = 'file:///cache/prepared.jpg';
  jest.mocked(manipulateAsync).mockResolvedValue({ uri, width: 1920, height: 1440 });
  jest.mocked(FileSystem.readAsStringAsync).mockResolvedValue('AQID');
  const temporaryUris = new Set<string>();
  const [prepared] = await compressExportPhotos([original], temporaryUris);
  expect(manipulateAsync).toHaveBeenCalledWith(
    original.uri, [{ resize: { width: 1920 } }], { compress: 0.82, format: 'jpeg' },
  );
  expect(temporaryUris).toEqual(new Set([uri]));
  expect(prepared).toMatchObject({
    capturePhotoId: original.capturePhotoId,
    clientFileId: original.clientFileId,
    uri,
    sizeBytes: 3,
    sha256: sha256BytesHex(Uint8Array.of(1, 2, 3)),
    width: 1920,
    height: 1440,
  });
  await expect(prepared?.getBytes()).resolves.toEqual(Uint8Array.of(1, 2, 3));
});
