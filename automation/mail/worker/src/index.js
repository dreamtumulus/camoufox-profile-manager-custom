// 赵露思上号系统 — 邮箱 Worker
//
// 一个 Worker 干两件事：
//   1) email()  Cloudflare Email Routing 的 catch-all 把信丢进来 → 解析 → 写 D1
//   2) fetch()  HTTP API，契约和面板引擎的 mailbox.py 完全一致：
//        GET  /api/v1/mailbox/<email>/latest?wait=N      最新一封；没有 = 404 {"error":"no message"}
//        GET  /api/v1/mailbox/<email>/messages?limit=N   列表（要 X-API-Key）
//        GET  /api/v1/messages/<id>                      单封（要 X-API-Key）
//        GET  /api/v1/mailbox/latest?email=...           兼容旧接口写法
//        GET  /api/v1/health                             健康检查（免鉴权）
//        POST /api/v1/ingest                             外部投递（X-Ingest-Key）
//
// 鉴权规则和面板一致：带 wait 参数的请求免鉴权（面板就是这么用的），其余要 X-API-Key。
// API Key / Ingest Key 都是 wrangler secret / API 写入的 secret_text，不在代码里。

import PostalMime from "postal-mime";

const MAX_BODY = 200 * 1024;          // 正文最多留 200KB
const MAX_WAIT = 50;                  // wait 上限（秒），和面板 MAX_WAIT 一致
const POLL_MS = 1000;                 // 长轮询间隔
const DEFAULT_RETENTION_DAYS = 14;

const json = (data, status = 200, extra = {}) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...extra },
  });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function clip(text) {
  const value = typeof text === "string" ? text : "";
  return value.length > MAX_BODY ? value.slice(0, MAX_BODY) : value;
}

