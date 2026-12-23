import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";

const CHUNK = 1 << 20;

/** Incrementally hash a file in 1 MiB chunks for image upload reservation. */
export async function sha256File(file: File, onProgress?: (fraction: number) => void): Promise<string> {
  const hash = sha256.create();
  for (let offset = 0; offset < file.size; offset += CHUNK) {
    const chunk = await file.slice(offset, offset + CHUNK).arrayBuffer();
    hash.update(new Uint8Array(chunk));
    onProgress?.(Math.min(1, (offset + CHUNK) / file.size));
  }
  return bytesToHex(hash.digest());
}
