# TOP — Vercel 安全公网部署版本

## 结构

- `index.html`：前端页面；保留 AI 推荐候选景点、用户勾选、再生成最优路径的流程。
- `api/ai/chat/stream.js`：Vercel 云端函数；安全代理智谱流式请求。
- `.env.example`：环境变量模板，不含真实 Key。

## 安全边界

- 浏览器不持有 `ZHIPU_API_KEY`，也不直接调用智谱 API。
- 真实 Key 只应配置在 Vercel 的 Environment Variables 中。
- `AI_RATE_LIMIT_*` 在 Serverless 中仅是单个热实例上的基础防护；公开大规模使用前应增加用户登录、每用户配额或外部持久化限流。

## Vercel 环境变量

在 Vercel 项目后台添加：

```
ZHIPU_API_KEY=你的新智谱API_Key
ZHIPU_MODEL=glm-4-flash
AI_RATE_LIMIT_REQUESTS=12
AI_RATE_LIMIT_WINDOW_SECONDS=60
MAX_TOTAL_MESSAGE_CHARS=24000
MAX_OUTPUT_TOKENS=1400
```

## 部署

将本目录内容提交到 GitHub 仓库根目录，然后从 Vercel 导入该仓库部署。部署后网页与 `/api/ai/chat/stream` 位于同一个域名下。
