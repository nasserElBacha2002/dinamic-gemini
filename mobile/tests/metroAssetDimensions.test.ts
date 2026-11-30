import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const requireCjs = createRequire(__filename);
const metro = requireCjs('metro/src/Assets');
const pixel = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j5h0AAAAASUVORK5CYII=',
  'base64',
);

test('Metro reads image dimensions from a buffer and from an ordinary asset file', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'metro-asset-'));
  const file = join(directory, 'pixel.png');

  try {
    await writeFile(file, pixel);
    expect(metro.getAssetSize('png', pixel, file)).toEqual({ width: 1, height: 1 });
    await expect(metro.getAssetData(file, 'pixel.png', [], null, '/assets')).resolves.toMatchObject({
      width: 1,
      height: 1,
    });
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
