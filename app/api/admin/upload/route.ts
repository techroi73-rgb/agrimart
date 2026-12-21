import { NextRequest, NextResponse } from 'next/server';
import fs from 'fs/promises';
import path from 'path';
import { getCmsSetting, upsertCmsSetting } from '@/lib/db';

export const dynamic = 'force-dynamic';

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

export async function POST(req: NextRequest) {
  try {
    const formData = await req.formData();
    const rawFolder = (formData.get('folder') as string) || 'general';
    const folder = rawFolder.replace(/[^a-zA-Z0-9_-]/g, '_').toLowerCase();

    // Chunked upload mode for large PDFs, videos, and high-res assets (bypasses 4.5MB serverless body limits)
    if (formData.get('chunked') === '1') {
      const uploadId = String(formData.get('uploadId') || '').replace(/[^a-zA-Z0-9_-]/g, '');
      const chunkIndex = Number(formData.get('chunkIndex'));
      const totalChunks = Number(formData.get('totalChunks'));
      const originalName = String(formData.get('fileName') || 'document.pdf');
      const rawMime = String(formData.get('mimeType') || '');
      const chunkFile = formData.get('chunk') as File | null;

      if (!uploadId || !chunkFile || Number.isNaN(chunkIndex) || Number.isNaN(totalChunks) || totalChunks < 1) {
        return NextResponse.json({ success: false, error: 'Invalid chunked upload payload.' }, { status: 400 });
      }

      const chunkBuf = Buffer.from(await chunkFile.arrayBuffer());
      await upsertCmsSetting(`upload_chunk_${uploadId}_${chunkIndex}`, {
        base64: chunkBuf.toString('base64'),
      });

      if (chunkIndex < totalChunks - 1) {
        return NextResponse.json({
          success: true,
          partial: true,
          chunkIndex,
          totalChunks,
        });
      }

      // Final chunk received: finalize manifest and write assembled file to local disk when writable
      const ext = path.extname(originalName).toLowerCase() || '.pdf';
      const cleanBaseName = path
        .basename(originalName, ext)
        .replace(/[^a-zA-Z0-9_-]/g, '_')
        .slice(0, 40);
      const uniqueFileName = `${cleanBaseName}_${Date.now()}_${Math.random().toString(36).substring(2, 7)}${ext}`;
      const mimeType = rawMime || MIME_MAP[ext] || 'application/octet-stream';

      const dbKey = `upload_${folder}_${uniqueFileName}`;
      await upsertCmsSetting(dbKey, {
        fileName: uniqueFileName,
        mimeType,
        chunked: true,
        chunkCount: totalChunks,
        uploadId,
        updatedAt: new Date().toISOString(),
      });

      // Best-effort local disk assembly (skipped on read-only serverless filesystems)
      try {
        const chunkRecords = await Promise.all(
          Array.from({ length: totalChunks }, (_, idx) =>
            getCmsSetting<{ base64?: string }>(`upload_chunk_${uploadId}_${idx}`)
          )
        );
        const buffers = chunkRecords
          .filter((r): r is { base64: string } => Boolean(r?.base64))
          .map((r) => Buffer.from(r.base64, 'base64'));
        if (buffers.length === totalChunks) {
          const uploadBaseDir = path.join(process.cwd(), 'public', 'uploads', folder);
          await fs.mkdir(uploadBaseDir, { recursive: true });
          await fs.writeFile(path.join(uploadBaseDir, uniqueFileName), Buffer.concat(buffers));
        }
      } catch {
        // Read-only filesystem (Vercel serverless) — served directly from PostgreSQL chunks
      }

      const finalUrl = `/api/uploads/${folder}/${uniqueFileName}`;
      return NextResponse.json({
        success: true,
        url: finalUrl,
        urls: [finalUrl],
        count: 1,
      });
    }

    const files: File[] = [];
    const multiFiles = formData.getAll('files') as File[];
    const singleFile = formData.get('file') as File | null;

    if (multiFiles && multiFiles.length > 0) {
      for (const f of multiFiles) {
        if (f && typeof f === 'object' && f.name) files.push(f);
      }
    } else if (singleFile && singleFile.name) {
      files.push(singleFile);
    }

    if (files.length === 0) {
      return NextResponse.json(
        { success: false, error: 'No file uploaded. Please select an image to upload.' },
        { status: 400 }
      );
    }

    const uploadedUrls: string[] = [];

    for (const file of files) {
      const ext = path.extname(file.name).toLowerCase() || '.png';
      const cleanBaseName = path
        .basename(file.name, ext)
        .replace(/[^a-zA-Z0-9_-]/g, '_')
        .slice(0, 40);

      const uniqueFileName = `${cleanBaseName}_${Date.now()}_${Math.random().toString(36).substring(2, 7)}${ext}`;
      const mimeType = file.type || MIME_MAP[ext] || 'image/png';

      const arrayBuffer = await file.arrayBuffer();
      const buffer = Buffer.from(arrayBuffer);

      let wroteToLocalDisk = false;
      try {
        const uploadBaseDir = path.join(process.cwd(), 'public', 'uploads', folder);
        await fs.mkdir(uploadBaseDir, { recursive: true });
        const filePath = path.join(uploadBaseDir, uniqueFileName);
        await fs.writeFile(filePath, buffer);
        wroteToLocalDisk = true;
      } catch {
        // Read-only filesystem (e.g. Vercel serverless)
        wroteToLocalDisk = false;
      }

      let savedToDb = false;
      try {
        const dbKey = `upload_${folder}_${uniqueFileName}`;
        await upsertCmsSetting(dbKey, {
          fileName: uniqueFileName,
          mimeType,
          base64: buffer.toString('base64'),
          updatedAt: new Date().toISOString(),
        });
        savedToDb = true;
      } catch {
        savedToDb = false;
      }

      if (savedToDb) {
        uploadedUrls.push(`/api/uploads/${folder}/${uniqueFileName}`);
      } else if (wroteToLocalDisk) {
        uploadedUrls.push(`/uploads/${folder}/${uniqueFileName}`);
      } else {
        // Ultimate serverless fallback: self-contained Data URI
        uploadedUrls.push(`data:${mimeType};base64,${buffer.toString('base64')}`);
      }
    }

    return NextResponse.json({
      success: true,
      url: uploadedUrls[0],
      urls: uploadedUrls,
      count: uploadedUrls.length,
    });
  } catch (error: any) {
    console.error('File upload error:', error);
    return NextResponse.json(
      {
        success: false,
        error: error.message || 'Server error while saving uploaded file.',
      },
      { status: 500 }
    );
  }
}
