/**
 * Vercel Serverless Function: AI streaming proxy for TOP.
 *
 * Security boundary:
 * - ZHIPU_API_KEY is read only from Vercel Environment Variables.
 * - The browser calls this same-origin endpoint and never receives the key.
 * - Model, request length and output length are controlled on the server.
 *
 * Note: the in-memory IP limiter is best-effort only on serverless deployments;
 * it limits repeated calls handled by the same warm instance, not all instances.
 */

const requestLog = new Map();

function envInt(name, fallback) {
  const parsed = Number.parseInt(process.env[name] || '', 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function getClientIp(req) {
  const forwarded = String(req.headers['x-forwarded-for'] || '');
  if (forwarded) return forwarded.split(',')[0].trim();
  return req.socket?.remoteAddress || 'unknown';
}

function enforceBestEffortRateLimit(ip) {
  const maxRequests = envInt('AI_RATE_LIMIT_REQUESTS', 12);
  const windowSeconds = envInt('AI_RATE_LIMIT_WINDOW_SECONDS', 60);
  const now = Date.now();
  const boundary = now - windowSeconds * 1000;
  const prior = (requestLog.get(ip) || []).filter((time) => time >= boundary);
  if (prior.length >= maxRequests) {
    const error = new Error(`AI 请求过于频繁，请在 ${windowSeconds} 秒后重试。`);
    error.statusCode = 429;
    throw error;
  }
  prior.push(now);
  requestLog.set(ip, prior);
}

function validateMessages(messages) {
  if (!Array.isArray(messages) || messages.length < 1 || messages.length > 18) {
    throw Object.assign(new Error('消息列表不合法。'), { statusCode: 400 });
  }
  const validRoles = new Set(['system', 'user', 'assistant']);
  let totalChars = 0;
  const cleaned = messages.map((message) => {
    const role = String(message?.role || '');
    const content = String(message?.content || '');
    if (!validRoles.has(role) || !content.trim() || content.length > 16000) {
      throw Object.assign(new Error('消息内容不合法。'), { statusCode: 400 });
    }
    totalChars += content.length;
    return { role, content };
  });
  const maxChars = envInt('MAX_TOTAL_MESSAGE_CHARS', 24000);
  if (totalChars > maxChars) {
    throw Object.assign(new Error('发送给 AI 的上下文过长。'), { statusCode: 413 });
  }
  return cleaned;
}

export default async function handler(req, res) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST');
    return res.status(405).json({ detail: 'Method not allowed.' });
  }

  const apiKey = String(process.env.ZHIPU_API_KEY || '').trim();
  if (!apiKey) {
    return res.status(500).json({ detail: '服务器未配置 ZHIPU_API_KEY。' });
  }

  try {
    enforceBestEffortRateLimit(getClientIp(req));
    const body = typeof req.body === 'string' ? JSON.parse(req.body) : (req.body || {});
    const messages = validateMessages(body.messages);
    const model = String(process.env.ZHIPU_MODEL || 'glm-4-flash').trim();
    const maxOutputTokens = envInt('MAX_OUTPUT_TOKENS', 1400);
    const requestedTokens = Number.parseInt(body.max_tokens, 10) || 1100;
    const requestedTemperature = Number(body.temperature);

    const upstream = await fetch('https://open.bigmodel.cn/api/paas/v4/chat/completions', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${apiKey}`,
      },
      body: JSON.stringify({
        model,
        messages,
        stream: true,
        temperature: Number.isFinite(requestedTemperature)
          ? Math.min(Math.max(requestedTemperature, 0), 0.8)
          : 0.55,
        max_tokens: Math.min(Math.max(requestedTokens, 1), maxOutputTokens),
      }),
    });

    if (!upstream.ok || !upstream.body) {
      return res.status(502).json({ detail: 'AI 服务请求失败。' });
    }

    res.statusCode = 200;
    res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
    res.setHeader('Cache-Control', 'no-cache, no-transform');
    res.setHeader('Connection', 'keep-alive');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    if (typeof res.flushHeaders === 'function') res.flushHeaders();

    const reader = upstream.body.getReader();
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      res.write(Buffer.from(value));
    }
    res.end();
  } catch (error) {
    if (res.headersSent) {
      res.end();
      return;
    }
    const statusCode = Number.isInteger(error.statusCode) ? error.statusCode : 500;
    const detail = statusCode === 500 ? 'AI 请求处理失败。' : error.message;
    res.status(statusCode).json({ detail });
  }
}
