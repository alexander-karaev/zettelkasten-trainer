import type { Attachment } from "./types";

export const MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024;
export const MAX_ATTACHMENTS_PER_MESSAGE = 6;

function isSupported(mediaType: string): boolean {
  return mediaType.startsWith("image/") || mediaType === "application/pdf";
}

// Reads a File into the {media_type, data_base64, filename} shape the backend expects, entirely
// client-side (FileReader's data: URL already base64-encodes the bytes -- this just strips the
// "data:<mime>;base64," prefix). Rejects anything that isn't an image or a PDF, and anything over
// the size cap, before any network call.
export function readAttachment(file: File, maxBytes: number = MAX_ATTACHMENT_BYTES): Promise<Attachment> {
  if (!isSupported(file.type)) {
    return Promise.reject(new Error(`${file.name} is not an image or a PDF`));
  }
  if (file.size > maxBytes) {
    return Promise.reject(new Error(`${file.name} is larger than ${Math.floor(maxBytes / (1024 * 1024))}MB`));
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error(`Could not read ${file.name}`));
    reader.onload = () => {
      const dataUrl = reader.result as string;
      const comma = dataUrl.indexOf(",");
      if (comma === -1) {
        reject(new Error(`Could not read ${file.name}`));
        return;
      }
      resolve({ media_type: file.type, data_base64: dataUrl.slice(comma + 1), filename: file.name });
    };
    reader.readAsDataURL(file);
  });
}
