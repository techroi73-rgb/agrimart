import React from 'react';

export default function Loading() {
  return (
    <div className="w-full min-h-[60vh] flex flex-col items-center justify-center bg-white">
      <div className="fixed top-0 left-0 right-0 h-[3px] z-[80] bg-emerald-100 overflow-hidden">
        <div className="h-full w-1/2 bg-[#0d9749] animate-pulse" />
      </div>
      <div className="flex flex-col items-center gap-3">
        <div className="w-9 h-9 rounded-full border-3 border-emerald-200 border-t-[#0d9749] animate-spin" />
        <p className="text-xs font-semibold text-gray-500">Loading Agrimart...</p>
      </div>
    </div>
  );
}
