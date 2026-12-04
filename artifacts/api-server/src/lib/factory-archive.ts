import { gzipSync } from "node:zlib";

type ArchiveFile = {
  name: string;
  content: string;
};

function writeOctal(header: Buffer, offset: number, length: number, value: number): void {
  const octal = Math.max(0, value).toString(8).padStart(length - 1, "0");
  header.write(`${octal}\0`, offset, length, "ascii");
}

function createTarEntry(file: ArchiveFile): Buffer {
  const content = Buffer.from(file.content, "utf8");
  const header = Buffer.alloc(512);
  header.write(file.name.slice(0, 100), 0, 100, "utf8");
  writeOctal(header, 100, 8, 0o644);
  writeOctal(header, 108, 8, 0);
  writeOctal(header, 116, 8, 0);
  writeOctal(header, 124, 12, content.length);
  writeOctal(header, 136, 12, 0);
  header.fill(0x20, 148, 156);
  header[156] = "0".charCodeAt(0);
  header.write("ustar\0", 257, 6, "ascii");
  header.write("00", 263, 2, "ascii");

  let checksum = 0;
  for (const byte of header) checksum += byte;
  header.write(`${checksum.toString(8).padStart(6, "0")}\0 `, 148, 8, "ascii");

  const contentPadding = Buffer.alloc((512 - (content.length % 512)) % 512);
  return Buffer.concat([header, content, contentPadding]);
}

export function createFactoryArchive(files: ArchiveFile[]): Buffer {
  const entries = files.map(createTarEntry);
  return gzipSync(Buffer.concat([...entries, Buffer.alloc(1024)]), { level: 6 });
}
