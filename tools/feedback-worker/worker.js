/**
 * Colorink 官方意见反馈中转 Cloudflare Worker
 *
 * 作用：接收文档站用户的免登录反馈表单，代理调用 GitHub REST API 创建 Issue。
 * 优势：
 *   1. 保护 GitHub Token：Token 仅存留在 Worker 环境变量中，前端绝不泄露。
 *   2. 防刷机制：基于 Origin 校验、可选蜜罐/Turnstile 校验与 IP 频控（1 分钟最多 1 次）。
 *   3. 安全渲染：对标题和附加元数据做控制字符与 Markdown 反引号转义，避免格式破坏或伪造段落。
 *
 * 环境变量配置（在 Cloudflare Worker 的 Settings -> Variables 中配置）：
 *   - GITHUB_TOKEN: 带有 Issues: Write 权限的 GitHub Personal Access Token (PAT)
 *   - GITHUB_REPO: 目标仓库，例如 "yuebai777/colorink"
 *   - ALLOWED_ORIGINS: （可选）逗号分隔的允许 Origin 列表，默认 "https://yuebai777.github.io"
 *   - TURNSTILE_SECRET: （可选）配置后自动启用 Cloudflare Turnstile 人机校验
 */

const DEFAULT_ALLOWED_ORIGINS = ['https://yuebai777.github.io']
const MAX_BODY_BYTES = 16 * 1024
const UPSTREAM_TIMEOUT_MS = 10_000

const TYPE_MAP = {
  bug: { label: '🐛 遇到问题 / 崩溃', tag: 'bug' },
  feature: { label: '💡 功能建议 / 需求', tag: 'enhancement' },
  sync: { label: '🎨 绘画软件适配', tag: 'sync-integration' },
  other: { label: '💬 用户留言', tag: 'feedback' }
}

function parseAllowedOrigins(env) {
  const raw = (env && env.ALLOWED_ORIGINS) || ''
  const list = raw
    .split(',')
    .map(item => item.trim())
    .filter(Boolean)
  return list.length > 0 ? list : DEFAULT_ALLOWED_ORIGINS
}

function buildCorsHeaders(request, env) {
  const allowed = parseAllowedOrigins(env)
  const origin = request.headers.get('Origin') || ''
  const allowOrigin = allowed.includes(origin) ? origin : allowed[0]
  return {
    'Access-Control-Allow-Origin': allowOrigin,
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    Vary: 'Origin',
    'Content-Type': 'application/json; charset=utf-8'
  }
}

function neutralizeMentions(text) {
  return String(text ?? '').replace(/@([A-Za-z0-9_-]+)/g, '@\u200B$1')
}

function sanitizeInline(value, maxLen, fallback) {
  const text = neutralizeMentions(value)
    .replace(/[\r\n\t\x00-\x1f\x7f]+/g, ' ')
    .replace(/`/g, "'")
    .trim()
  if (!text) return fallback
  return text.length > maxLen ? text.slice(0, maxLen) : text
}

function fenceMarkdown(content) {
  const safe = neutralizeMentions(content)
  let maxRun = 2
  const matches = safe.match(/`+/g)
  if (matches) {
    for (const m of matches) {
      if (m.length > maxRun) maxRun = m.length
    }
  }
  const fence = '`'.repeat(Math.max(3, maxRun + 1))
  return `${fence}text\n${safe}\n${fence}`
}

function jsonResponse(payload, status, headers) {
  return new Response(JSON.stringify(payload), { status, headers })
}

async function verifyTurnstile(token, secret, remoteIp) {
  const form = new FormData()
  form.append('secret', secret)
  form.append('response', String(token || ''))
  if (remoteIp && remoteIp !== 'unknown') {
    form.append('remoteip', remoteIp)
  }
  const resp = await fetch('https://challenges.cloudflare.com/turnstile/v0/siteverify', {
    method: 'POST',
    body: form,
    signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS)
  })
  if (!resp.ok) return false
  const data = await resp.json().catch(() => ({}))
  return Boolean(data.success)
}

