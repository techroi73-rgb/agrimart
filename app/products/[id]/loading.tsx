import React from 'react';

export default function ProductDetailLoading() {
  return (
    <div className="w-full min-h-[70vh] bg-[#f8fafc] py-8">
      <div className="fixed top-0 left-0 right-0 h-[3px] z-[80] bg-emerald-100 overflow-hidden">
        <div className="h-full w-2/3 bg-[#0d9749] animate-pulse" />
      </div>
      <div className="agri-container">
        <div className="bg-white rounded-xl border border-gray-200 p-6 grid grid-cols-1 lg:grid-cols-2 gap-8">
          <div className="aspect-square bg-gray-100 rounded-xl animate-pulse" />
          <div className="space-y-4 py-4">
            <div className="h-4 w-32 bg-emerald-100 rounded animate-pulse" />
            <div className="h-8 w-3/4 bg-gray-200 rounded animate-pulse" />
            <div className="h-6 w-40 bg-gray-200 rounded animate-pulse" />
            <div className="h-20 w-full bg-gray-100 rounded-lg animate-pulse" />
            <div className="h-12 w-full bg-emerald-200 rounded-xl animate-pulse" />
          </div>
        </div>
      </div>
    </div>
  );
}
