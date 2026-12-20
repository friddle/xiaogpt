# NAS private deployment

This fork can run directly in a Python 3.12 virtual environment. Keep the
checkout and private data in separate directories. The private directory must
be mode `0700`; `config.json`, `secrets.json`, and `.mi.token` must be mode
`0600`. The launcher sets umask `077` before Xiaomi token creation.

Install the project dependencies in a virtual environment. The optional
`lingua-language-detector` package can be omitted for a Chinese-only speaker;
`detect_language` then defaults to Chinese. The admin and speaker processes
share the same virtual environment and private directory.

`config.json` is a standard XiaoGPT config mapping. Set `hardware`, `mi_did`,
Xiaomi `account` and `password`, `model: "deepseek:deepseek-chat"`, `api_key`,
`auto_conversation: true`, `stream: true`, `tts: "minimax"`, and MiniMax
`tts_options` with `api_key`, `model`, and `voice`. The default continuous
conversation can still be stopped with the configured end phrase.

`secrets.json` supplies the launcher with these keys:

| Key | Purpose |
| --- | --- |
| `admin_password` | Private console Basic password, at least 16 characters by default |
| `admin_user` | Private console Basic username, defaults to `admin` |
| `admin_allow_short_password` | Set to `true` to explicitly allow passwords of at least 8 characters |
| `deepseek_api_key` | DeepSeek key for console SSE test |
| `admin_host`, `admin_port` | NAS Tailscale address and private console port |
| `speaker_host`, `speaker_port` | NAS LAN address and audio serving port |

The deployment can store extra private fields in `secrets.json`; the launcher
ignores them. It never prints the configuration values.

From the checkout, start each process separately:

```sh
/path/to/venv/bin/python deploy/nas.py admin --private-root /path/to/private
/path/to/venv/bin/python deploy/nas.py speaker --private-root /path/to/private
```

The console listens only on the NAS Tailscale address. Its URL is
`http://<NAS_TAILSCALE_IP>:<admin_port>/`. The speaker audio server listens on
the NAS LAN address so the physical XiaoAI speaker can fetch generated MP3
files. The conversation log and heartbeat remain in the private directory.

The speaker uses XiaoAI's built-in speech recognition and polls Xiaomi's Mina
conversation history. It is not an official XiaoAI custom skill. A new Xiaomi
login may need phone or email verification. If several speakers share the same
hardware model, verify which device's conversation history the Xiaomi API
returns before enabling automatic replies.
