import * as FileSystem from 'expo-file-system';
import type { Action } from 'expo-image-manipulator';

import { PACKAGE_JPEG_PROFILE, targetWidthForMaxEdge } from '../../core/imagePreparationPolicy';
import { sha256BytesHex } from '../../core/payloadFingerprint';
import { base64ToUint8Array } from '../localCsv/binaryCodec';
import { exportPhotoFileName } from './exportPhotoFileName';
import type { ResolvedExportPhoto } from './exportPhotoResolver';

export async function compressExportPhotos(
  photos: readonly ResolvedExportPhoto[],
  temporaryUris: Set<string>,
  signal?: AbortSignal,
): Promise<ResolvedExportPhoto[]> {
  const result: ResolvedExportPhoto[] = [];
  for (const photo of photos) {
    if (signal?.aborted) throw new Error('Exportación cancelada.');
    const profile = PACKAGE_JPEG_PROFILE;
    const width = targetWidthForMaxEdge({
      width: photo.width,
      height: photo.height,
      maxEdgeDimension: profile.maxEdge,
    });
    const jpeg = /^image\/jpe?g$/i.test(photo.mimeType);
    if (jpeg && width === null && photo.sizeBytes <= profile.targetBytes) {
      result.push(photo);
      continue;
    }

    const ImageManipulator = await import('expo-image-manipulator');
    const settings = { compress: profile.quality, format: ImageManipulator.SaveFormat.JPEG };
    const actions: Action[] = width === null ? [] : [{ resize: { width } }];
    let prepared = await ImageManipulator.manipulateAsync(photo.uri, actions, settings);
    temporaryUris.add(prepared.uri);
    const measuredWidth = targetWidthForMaxEdge({
      width: prepared.width,
      height: prepared.height,
      maxEdgeDimension: profile.maxEdge,
    });
    if (measuredWidth !== null) {
      prepared = await ImageManipulator.manipulateAsync(
        prepared.uri, [{ resize: { width: measuredWidth } }], settings,
      );
      temporaryUris.add(prepared.uri);
    }
    const { uri } = prepared;
    const getBytes = async () => base64ToUint8Array(await FileSystem.readAsStringAsync(uri, {
      encoding: FileSystem.EncodingType.Base64,
    }));
    const bytes = await getBytes();
    if (bytes.byteLength === 0) throw new Error('La compresión produjo un archivo vacío.');
    result.push({
      ...photo,
      uri,
      reencoded: true,
      exportFileName: exportPhotoFileName(photo.capturePhotoId, photo.sequenceNumber, 'photo.jpg'),
      mimeType: 'image/jpeg',
      width: prepared.width,
      height: prepared.height,
      sizeBytes: bytes.byteLength,
      sha256: sha256BytesHex(bytes),
      getBytes,
    });
  }
  return result;
}
