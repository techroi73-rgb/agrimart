import nodemailer, { type SendMailOptions as NodemailerSendMailOptions } from 'nodemailer';
import crypto from 'crypto';
import fs from 'fs/promises';
import path from 'path';
import { getCmsSetting, type EnquiryRecord, type PartnerApplicationRecord } from '@/lib/db';

const DEFAULT_SMTP_HOST = 'ns1.sslsecure.co.in';
const DEFAULT_SMTP_USER = 'info@agrimart.in';
const DEFAULT_ENQUIRY_TO = 'info@agrimart.in';
const DEFAULT_ENQUIRY_CC = '';

export interface SmtpConfig {
  host: string;
  port: number;
  secure: boolean;
  user: string;
  pass: string;
  toEmail: string;
  ccEmail: string;
  fromName: string;
}

export function getSmtpConfig(): SmtpConfig {
  const host = (process.env.SMTP_HOST || DEFAULT_SMTP_HOST).trim();
  const port = Number(process.env.SMTP_PORT || 465);
  const secure = process.env.SMTP_SECURE ? process.env.SMTP_SECURE === 'true' : port === 465;
  const user = (process.env.SMTP_USER || DEFAULT_SMTP_USER).trim();
  const pass = (process.env.SMTP_PASS || 'yNNEVac@gS+4MQYdAC').trim();
  const toEmail = (process.env.ENQUIRY_TO_EMAIL || DEFAULT_ENQUIRY_TO).trim();
  const ccEmail = (process.env.ENQUIRY_CC_EMAIL || DEFAULT_ENQUIRY_CC).trim();
  const fromName = (process.env.SMTP_FROM_NAME || 'Agrimart Website').trim();

  return { host, port, secure, user, pass, toEmail, ccEmail, fromName };
}

function createTransporter(cfg: SmtpConfig, overridePort?: number) {
  const port = overridePort ?? cfg.port;
  const secure = overridePort ? overridePort === 465 : cfg.secure;

  return nodemailer.createTransport({
    name: 'agrimart.in',
    host: cfg.host,
    port,
    secure,
    requireTLS: !secure,
    auth: {
      user: cfg.user,
      pass: cfg.pass,
    },
    tls: {
      servername: cfg.host,
      minVersion: 'TLSv1.2',
      rejectUnauthorized: true,
    },
    connectionTimeout: 15000,
    greetingTimeout: 15000,
    socketTimeout: 20000,
  });
}

function escapeHtml(val?: string | number | null): string {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function isValidEmail(email?: string): boolean {
  if (!email) return false;
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim());
}

export interface SendMailOptions {
  to: string;
  cc?: string;
  replyTo?: string;
  subject: string;
  text: string;
  html: string;
  entityRefId?: string;
  attachments?: NodemailerSendMailOptions['attachments'];
}

export async function sendSmtpMail(options: SendMailOptions): Promise<{
  success: boolean;
  messageId?: string;
  portUsed?: number;
  accepted?: string[];
  rejected?: string[];
  error?: string;
}> {
  const cfg = getSmtpConfig();
  const domain = cfg.user.includes('@') ? cfg.user.split('@')[1] : 'agrimart.in';
  const generatedMessageId = `<${crypto.randomUUID()}@${domain}>`;

  const mailPayload: NodemailerSendMailOptions = {
    from: `"${cfg.fromName}" <${cfg.user}>`,
    sender: cfg.user,
    to: options.to,
    ...(options.cc && options.cc.toLowerCase() !== options.to.toLowerCase() ? { cc: options.cc } : {}),
    ...(options.replyTo && isValidEmail(options.replyTo) ? { replyTo: options.replyTo.trim() } : {}),
    subject: options.subject,
    text: options.text,
    html: options.html,
    messageId: generatedMessageId,
    ...(options.attachments && options.attachments.length > 0 ? { attachments: options.attachments } : {}),
    headers: {
      'X-Auto-Response-Suppress': 'OOF, AutoReply',
      ...(options.entityRefId ? { 'X-Entity-Ref-ID': options.entityRefId } : {}),
    },
  };

  // Try configured port first (465 SSL), then fallback to 587 STARTTLS if connection fails
  const portsToTry = cfg.port === 465 ? [465, 587] : [cfg.port, 465];
  let lastError: any = null;

  for (const port of portsToTry) {
    try {
      const transporter = createTransporter(cfg, port);
      const info = await transporter.sendMail(mailPayload);
      const accepted = (info.accepted || []).map(String);
      const rejected = (info.rejected || []).map(String);

      // If primary recipient was rejected (e.g. ask@agrimart.in not yet created on server),
      // ensure CC / fallback mailbox (info@agrimart.in) still receives a clean direct delivery
      if (rejected.length > 0 && accepted.length === 0 && options.cc && options.cc.toLowerCase() !== options.to.toLowerCase()) {
        console.warn(`[SMTP] Primary recipient rejected (${rejected.join(', ')}). Retrying direct delivery to ${options.cc}...`);
        const fallbackInfo = await transporter.sendMail({
          ...mailPayload,
          to: options.cc,
          cc: undefined,
          messageId: `<${crypto.randomUUID()}@${domain}>`,
        });
        const fbAccepted = (fallbackInfo.accepted || []).map(String);
        const fbRejected = (fallbackInfo.rejected || []).map(String);
        return {
          success: fbAccepted.length > 0,
          messageId: fallbackInfo.messageId || generatedMessageId,
          portUsed: port,
          accepted: fbAccepted,
          rejected: [...rejected, ...fbRejected],
          error: `Primary recipient rejected (${rejected.join(', ')}); delivered directly to ${fbAccepted.join(', ')}`,
        };
      }

      if (rejected.length > 0) {
        console.warn(`[SMTP] Partial delivery on ${cfg.host}:${port} — accepted: ${accepted.join(', ')} | rejected: ${rejected.join(', ')}`);
      }
      return {
        success: accepted.length > 0,
        messageId: info.messageId || generatedMessageId,
        portUsed: port,
        accepted,
        rejected,
        ...(rejected.length > 0 ? { error: `Rejected recipients: ${rejected.join(', ')}` } : {}),
      };
    } catch (err: any) {
      lastError = err;
      console.error(`[SMTP] Failed on ${cfg.host}:${port}:`, err?.message || err);
    }
  }

  return {
    success: false,
    error: lastError?.message || 'SMTP send failed',
  };
}

