/**
 * Image upload helpers shared by the session composer.
 *
 * This module owns the rules that turn a user-selected ``File`` into something
 * the LLM API can actually accept:
 *
 *   1. Detection      — ``looksLikeImageFile`` picks the image path (re-encode
 *                       + base64) at once; ``sniffImageMime`` then reads the
 *                       first bytes, and a file that is not an image moves to
 *                       the file path (multipart upload to the backend, which
 *                       reads every upload's content).
 *   2. Encoding       — ``readFileAsDataUrl`` turns a ``File`` into a base64
 *                       ``data:`` URL the backend persists into a message
 *                       part. The backend then materialises it to disk
 *                       (see ``_materialize_data_url_to_disk``) before
 *                       handing it to the LLM adapter.
 *   3. Compression    — ``compressImageFile`` re-encodes images to JPEG with
 *                       a hard edge cap so a single multi-image turn stays
 *                       well under the ~1 MB body limit most upstream LLM
 *                       gateways enforce.
 *   4. Batch policy   — ``batchCompressOptions`` picks tighter compression
 *                       parameters when the user attaches several images in
 *                       one turn.
 */

/** Image MIME types we emit to the LLM API (BMP is re-encoded to JPEG first). */
export const IMAGE_MIME_TYPES = new Set([
  'image/jpeg',
  'image/png',
  'image/gif',
  'image/webp',
]);

/** BMP header sizes (BITMAPCOREHEADER … BITMAPV5HEADER), as the backend checks them. */
const BMP_HEADER_SIZES = new Set([12, 40, 52, 56, 64, 108, 124]);

/** Names and browser types that suggest an image; ``sniffImageMime`` has the last word. */
const LIKELY_IMAGE_MIME_TYPES = new Set([...IMAGE_MIME_TYPES, 'image/bmp']);
const LIKELY_IMAGE_EXTENSIONS = new Set(['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp']);

// Cap LLM payload size. base64 inflates bytes by ~4/3, so each MB of raw
// image becomes ~1.4 MB on the wire — a single 4-image batch easily blows
// past the 1 MB body limits commonly enforced by upstream gateways and shows
// up to the user as "Connection error". We re-encode every image as JPEG
// with a hard edge cap so even a 4-image batch stays well under 1 MB total.
//
// PNG transparency is intentionally flattened onto white. For LLM image
// understanding (the only place these compressed copies are sent) the alpha
// channel almost never matters, and keeping PNG would routinely produce
// 3-5× larger payloads than JPEG for screenshots / charts.
export const IMAGE_MAX_EDGE_PX = 1280;
export const IMAGE_QUALITY = 0.82;
/** Files smaller than this are passed through untouched (default path). */
export const IMAGE_PASSTHROUGH_BYTES = 180 * 1024;

/** Wire-format payload for a file part sent in ``prompt_async``. */
export interface FilePartData {
  id?: string;
  /** Inline images use a data URL; staged documents use uploadID instead. */
  url?: string;
  uploadID?: string;
  mime: string;
  filename: string;
}

/** Backward-compatible alias used by existing image-only callers. */
export type ImagePartData = FilePartData;

/** A single ``parts[]`` entry in the ``prompt_async`` request body. */
export type PromptPart = Record<string, unknown>;

/**
 * Build the canonical ``parts: []`` array sent to ``/api/session/{id}/prompt_async``.
 *
 * The wire-format invariant is:
 *   - text always comes first (when present)
 *   - each image follows as ``{type: 'file', url, mime, filename}``
 *   - the array must NEVER be empty — text-only callers fall back to a
 *     synthetic empty-text entry so the backend contract (a non-empty
 *     ``parts`` list) is preserved
 *
 * Centralised so all four send sites (Session/index.tsx, useSessionChat,
 * SessionChat live preview + payload) emit the same shape and a future
 * change to the wire format only touches one file.
 */
export function buildPromptParts(
  text: string,
  fileParts?: FilePartData[],
): PromptPart[] {
  const parts: PromptPart[] = [];
  if (text) parts.push({ type: 'text', text });
  if (fileParts && fileParts.length > 0) {
    for (const file of fileParts) {
      parts.push({
        type: 'file',
        ...(file.id ? { id: file.id } : {}),
        ...(file.url ? { url: file.url } : {}),
        ...(file.uploadID ? { uploadID: file.uploadID } : {}),
        mime: file.mime,
        filename: file.filename,
      });
    }
  }
  if (parts.length === 0) {
    parts.push({ type: 'text', text });
  }
  return parts;
}

/** Lower-cased extension (without the leading dot) or ``''`` for no extension. */
export function getFileExtension(filename: string): string {
  const normalized = filename.toLowerCase();
  const idx = normalized.lastIndexOf('.');
  return idx >= 0 ? normalized.slice(idx + 1) : '';
}

/**
 * Whether ``file`` is named or typed like an image the composer sends inline.
 * Only a first guess, made at once: the bytes are checked before it is sent
 * as an image, and a file that is not one goes to the file upload instead.
 * Other files (an image without such a name included) are uploaded and read
 * by the server, which looks at their content.
 */
