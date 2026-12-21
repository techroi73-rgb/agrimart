import React from 'react';

export default function ProductsLoading() {
  return (
    <div className="w-full min-h-[70vh] bg-[#f8fafc] py-8">
      <div className="fixed top-0 left-0 right-0 h-[3px] z-[80] bg-emerald-100 overflow-hidden">
        <div className="h-full w-2/3 bg-[#0d9749] animate-pulse" />
      </div>
      <div className="agri-container">
        <div className="h-6 w-48 bg-gray-200 rounded animate-pulse mb-6" />
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-5">
          {Array.from({ length: 8 }).map((_, i) => (
            <div key={i} className="bg-white rounded-xl border border-gray-200 p-4 space-y-3">
              <div className="aspect-square bg-gray-100 rounded-lg animate-pulse" />
              <div className="h-3 w-24 bg-gray-200 rounded animate-pulse" />
              <div className="h-4 w-full bg-gray-200 rounded animate-pulse" />
              <div className="h-9 w-full bg-emerald-100 rounded-lg animate-pulse" />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