function buildRowsHtml(rows: Array<[string, string | number | undefined | null]>): string {
  return rows
    .filter(([, v]) => v !== undefined && v !== null && String(v).trim() !== '')
    .map(
      ([label, value]) => `
      <tr>
        <td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;width:36%;font-weight:600;color:#374151;background:#f9fafb;font-size:13px;">${escapeHtml(label)}</td>
        <td style="padding:10px 14px;border-bottom:1px solid #e5e7eb;color:#111827;font-size:13px;">${escapeHtml(value)}</td>
      </tr>`
    )
    .join('');
}

function buildRowsText(rows: Array<[string, string | number | undefined | null]>): string {
  return rows
    .filter(([, v]) => v !== undefined && v !== null && String(v).trim() !== '')
    .map(([label, value]) => `${label}: ${String(value).trim()}`)
    .join('\n');
}

function wrapEmailLayout(title: string, subtitle: string, bodyHtml: string, refId: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${escapeHtml(title)}</title>
</head>
<body style="margin:0;padding:0;background-color:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#111827;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f3f4f6;padding:24px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="620" cellspacing="0" cellpadding="0" style="max-width:620px;width:100%;background-color:#ffffff;border:1px solid #e5e7eb;border-radius:8px;overflow:hidden;">
          <tr>
            <td style="background-color:#0d9749;padding:20px 24px;color:#ffffff;">
              <div style="font-size:18px;font-weight:700;letter-spacing:0.3px;">AGRIMART</div>
              <div style="font-size:13px;color:#dcfce7;margin-top:4px;">${escapeHtml(subtitle)}</div>
            </td>
          </tr>
          <tr>
            <td style="padding:24px;">
              <h2 style="margin:0 0 14px 0;font-size:17px;color:#111827;">${escapeHtml(title)}</h2>
              ${bodyHtml}
            </td>
          </tr>
          <tr>
            <td style="background-color:#f9fafb;border-top:1px solid #e5e7eb;padding:14px 24px;font-size:12px;color:#6b7280;">
              <div><strong>Reference ID:</strong> ${escapeHtml(refId)}</div>
              <div style="margin-top:4px;">Sent automatically from the official Agrimart website (Ratnagiri Impex Pvt. Ltd.).</div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>`;
}

async function resolveEmailAttachment(
  attachmentUrl?: string,
  attachmentName?: string
): Promise<NodemailerSendMailOptions['attachments']> {
  const url = (attachmentUrl || '').trim();
  if (!url) return undefined;

  try {
    // 1. Data URI attachment
    if (url.startsWith('data:')) {
      const m = url.match(/^data:([^;]+);base64,(.+)$/);
      if (m) {
        return [
          {
            filename: attachmentName || 'enquiry-document',
            content: Buffer.from(m[2], 'base64'),
            contentType: m[1],
          },
        ];
      }
      return undefined;
    }

    // 2. Uploaded file under /api/uploads/<folder>/<fileName> or /uploads/<folder>/<fileName>
    const uploadMatch = url.match(/^\/(?:api\/)?uploads\/([^/]+)\/([^/?#]+)$/);
    if (uploadMatch) {
      const folder = uploadMatch[1].replace(/[^a-zA-Z0-9_-]/g, '_');
      const fileName = uploadMatch[2].replace(/[^a-zA-Z0-9_.-]/g, '_');
      const displayName = attachmentName || fileName;

      // Try local disk first
      try {
        const localPath = path.join(process.cwd(), 'public', 'uploads', folder, fileName);
        const content = await fs.readFile(localPath);
        return [{ filename: displayName, content }];
      } catch {
        // Fallback to PostgreSQL cms_settings stored asset
      }

      const dbKey = `upload_${folder}_${fileName}`;
      const record = await getCmsSetting<{ mimeType?: string; base64?: string; fileName?: string }>(dbKey);
      if (record?.base64) {
        return [
          {
            filename: displayName,
            content: Buffer.from(record.base64, 'base64'),
            contentType: record.mimeType || 'application/octet-stream',
          },
        ];
      }
    }
  } catch (err) {
    console.warn('[SMTP] Unable to load attachment buffer:', err);
  }
  return undefined;
}

export async function sendEnquiryNotificationEmail(enquiry: EnquiryRecord) {
  const cfg = getSmtpConfig();
  const attachments = await resolveEmailAttachment(enquiry.attachmentUrl, enquiry.attachmentName);
  const publicBase = (process.env.NEXT_PUBLIC_SITE_URL || 'https://agrimart.in').replace(/\/$/, '');
  const absoluteDocLink =
    enquiry.attachmentUrl && enquiry.attachmentUrl.startsWith('/')
      ? `${publicBase}${enquiry.attachmentUrl}`
      : enquiry.attachmentUrl || '';

  const rows: Array<[string, string | number | undefined | null]> = [
    ['Enquiry Type', enquiry.type],
    ['Subject', enquiry.subject],
    ['Customer Name', enquiry.name],
    ['Mobile Number', enquiry.mobile],
    ['WhatsApp Number', enquiry.whatsappNo],
    ['Email Address', enquiry.email],
    ['Customer Category', enquiry.userType],
    ['GST Number', enquiry.gstNumber],
    ['Product Name', enquiry.productName],
    ['RIPL Code', enquiry.riplCode],
    ['Brand', enquiry.brand],
    ['Quantity', enquiry.productName ? enquiry.quantity : undefined],
    ['Land Size', enquiry.landSize],
    ['Crop Name', enquiry.cropName],
    ['City / Town', [enquiry.city, enquiry.townTaluk].filter(Boolean).join(', ')],
    ['State / Pincode', [enquiry.state, enquiry.pincode].filter(Boolean).join(' - ')],
    ['Address', enquiry.address],
    ['Message / Requirements', enquiry.message],
    ['Attached Document', enquiry.attachmentName || (enquiry.attachmentUrl ? 'Uploaded Document' : undefined)],
    ['Document Link', absoluteDocLink && !absoluteDocLink.startsWith('data:') ? absoluteDocLink : undefined],
    ['Submitted On', enquiry.date],
  ];

  const subject = `New Website Enquiry: ${enquiry.subject || enquiry.type} - ${enquiry.name}`;
  const tableHtml = `<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;border:1px solid #e5e7eb;border-radius:6px;overflow:hidden;">${buildRowsHtml(rows)}</table>`;
  const html = wrapEmailLayout('New Website Enquiry Received', 'Customer Enquiry Notification', tableHtml, enquiry.id);
  const text = `New Website Enquiry Received\n\n${buildRowsText(rows)}\n\nReference ID: ${enquiry.id}\nSent from Agrimart Official Website (Ratnagiri Impex Pvt. Ltd.)`;

  return sendSmtpMail({
    to: cfg.toEmail,
    cc: cfg.ccEmail,
    replyTo: enquiry.email,
    subject,
    text,
    html,
    entityRefId: enquiry.id,
    attachments,
  });
}

