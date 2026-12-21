/** @type {import('next').NextConfig} */
const allowedHosts = process.env.ALLOWED_HOSTS
  ? process.env.ALLOWED_HOSTS.split(',').map((h) => h.trim()).filter(Boolean)
  : ['*'];

const nextConfig = {
  compress: true,
  poweredByHeader: false,
  allowedDevOrigins: allowedHosts,
  images: {
    unoptimized: true,
    qualities: [75, 90, 100],
  },
  experimental: {
    staleTimes: {
      dynamic: 60,
      static: 300,
    },
    serverActions: {
      bodySizeLimit: '50mb',
      allowedOrigins: allowedHosts,
    },
  },
};

module.exports = nextConfig;
