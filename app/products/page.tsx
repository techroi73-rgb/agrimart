import React from 'react';
import { getAllProducts, getAllCategories } from '@/lib/db';
import productsData from '@/data/import/products.json';
import categoriesData from '@/data/import/categories.json';
import ProductsCatalogueClient from '@/components/ProductsCatalogueClient';
import { Product } from '@/types';

export const dynamic = 'force-dynamic';

export default async function ProductsPage({
  searchParams,
}: {
  searchParams?: Promise<{ category?: string; brand?: string; search?: string; sub?: string }>;
}) {
  const resolvedParams = searchParams ? await searchParams : {};
  let initialProducts: Product[] = productsData as unknown as Product[];
  let initialCategories: any[] = categoriesData;

  try {
    const [dbProducts, dbCategories] = await Promise.all([
      getAllProducts(),
      getAllCategories(),
    ]);
    if (Array.isArray(dbProducts) && dbProducts.length > 0) {
      initialProducts = dbProducts;
    }
    if (Array.isArray(dbCategories) && dbCategories.length > 0) {
      initialCategories = dbCategories;
    }
  } catch {
    // Fallback to static seed JSON if DB is unreachable
  }

  // Slim down catalogue payload (strips heavy specs/brochures/videos/accessories not needed on list cards)
  // Cuts /products SSR/RSC transfer size by ~4x for much faster page redirects
  const slimProducts: Product[] = initialProducts.map((p) => ({
    id: p.id,
    name: p.name,
    slug: p.slug,
    riplCode: p.riplCode,
    brand: p.brand,
    category: p.category,
    subcategory: p.subcategory || '',
    mrp: p.mrp,
    sellingPrice: p.sellingPrice,
    discountPercentage: p.discountPercentage,
    currency: p.currency,
    taxInclusive: p.taxInclusive,
    stockQuantity: p.stockQuantity,
    availability: p.availability,
    thumbnailImage: p.thumbnailImage,
    images: Array.isArray(p.images) ? p.images.slice(0, 2) : [],
    description: p.description ? p.description.slice(0, 180) : '',
    specifications: {},
    brochures: [],
    videos: [],
    accessories: [],
    spareParts: [],
  }));

  return (
    <ProductsCatalogueClient
      initialProducts={slimProducts}
      initialCategories={initialCategories}
      initialCategory={resolvedParams.category || ''}
      initialBrand={resolvedParams.brand || ''}
      initialSearch={resolvedParams.search || ''}
      initialSubcategory={resolvedParams.sub || ''}
    />
  );
}
