import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'
import { defineConfig, loadEnv, type Plugin } from 'vite'

// SPA 假 200 修复（MVP6 Stage 1）：
// - 未知路径不再被 spa fallback 接住回 index.html 200——404 白名单中间件在
//   configureServer 里（默认先于 vite 内部中间件执行，必须在它之前才能拦住 spa fallback）；
// - /llms.txt、/robots.txt、/sitemap.xml 代理到后端，开发时所见即真实产物；
// - index.html 的 __SITE_URL__ 占位符从 VITE_SITE_URL 注入，禁止硬编码域名。

const SITE_URL_FALLBACK = 'http://localhost:5173'
const BACKEND_FALLBACK = 'http://localhost:8000'

// 发现文件：代理到后端真实内容（有扩展名，勿被当成前端路由 404）
const DISCOVERY_FILES = ['/llms.txt', '/robots.txt', '/sitemap.xml']

// 后端 API 文档产物：dev 下同样代理到后端。若不代理，/openapi.json 会被
// isViteInternal 的扩展名正则放行 → vite 找不到文件 → spa fallback 回 HTML
// 假 200（ax webmcp-audit 2026-12-15 发现）；代理后开发时所见即 prod 真实产物。
const BACKEND_DOCS_FILES = ['/openapi.json']

// SPA 前端路由白名单（与 src/app/main.py 的 _is_frontend_route 同口径）
function isFrontendRoute(path: string): boolean {
  return (
    path === '/' ||
    path === '/login' ||
    path.startsWith('/login/') ||
    path === '/kb' ||
    path.startsWith('/kb/') ||
    path === '/developer' ||
    path.startsWith('/developer/')
  )
}

// vite 内部资源与真实资产：带扩展名的请求（favicon.svg、字体、js/css）、
// /@vite（HMR client）、/@fs、/@id、/node_modules、/src（源码模块）。
// 白名单漏掉 /@vite、/node_modules 会把 dev server 打挂。
function isViteInternal(path: string): boolean {
  return (
    path.startsWith('/@vite') ||
    path.startsWith('/@fs') ||
    path.startsWith('/@id') ||
    path.startsWith('/node_modules') ||
    path.startsWith('/src') ||
    path.startsWith('/__') ||
    /\.[A-Za-z0-9]+$/.test(path)
  )
}

// index.html 单一配置源注入：__SITE_URL__ → VITE_SITE_URL。
// order: 'pre'——必须先于 vite 内置 devHtmlHook 的 URL 重写：替换后是
// http:// 开头的绝对 URL 才会被判定为外部链接跳过重写；若在重写后替换，
// 相对形态的占位符已被加了前导 /（canonical 会变成 /http://...）。
function siteUrlPlugin(siteUrl: string): Plugin {
  return {
    name: 'inject-site-url',
    transformIndexHtml: {
      order: 'pre',
      handler(html) {
        return html.split('__SITE_URL__').join(siteUrl)
      },
    },
  }
}

// spa fallback 守卫：未知路径直接 404。configureServer 是插件 hook
// （写进 server 配置对象会被 vite 静默忽略），且默认先于 vite 内部中间件
// 注册，才能抢在 htmlFallbackMiddleware 之前拦住 spa fallback。
function spaGuardPlugin(): Plugin {
  return {
    name: 'spa-fallback-guard',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = (req.url ?? '/').split('?')[0].split('#')[0]
        if (
          isFrontendRoute(path) ||
          DISCOVERY_FILES.includes(path) ||
          BACKEND_DOCS_FILES.includes(path) ||
          isViteInternal(path)
        ) {
          next()
          return
        }
        // 未知路径（如 /foo-bar）直接 404，不让 spa fallback 回 HTML 200
        res.statusCode = 404
        res.setHeader('Content-Type', 'text/plain; charset=utf-8')
        res.end('Not Found')
      })
    },
  }
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // env 目录 = vite 根目录（src/web，.env / .env.example 所在处）
  const env = loadEnv(mode, fileURLToPath(new URL('.', import.meta.url)), '')
  const siteUrl = env.VITE_SITE_URL || SITE_URL_FALLBACK
  const backend = env.VITE_API_BASE_URL || BACKEND_FALLBACK

  return {
    plugins: [vue(), siteUrlPlugin(siteUrl), spaGuardPlugin()],
    server: {
      proxy: {
        '/llms.txt': { target: backend, changeOrigin: true },
        '/robots.txt': { target: backend, changeOrigin: true },
        '/sitemap.xml': { target: backend, changeOrigin: true },
        '/openapi.json': { target: backend, changeOrigin: true },
      },
    },
  }
})