function stripHtml(html) {
  return String(html || "")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/(p|div|tr|h[1-6]|li)>/gi, "\n")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&quot;/gi, '"')
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function decodeEntities(text) {
  return String(text || "")
    .replace(/&#x([0-9a-f]+);/gi, (_, hex) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_, num) => String.fromCodePoint(parseInt(num, 10)))
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'");
}

/** 邮件里所有 http(s) 链接，去掉结尾标点和重复项，长链接优先保留原样。 */
function extractLinks(text) {
  const found = String(text || "").match(/https?:\/\/[^\s<>"'()\]]+/g) || [];
  const seen = new Set();
  const links = [];
  for (const raw of found) {
    const link = decodeEntities(raw).replace(/[.,;:!?]+$/, "");
    if (link.length < 12 || seen.has(link)) continue;
    seen.add(link);
    links.push(link);
    if (links.length >= 60) break;
  }
  return links;
}

/** 6 位数字验证码（Claude 的登录码），过滤明显的年份/金额噪声交给调用方判断。 */
function extractCodes(text) {
  const found = String(text || "").match(/(?<!\d)\d{6}(?!\d)/g) || [];
  return [...new Set(found)].slice(0, 10);
}

function normalizeRecipients(message) {
  const header = message.headers.get("x-original-to") || "";
  const list = [message.to, ...header.split(",")].map((value) => (value || "").trim().toLowerCase());
  return [...new Set(list.filter((value) => value.includes("@")))];
}

async function store(env, mail) {
  const now = Date.now();
  await env.DB.prepare(
    `INSERT INTO messages(
       id, received_at, received_ts, recipient, recipients, envelope_from, from_addr, subject, date,
       message_id, text_body, html_body, links, codes, snippet, raw_size
     ) VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15,?16)
     ON CONFLICT(id) DO NOTHING`
  )
    .bind(
      mail.id,
      new Date(now).toISOString(),
      now,
      mail.recipient,
      JSON.stringify(mail.recipients),
      mail.envelope_from || null,
      mail.from_addr || null,
      mail.subject || null,
      mail.date || null,
      mail.message_id || null,
      clip(mail.text),
      clip(mail.html),
      JSON.stringify(mail.links || []),
      JSON.stringify(mail.codes || []),
      (mail.text || stripHtml(mail.html || "")).slice(0, 500),
      mail.raw_size || 0
    )
    .run();
}

async function prune(env) {
  const days = Math.max(1, parseInt(env.RETENTION_DAYS || DEFAULT_RETENTION_DAYS, 10) || DEFAULT_RETENTION_DAYS);
  const cutoff = Date.now() - days * 86400_000;
  try {
    await env.DB.prepare("DELETE FROM messages WHERE received_ts < ?1").bind(cutoff).run();
  } catch (error) {
    console.log("prune failed", String(error));
  }
}

function rowToMail(row) {
  if (!row) return null;
  const text = row.text_body || "";
  const html = row.html_body || "";
  return {
    ok: true,
    id: row.id,
    message_id: row.message_id || "",
    received_at: row.received_at,
    received_ts: row.received_ts,
    recipient: row.recipient,
    to: row.recipient,
    from: row.from_addr || row.envelope_from || "",
    subject: row.subject || "",
    date: row.date || row.received_at,
    body: { text, html },
    text,
    html,
    links: safeJson(row.links, []),
    codes: safeJson(row.codes, []),
    snippet: row.snippet || "",
    raw_size: row.raw_size || 0,
  };
}

function safeJson(value, fallback) {
  try {
    const parsed = JSON.parse(value || "");
    return Array.isArray(parsed) ? parsed : fallback;
  } catch {
    return fallback;
  }
}

async function latest(env, email, match) {
  let sql = "SELECT * FROM messages WHERE recipient = ?1";
  const params = [email];
  if (match) {
    sql += " AND (subject LIKE ?2 OR text_body LIKE ?2 OR html_body LIKE ?2)";
    params.push(`%${match}%`);
  }
  sql += " ORDER BY received_ts DESC LIMIT 1";
  return env.DB.prepare(sql).bind(...params).first();
}

export default {
  async email(message, env, ctx) {
    let raw = null;
    try {
      raw = await new Response(message.raw).arrayBuffer();
    } catch (error) {
      console.log("read raw failed", String(error));
    }
    let parsed = {};
    if (raw) {
      try {
        parsed = (await PostalMime.parse(raw)) || {};
      } catch (error) {
        console.log("parse failed", String(error));
      }
    }
    const recipients = normalizeRecipients(message);
    if (!recipients.length) return;
    const html = typeof parsed.html === "string" ? parsed.html : "";
    const text = typeof parsed.text === "string" ? parsed.text : stripHtml(html);
    const subject = parsed.subject || message.headers.get("subject") || "";
    const from = parsed.from
      ? parsed.from.name
        ? `${parsed.from.name} <${parsed.from.address}>`
        : parsed.from.address
      : message.from;
    const mail = {
      id: crypto.randomUUID(),
      recipient: recipients[0],
      recipients,
      envelope_from: message.from || "",
      from_addr: from || "",
      subject,
      date: parsed.date || message.headers.get("date") || new Date().toUTCString(),
      message_id: message.headers.get("message-id") || "",
      text,
      html,
      links: extractLinks(`${text}\n${html}`),
      codes: extractCodes(`${subject}\n${text}\n${stripHtml(html)}`),
      raw_size: raw ? raw.byteLength : 0,
    };
    try {
      await store(env, mail);
      ctx.waitUntil(prune(env));
    } catch (error) {
      console.log("store failed", String(error));
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/{2,}/g, "/").replace(/\/$/, "");
    const key = request.headers.get("X-API-Key") || "";
    const wait = Math.min(MAX_WAIT, Math.max(0, parseInt(url.searchParams.get("wait") || "0", 10) || 0));
    const hasWait = url.searchParams.has("wait");
    const authorized = !env.API_KEY || key === env.API_KEY;

    if (path === "/api/v1/health") {
      const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM messages").first();
      return json({ ok: true, messages: row ? row.n : 0, now: new Date().toISOString() });
    }

    if (request.method === "POST" && path === "/api/v1/ingest") {
      const token = request.headers.get("X-Ingest-Key") || "";
      if (!env.INGEST_KEY || token !== env.INGEST_KEY) return json({ error: "unauthorized" }, 401);
      let body = {};
      try {
        body = await request.json();
      } catch {
        return json({ error: "bad json" }, 400);
      }
      const recipients = (Array.isArray(body.to) ? body.to : [body.to])
        .map((value) => String(value || "").trim().toLowerCase())
        .filter((value) => value.includes("@"));
      if (!recipients.length) return json({ error: "no recipient" }, 400);
      const text = String(body.text || stripHtml(body.html || ""));
      const mail = {
        id: body.id || crypto.randomUUID(),
        recipient: recipients[0],
        recipients,
        envelope_from: body.from || "",
        from_addr: body.from || "",
        subject: body.subject || "",
        date: body.date || new Date().toUTCString(),
        message_id: body.message_id || "",
        text,
        html: String(body.html || ""),
        links: extractLinks(`${text}\n${body.html || ""}`),
        codes: extractCodes(`${body.subject || ""}\n${text}`),
        raw_size: Number(body.raw_size || 0),
      };
      await store(env, mail);
      return json({ ok: true, id: mail.id, recipient: mail.recipient });
    }

    let match = url.searchParams.get("match") || "";

    const mailbox = path.match(/^\/api\/v1\/mailbox\/(.+)\/(latest|messages)$/);
    let email = "";
    let view = "";
    if (mailbox) {
      email = decodeURIComponent(mailbox[1]).trim().toLowerCase();
      view = mailbox[2];
    } else if (path === "/api/v1/mailbox/latest" || path === "/api/v1/mailbox/messages") {
      email = (url.searchParams.get("email") || "").trim().toLowerCase();
      view = path.endsWith("latest") ? "latest" : "messages";
    } else {
      const one = path.match(/^\/api\/v1\/messages\/([0-9a-fA-F-]{36})$/);
      if (one) {
        if (!authorized) return json({ error: "unauthorized" }, 401);
        const row = await env.DB.prepare("SELECT * FROM messages WHERE id = ?1").bind(one[1]).first();
        if (!row) return json({ error: "not found" }, 404);
        return json(rowToMail(row));
      }
      return json({ error: "not found" }, 404);
    }

    if (!email || !email.includes("@")) return json({ error: "bad email" }, 400);

    if (view === "latest") {
      if (!authorized && !hasWait) return json({ error: "unauthorized" }, 401);
      const deadline = Date.now() + wait * 1000;
      for (;;) {
        const row = await latest(env, email, match);
        if (row) return json(rowToMail(row), 200, { "X-Mail-Count": "1" });
        if (Date.now() >= deadline) break;
        await sleep(Math.min(POLL_MS, Math.max(200, deadline - Date.now())));
      }
      return json({ error: "no message" }, 404);
    }

    if (!authorized) return json({ error: "unauthorized" }, 401);
    const limit = Math.min(200, Math.max(1, parseInt(url.searchParams.get("limit") || "50", 10) || 50));
    let sql = "SELECT * FROM messages WHERE recipient = ?1";
    const params = [email];
    if (match) {
      sql += " AND (subject LIKE ?2 OR text_body LIKE ?2 OR html_body LIKE ?2)";
      params.push(`%${match}%`);
    }
    sql += " ORDER BY received_ts DESC LIMIT ?" + (params.length + 1);
    params.push(limit);
    const { results } = await env.DB.prepare(sql).bind(...params).all();
    return json({ ok: true, email, count: results ? results.length : 0, messages: (results || []).map(rowToMail) });
  },
};
