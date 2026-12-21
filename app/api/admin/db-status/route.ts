import { NextResponse } from 'next/server';
import { getDbStatus } from '@/lib/db';

export const dynamic = 'force-dynamic';

const NO_CACHE_HEADERS = {
  'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0',
};

export async function GET() {
  try {
    const status = await getDbStatus();
    return NextResponse.json({ success: true, ...status }, { headers: NO_CACHE_HEADERS });
  } catch (err: any) {
    console.error('PostgreSQL health check failed:', err);
    return NextResponse.json(
      {
        success: false,
        connected: false,
        error: err.message,
      },
      { status: 500, headers: NO_CACHE_HEADERS }
    );
  }
}
