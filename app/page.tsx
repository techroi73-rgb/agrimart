import React from 'react';
import { getCmsSetting } from '@/lib/db';
import { DEFAULT_HOMEPAGE_CMS, HomepageCmsData } from '@/lib/cmsDefaults';
import HomePageClient from '@/components/HomePageClient';

export const dynamic = 'force-dynamic';

export default async function HomePage() {
  let initialCms: HomepageCmsData = DEFAULT_HOMEPAGE_CMS;

  try {
    const dbCms = await getCmsSetting<HomepageCmsData>('homepage');
    if (dbCms) {
      initialCms = { ...DEFAULT_HOMEPAGE_CMS, ...dbCms };
    }
  } catch {
    // Fallback cleanly to defaults if DB is unreachable
  }

  return <HomePageClient initialCms={initialCms} />;
}