export default {
  async fetch(request, env, ctx) {
    const corsHeaders = buildCorsHeaders(request, env)
    const allowedOrigins = parseAllowedOrigins(env)
    const origin = request.headers.get('Origin')

    // 1. 处理 OPTIONS 跨域预检请求
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: corsHeaders })
    }

    // 2. 仅允许 POST 请求
    if (request.method !== 'POST') {
      return jsonResponse(
        { success: false, message: 'Only POST method is allowed' },
        405,
        corsHeaders
      )
    }

    // 3. 拦截未授权的浏览器 Origin
    if (origin && !allowedOrigins.includes(origin)) {
      return jsonResponse(
        { success: false, message: '不允许的来源域名' },
        403,
        corsHeaders
      )
    }

    try {
      // 4. 校验环境变量
      const githubToken = env.GITHUB_TOKEN
      const githubRepo = env.GITHUB_REPO || 'yuebai777/colorink'

      if (!githubToken) {
        return jsonResponse(
          {
            success: false,
            message: '服务暂未就绪，请稍后再试。'
          },
          500,
          corsHeaders
        )
      }

      // 5. 限制请求体大小（先于 JSON 解析与上游请求）
      const contentLength = Number(request.headers.get('content-length') || 0)
      if (Number.isFinite(contentLength) && contentLength > MAX_BODY_BYTES) {
        return jsonResponse(
          { success: false, message: '请求体过大' },
          413,
          corsHeaders
        )
      }
      const rawText = await request.text()
      if (new TextEncoder().encode(rawText).byteLength > MAX_BODY_BYTES) {
        return jsonResponse(
          { success: false, message: '请求体过大' },
          413,
          corsHeaders
        )
      }

      // 6. 解析并校验请求内容
      let body = null
      try {
        body = JSON.parse(rawText)
      } catch {
        body = null
      }
      if (!body || typeof body !== 'object' || Array.isArray(body)) {
        return jsonResponse(
          { success: false, message: '请求体必须是有效的 JSON 对象' },
          400,
          corsHeaders
        )
      }

      // 蜜罐字段：正常前端不会填写；命中时静默丢弃避免暴露检测逻辑
      if (typeof body.website === 'string' && body.website.trim().length > 0) {
        return jsonResponse({ success: true, issue_url: null, issue_number: null }, 200, corsHeaders)
      }

      if (typeof body.content !== 'string') {
        return jsonResponse(
          { success: false, message: '反馈内容必须是文本字符串' },
          400,
          corsHeaders
        )
      }

      const type = Object.prototype.hasOwnProperty.call(TYPE_MAP, body.type) ? body.type : 'other'
      const content = body.content.replace(/\r\n?/g, '\n').trim()
      const contact = sanitizeInline(body.contact, 120, '未提供')
      const pageUrl = sanitizeInline(body.url, 300, '未获取')
      const userAgent = sanitizeInline(
        body.ua || request.headers.get('user-agent'),
        240,
        '未知客户端'
      )

      if (!content || content.length < 5) {
        return jsonResponse(
          { success: false, message: '反馈内容太短（至少 5 个字）' },
          400,
          corsHeaders
        )
      }

      if (content.length > 3000) {
        return jsonResponse(
          { success: false, message: '反馈内容过长（最多 3000 字）' },
          400,
          corsHeaders
        )
      }

      // 7. IP 限流（在调用上游 Turnstile / GitHub 前立即落缓存，防并发穿透与失败刷配额）
      const clientIp = request.headers.get('cf-connecting-ip') || 'unknown'
      const cache = caches.default
      const cacheKey = new Request(`https://rate-limit.local/${encodeURIComponent(clientIp)}`)
      const cached = await cache.match(cacheKey)

      if (cached) {
        return jsonResponse(
          { success: false, message: '提交过于频繁，请稍候 1 分钟后再试。' },
          429,
          corsHeaders
        )
      }

      const rateLimitResponse = new Response('ok', {
        headers: { 'Cache-Control': 'max-age=60' }
      })
      await cache.put(cacheKey, rateLimitResponse)

      // 可选 Turnstile 人机校验（仅在 Worker 配置了 TURNSTILE_SECRET 时启用）
      if (env.TURNSTILE_SECRET) {
        const ok = await verifyTurnstile(body.turnstileToken, env.TURNSTILE_SECRET, clientIp)
        if (!ok) {
          return jsonResponse(
            { success: false, message: '人机校验未通过，请重试。' },
            403,
            corsHeaders
          )
        }
      }

      // 8. 构造 Issue 标题与安全围栏 Markdown 正文
      const typeMeta = TYPE_MAP[type] || TYPE_MAP.other
      const titleSummary = sanitizeInline(content.split('\n')[0], 32, '用户反馈')
      const issueTitle = `[画师网页反馈] ${typeMeta.label.split(' ')[1] || '意见'}: ${titleSummary}`
      const fencedContent = fenceMarkdown(content)

      const issueBody = `
### 📌 反馈分类
${typeMeta.label}

### 📝 反馈详情
${fencedContent}

---

### 👤 提交者附加信息
- **联系方式**：${contact}
- **来源页面**：\`${pageUrl}\`
- **提交时间**：${new Date().toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })} (北京时间)
- **客户端环境**：\`${userAgent}\`

> 💡 *本 Issue 由 Colorink 文档站反馈组件自动同步投递。*
`.trim()

      const labels = ['feedback']
      if (typeMeta.tag) {
        labels.push(typeMeta.tag)
      }

      // 9. 调用 GitHub REST API 创建 Issue
      const ghRes = await fetch(`https://api.github.com/repos/${githubRepo}/issues`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${githubToken}`,
          Accept: 'application/vnd.github+json',
          'User-Agent': 'Colorink-Feedback-Worker',
          'X-GitHub-Api-Version': '2022-11-28'
        },
        body: JSON.stringify({
          title: issueTitle,
          body: issueBody,
          labels
        }),
        signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS)
      })

      const ghData = await ghRes.json().catch(() => ({}))

      if (!ghRes.ok) {
        console.error('GitHub API Error:', ghRes.status, ghData)
        return jsonResponse(
          { success: false, message: '提交失败，请稍后重试。' },
          502,
          corsHeaders
        )
      }

      // 10. 成功返回
      return jsonResponse(
        {
          success: true,
          issue_url: ghData.html_url,
          issue_number: ghData.number
        },
        200,
        corsHeaders
      )
    } catch (err) {
      console.error('Feedback Worker Error:', err)
      return jsonResponse(
        { success: false, message: '内部处理错误，请稍后重试。' },
        500,
        corsHeaders
      )
    }
  }
}