export async function sendPartnerApplicationNotificationEmail(app: PartnerApplicationRecord) {
  const cfg = getSmtpConfig();
  const rows: Array<[string, string | number | undefined | null]> = [
    ['Application ID', app.id],
    ['Applicant Name', app.fullName],
    ['Company / Firm Name', app.companyName],
    ['Business Type', app.businessType],
    ['Phone Number', app.phone],
    ['WhatsApp Number', app.whatsapp],
    ['Email Address', app.email],
    ['City / State', `${app.city}, ${app.state}`],
    ['Pincode', app.pincode],
    ['Address', app.address],
    ['Years in Business', app.yearsInBusiness],
    ['GSTIN', app.gstin],
    ['PAN', app.pan],
    ['Categories of Interest', Array.isArray(app.categoriesOfInterest) ? app.categoriesOfInterest.join(', ') : ''],
    ['Existing Brands Handled', app.existingBrands],
    ['Additional Message', app.message],
  ];

  const subject = `New Dealer Application (${app.id}): ${app.companyName} - ${app.city}`;
  const tableHtml = `<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse;border:1px solid #e5e7eb;border-radius:6px;overflow:hidden;">${buildRowsHtml(rows)}</table>`;
  const html = wrapEmailLayout('New Dealership / Partner Application', 'B2B Partner Program Notification', tableHtml, app.id);
  const text = `New Dealership / Partner Application\n\n${buildRowsText(rows)}\n\nApplication ID: ${app.id}\nSent from Agrimart Official Website (Ratnagiri Impex Pvt. Ltd.)`;

  return sendSmtpMail({
    to: cfg.toEmail,
    cc: cfg.ccEmail,
    replyTo: app.email,
    subject,
    text,
    html,
    entityRefId: app.id,
  });
}
