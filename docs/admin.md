# XiaoGPT 私有后台

后台是独立的 aiohttp 进程，运行 `python -m xiaogpt.admin`。默认监听
`127.0.0.1:8767`，页面位于 `/`。在 NAS 上直接运行时，将监听地址设为 NAS 的
Tailscale IP。部署到 Docker 时，把容器监听地址设为 `0.0.0.0`，仅将宿主机端口
发布到 NAS 的 Tailscale 地址。浏览器第一次打开会弹出 HTTP Basic 登录框。

## 配置

所有密钥只放在 NAS 的私有环境变量或挂载的配置文件，不要提交到 Git。
`XIAOGPT_CONFIG` 可以指向 YAML 或 JSON 文件。

| 环境变量 | 用途 |
| --- | --- |
| `XIAOGPT_ADMIN_PASSWORD` | **必填**，至少 16 字符；缺少时后台拒绝启动 |
| `XIAOGPT_ADMIN_USER` | 登录用户名，默认 `admin` |
| `XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD` | 设为 `1` 时允许至少 8 字符的密码；仅在私有网络且明确需要时使用 |
| `XIAOGPT_ADMIN_HOST` | 监听地址，默认 `127.0.0.1` |
| `XIAOGPT_ADMIN_PORT` | 监听端口，默认 `8767` |
| `XIAOGPT_CONFIG` | XiaoGPT 私有配置文件，默认 `/config/config.yaml` |
| `DEEPSEEK_API_KEY` | 网页对话测试的 Key；也支持 `REPUBLIC_DEEPSEEK_API_KEY` 或 DeepSeek 模型配置文件里的 `api_key` |
| `DEEPSEEK_MODEL` | 网页对话模型；默认取配置文件的 `deepseek:` 模型，否则为 `deepseek-chat` |
| `MINIMAX_API_KEY` | 用于状态展示是否已配置；音箱进程也可从自己的 TTS 配置读取 |
| `XIAOGPT_CONVERSATION_LOG` | 音箱和网页共用的私有 JSONL 日志，默认 `/config/conversations.jsonl` |
| `XIAOGPT_SPEAKER_STATUS_FILE` | 可选音箱进程心跳，默认 `/config/speaker-status.json` |

配置文件中的 `tts_options.api_key` 也会被识别为 MiniMax 已配置。当前 MiniMax
直连 T2A v2 使用 Bearer Key，无需 Group ID。状态接口只返回布尔值，不返回 Key、
账号、密码、Cookie 或 Token。

NAS 上的 Python 环境启动示例（占位值应从 NAS 私有配置读取，不要写入 Git）：

```sh
cd /volume6/docker/xiaogpt
XIAOGPT_ADMIN_PASSWORD='<私有强密码>' \
DEEPSEEK_API_KEY='<私有 DeepSeek Key>' \
XIAOGPT_ADMIN_HOST='<NAS_TAILSCALE_IP>' \
XIAOGPT_ADMIN_PORT=8767 \
.venv/bin/python -m xiaogpt.admin
```

容器示例（将占位值保存在 NAS 的私有 `.env` 或 Compose secrets 中）：

```yaml
services:
  admin:
    image: xiaogpt-private:latest
    entrypoint: ["pdm", "run", "python", "-m", "xiaogpt.admin"]
    env_file: /volume6/docker/xiaogpt-private/.env
    environment:
      XIAOGPT_ADMIN_HOST: 0.0.0.0
      XIAOGPT_CONFIG: /config/config.yaml
    volumes:
      - /volume6/docker/xiaogpt-private/config:/config
    ports:
      - "<NAS_TAILSCALE_IP>:8767:8767"
    restart: unless-stopped
```

## 页面与接口

- `/`：状态、配置存在与否、最近 20 条对话、网页文字测试。
- `/api/status`：状态和进程内 CSRF token。后台重启后 token 会变化。
- `/api/recent`：最近对话的白名单字段。
- `POST /api/chat`：DeepSeek 流式 SSE，事件为 `delta`、`done`、`error`。网页保留本进程内最近 10 轮上下文，重启后开始新会话。

所有路由都要求 Basic 登录。写入请求还要求 `X-CSRF-Token`，并检查浏览器的
`Origin` 与 `Sec-Fetch-Site`。页面使用同源 CSP；聊天内容用 `textContent` 呈现。
对话文件以 `0600` 权限保存在 NAS 挂载目录中，日志不输出问答或凭据。

网页测试只调用 DeepSeek，音箱语音链路由独立 XiaoGPT 进程运行。音箱识别使用
小爱自带 ASR。MiniMax 合成由音箱进程执行，因此网页测试成功不代表音箱授权、
音箱播放或 MiniMax 已可用。

音箱进程可写一份心跳 JSON：`{"timestamp": <当前 Unix 秒>}`。后台在 90 秒内
收到心跳会显示“运行中”，超时显示“心跳已过期”，没有心跳显示“状态未知”。