export function looksLikeImageFile(file: File): boolean {
  return LIKELY_IMAGE_MIME_TYPES.has(file.type) || LIKELY_IMAGE_EXTENSIONS.has(getFileExtension(file.name));
}

/** The image type the bytes start with, or ``null`` when they are not an image sent inline. */
export function imageMimeFromBytes(bytes: Uint8Array): string | null {
  const startsWith = (...signature: number[]) => signature.every((value, index) => bytes[index] === value);
  if (startsWith(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)) return 'image/png';
  if (startsWith(0xff, 0xd8, 0xff)) return 'image/jpeg';
  if (startsWith(0x47, 0x49, 0x46, 0x38) && (bytes[4] === 0x37 || bytes[4] === 0x39) && bytes[5] === 0x61) {
    return 'image/gif';
  }
  if (startsWith(0x52, 0x49, 0x46, 0x46) && bytes[8] === 0x57 && bytes[9] === 0x45 && bytes[10] === 0x42 && bytes[11] === 0x50) {
    return 'image/webp';
  }
  if (startsWith(0x42, 0x4d) && bytes.length >= 18 && bytes[6] === 0 && bytes[7] === 0 && bytes[8] === 0 && bytes[9] === 0) {
    const headerSize = (bytes[14] | (bytes[15] << 8) | (bytes[16] << 16) | (bytes[17] << 24)) >>> 0;
    if (BMP_HEADER_SIZES.has(headerSize)) return 'image/bmp';
  }
  return null;
}

/**
 * The image type in ``file``'s first bytes, or ``null`` when it should go
 * through the file upload instead: a renamed file is taken for what it is.
 */
export async function sniffImageMime(file: File): Promise<string | null> {
  try {
    return imageMimeFromBytes(await readBytes(file.slice(0, 32)));
  } catch {
    return null;
  }
}

function readBytes(blob: Blob): Promise<Uint8Array> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  });
}

/** Read a ``File`` as a ``data:<mime>;base64,...`` URL. */
export function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = (e) => resolve(e.target?.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function encodeJpegFromBitmap(
  bitmap: ImageBitmap,
  maxEdge: number,
  quality: number,
): Promise<Blob | null> {
  const { width, height } = bitmap;
  const longest = Math.max(width, height);
  const scale = longest > maxEdge ? maxEdge / longest : 1;
  const targetW = Math.max(1, Math.round(width * scale));
  const targetH = Math.max(1, Math.round(height * scale));

  const canvas = document.createElement('canvas');
  canvas.width = targetW;
  canvas.height = targetH;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  // Flatten alpha onto white so transparent regions don't turn black in JPEG.
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, targetW, targetH);
  ctx.drawImage(bitmap, 0, 0, targetW, targetH);
  return await new Promise((resolve) => {
    canvas.toBlob((b) => resolve(b), 'image/jpeg', quality);
  });
}

/**
 * Re-encode ``file`` as a downscaled JPEG when it would otherwise be too big
 * to send to an upstream LLM gateway. Falls back to the original ``File`` on
 * any error so the upload path stays best-effort.
 */
export async function compressImageFile(
  file: File,
  opts: { maxEdge?: number; quality?: number } = {},
): Promise<File> {
  const maxEdge = opts.maxEdge ?? IMAGE_MAX_EDGE_PX;
  const quality = opts.quality ?? IMAGE_QUALITY;
  // Types the LLM API does not take (BMP) are always re-encoded.
  const sendable = IMAGE_MIME_TYPES.has(file.type);
  // Tiny images go through untouched, but only when caller didn't request a
  // smaller maxEdge (a batched turn may want to squeeze even small inputs).
  if (sendable && file.size <= IMAGE_PASSTHROUGH_BYTES && opts.maxEdge === undefined) {
    return file;
  }
  if (file.type === 'image/gif') return file; // animation would be lost.

  let bitmap: ImageBitmap | null = null;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return file;
  }
  try {
    const blob = await encodeJpegFromBitmap(bitmap, maxEdge, quality);
    if (!blob || (sendable && blob.size >= file.size)) return file;
    const newName = file.name.replace(/\.[^.]+$/, '.jpg');
    return new File([blob], newName, { type: 'image/jpeg' });
  } finally {
    bitmap.close?.();
  }
}

/**
 * Pick compression parameters based on how many images the user has attached
 * in this turn. More images → tighter cap so the combined base64 body stays
 * well under typical 1 MB body limits at upstream gateways.
 *
 * For a single image we deliberately leave `maxEdge` unset so that
 * `compressImageFile` can apply its passthrough fast-path for small images
 * (≤ IMAGE_PASSTHROUGH_BYTES). The passthrough is gated on
 * `opts.maxEdge === undefined`, so returning the default value here would
 * bypass it and force-compress tiny PNGs into lower-quality JPEGs.
 */
export function batchCompressOptions(
  count: number,
): { maxEdge?: number; quality: number } {
  if (count >= 4) return { maxEdge: 768, quality: 0.78 };
  if (count >= 2) return { maxEdge: 1024, quality: 0.80 };
  // Single image: omit maxEdge so compressImageFile may skip re-encoding
  // small files entirely.
  return { quality: IMAGE_QUALITY };
}
