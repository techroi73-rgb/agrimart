import { NextRequest, NextResponse } from 'next/server';
import fs from 'fs/promises';
import path from 'path';
import { getCmsSetting } from '@/lib/db';

interface StoredAssetRecord {
  mimeType: string;
  base64?: string;
  fileName: string;
  chunked?: boolean;
  chunkCount?: number;
  uploadId?: string;
}

const MIME_MAP: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.svg': 'image/svg+xml',
  '.gif': 'image/gif',
  '.avif': 'image/avif',
  '.pdf': 'application/pdf',
  '.doc': 'application/msword',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xls': 'application/vnd.ms-excel',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.csv': 'text/csv',
  '.txt': 'text/plain',
  '.mp4': 'video/mp4',
  '.webm': 'video/webm',
  '.mov': 'video/quicktime',
  '.m4v': 'video/x-m4v',
  '.ogg': 'video/ogg',
};

function buildBinaryResponse(req: NextRequest, buffer: Buffer, contentType: string): NextResponse {
  const total = buffer.length;
  const rangeHeader = req.headers.get('range');

  if (rangeHeader && rangeHeader.startsWith('bytes=')) {
    const [startStr, endStr] = rangeHeader.replace(/^bytes=/, '').split('-');
    const start = startStr ? Math.max(0, parseInt(startStr, 10)) : 0;
    const end = endStr ? Math.min(total - 1, parseInt(endStr, 10)) : total - 1;

    if (!Number.isNaN(start) && !Number.isNaN(end) && start <= end && start < total) {
      const chunk = buffer.subarray(start, end + 1);
      return new NextResponse(new Uint8Array(chunk), {
        status: 206,
        headers: {
          'Content-Type': contentType,
          'Content-Range': `bytes ${start}-${end}/${total}`,
          'Accept-Ranges': 'bytes',
          'Content-Length': String(chunk.length),
          'Cache-Control': 'public, max-age=31536000, immutable',
        },
      });
    }
  }

  return new NextResponse(new Uint8Array(buffer), {
    status: 200,
    headers: {
      'Content-Type': contentType,
      'Accept-Ranges': 'bytes',
      'Content-Length': String(total),
      'Cache-Control': 'public, max-age=31536000, immutable',
    },
  });
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ slug: string[] }> }
) {
  try {
    const { slug } = await context.params;
    if (!slug || slug.length === 0) {
      return new NextResponse('Not Found', { status: 404 });
    }

    const folder = (slug[0] || 'general').replace(/[^a-zA-Z0-9_-]/g, '_');
    const fileName = (slug[1] || slug[0]).replace(/[^a-zA-Z0-9_.-]/g, '_');
    const ext = path.extname(fileName).toLowerCase();
    const defaultMime = MIME_MAP[ext] || 'application/octet-stream';

    // 1. Check local public/uploads directory first
    try {
      const localPath = path.join(process.cwd(), 'public', 'uploads', folder, fileName);
      const fileBuffer = await fs.readFile(localPath);
      return buildBinaryResponse(req, fileBuffer, defaultMime);
    } catch {
      // Fallback to PostgreSQL storage
    }

    // 2. Check PostgreSQL cms_settings (single-blob or chunked asset)
    const dbKey = `upload_${folder}_${fileName}`;
    const record = await getCmsSetting<StoredAssetRecord>(dbKey);
    if (record && record.chunked && record.uploadId && record.chunkCount && record.chunkCount > 0) {
      const chunkRecords = await Promise.all(
        Array.from({ length: record.chunkCount }, (_, idx) =>
          getCmsSetting<{ base64?: string }>(`upload_chunk_${record.uploadId}_${idx}`)
        )
      );
      const buffers = chunkRecords
        .filter((r): r is { base64: string } => Boolean(r?.base64))
        .map((r) => Buffer.from(r.base64, 'base64'));
      if (buffers.length === record.chunkCount) {
        return buildBinaryResponse(req, Buffer.concat(buffers), record.mimeType || defaultMime);
      }
    }

    if (record && record.base64) {
      const buffer = Buffer.from(record.base64, 'base64');
      return buildBinaryResponse(req, buffer, record.mimeType || defaultMime);
    }

    return new NextResponse('File not found', { status: 404 });
  } catch (error) {
    console.error('Error serving uploaded file:', error);
    return new NextResponse('Internal Server Error', { status: 500 });
  }
}
