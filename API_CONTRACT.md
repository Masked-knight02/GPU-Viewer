# GPU Viewer — HTTP API & Static Resource Contract

**Version:** `1.0.0`  
**Default Base URL:** `http://127.0.0.1:8765`  
**Host / Port Overrides:** CLI `--host <addr> --port <port> --config <path>`, or environment variables `HOST` and `PORT`.  
**Security Binding:** Defaults strictly to `127.0.0.1` (localhost-only).

---

## 1. Content Types & Standard Envelopes

- All `/api/*` responses include:
  - `Content-Type: application/json; charset=utf-8`
  - `Cache-Control: no-store`
- All `/api/*` success responses have `"ok": true`.
- All `/api/*` errors (and blocked/missing static requests) return the standard JSON error envelope:

```json
{
  "ok": false,
  "error": {
    "code": "<ERROR_CODE>",
    "message": "<Human-readable description>"
  }
}
```

### Error Codes

| HTTP Status | Error Code | Meaning |
|---|---|---|
| `400` | `INVALID_JSON` | Missing body, invalid UTF-8/JSON, or non-object JSON payload |
| `400` | `VALIDATION_ERROR` | Field type, format, range, or required-field validation failure |
| `400` | `INVALID_SSH_COMMAND` | Unparseable or incomplete SSH command in `/api/parse-ssh` |
| `400` | `INVALID_PATH` | Request path contains null bytes (`\x00` / `%00`) |
| `403` | `FORBIDDEN` | Path traversal (`..`, `%2e%2e`, `\`, `%5c`) or protected file access (`servers.json`, `.py`, `.git`, launchers, etc.) |
| `404` | `NOT_FOUND` | Unknown endpoint, unknown `server_id`, or missing static file |
| `405` | `METHOD_NOT_ALLOWED` | HTTP method not supported for the matched route |
| `500` | `INTERNAL_ERROR` | Unexpected internal server error |

---

## 2. Static Asset Routes & Security Policy

Only `GET` is allowed on static routes (other methods return `405 METHOD_NOT_ALLOWED`).

| URL Path | Target File | Content-Type |
|---|---|---|
| `/` / `/index.html` / `/web/index.html` | `web/index.html` | `text/html; charset=utf-8` |
| `/style.css` / `/web/style.css` | `web/style.css` | `text/css; charset=utf-8` |
| `/app.js` / `/web/app.js` | `web/app.js` | `application/javascript; charset=utf-8` |
| `/fonts/<file>` / `/web/fonts/<file>` | `web/fonts/<file>` | `font/woff2` (`.woff2`), `font/woff` (`.woff`), `font/ttf` (`.ttf`) |
| `/头像.jpg` or `/%E5%A4%B4%E5%83%8F.jpg` | `头像.jpg` | `image/jpeg` |

### Static Security Rules
- Paths containing `..`, `%2e%2e`, `\`, `%5c` return `403 FORBIDDEN`.
- Paths containing `\x00` / `%00` return `400 INVALID_PATH`.
- Dotfiles/dotdirs (`/.git/...`, `/.gitignore`, `/.agents/...`) and sensitive/source files (`servers.json`, `servers.example.json`, `requirements.txt`, `API_CONTRACT.md`, `项目说明文档.md`, `*.py`, `*.bat`, `*.command`, `*.json`, `*.md`) return `403 FORBIDDEN`.
- Missing `web/` or missing static files return `404 NOT_FOUND` (JSON error envelope), never `500`.

---

## 3. Data Models

### `ServerPublic`
Returned by `/api/servers` endpoints. **Never** exposes plaintext `password` or `key_passphrase` over HTTP; instead exposes boolean indicators `has_password` and `has_key_passphrase`.

```json
{
  "id": "srv_a1b2c3d4e5",
  "name": "AutoDL RTX 4090",
  "group": "☁️ AutoDL",
  "host": "connect.bjb1.seetacloud.com",
  "port": 38123,
  "username": "root",
  "auth_type": "password",
  "has_password": true,
  "key_path": "",
  "has_key_passphrase": false,
  "ssh_command": "ssh -p 38123 root@connect.bjb1.seetacloud.com"
}
```

### `Settings`
Persisted in `servers.json` under `"settings"`.

| Field | Type | Default | Constraints |
|---|---|---|---|
| `idle_vram_percent` | `number` | `10` | `0 <= val <= 100` (booleans rejected) |
| `idle_util_percent` | `number` | `10` | `0 <= val <= 100` (booleans rejected) |
| `high_temp_c` | `number` | `80` | `0 <= val <= 150` (booleans rejected) |
| `busy_threshold_percent` | `number` | `80` | `0 <= val <= 100` (booleans rejected) |
| `refresh_interval_sec` | `integer` | `10` | `0 <= val <= 3600` (`0` = manual refresh; booleans rejected) |
| `notify_on_idle` | `boolean` | `false` | strict `bool` |
| `sound_on_idle` | `boolean` | `false` | strict `bool` |

### `servers.json` Local Storage
Stored in plaintext in the workspace root (or `--config` path) so users can inspect or edit it in a text editor. Tolerates UTF-8 BOM (`utf-8-sig`) and recovers safely from empty or corrupted JSON.

---

## 4. REST Endpoints

### 4.1 `GET /api/health`
Health check and server count.

**Response `200 OK`:**
```json
{
  "ok": true,
  "status": "healthy",
  "version": "1.0.0",
  "server_count": 2
}
```

### 4.2 `GET /api/servers`
List all configured servers (public projection without secrets).

**Response `200 OK`:**
```json
{
  "ok": true,
  "servers": [ /* ServerPublic[] */ ]
}
```

### 4.3 `POST /api/servers`
Create a new server entry and persist plaintext credentials to `servers.json`.

**Request Body:**
```json
{
  "name": "AutoDL RTX 4090",
  "group": "☁️ AutoDL",
  "host": "connect.bjb1.seetacloud.com",
  "port": 38123,
  "username": "root",
  "auth_type": "password",
  "password": "my_plaintext_password",
  "key_path": "",
  "key_passphrase": ""
}
```

**Validation Rules:**
- `name`: required non-empty string
- `host`: required non-empty string without whitespace
- `username`: required non-empty string without whitespace
- `port`: integer `1..65535` (default `22`; booleans rejected)
- `group`: optional string (default `"默认分组"`)
- `auth_type`: `"password"` (default) or `"key"`
- `password`: optional string (default `""`)
- `key_path`: string; **required non-empty** when `auth_type == "key"`
- `key_passphrase`: optional string (default `""`)

**Response `201 Created`:**
```json
{
  "ok": true,
  "server": { /* ServerPublic */ }
}
```

### 4.4 `PUT /api/servers/<id>`
Partially or fully update an existing server and invalidate its pooled SSH connection.

**Secret Preservation Rule:**
- If `"password"` is omitted, `null`, or `""`, the existing plaintext password in `servers.json` is preserved.
- If `"password"` is a non-empty string, it replaces the stored password.
- The exact same rule applies to `"key_passphrase"`.

**Response `200 OK`:**
```json
{
  "ok": true,
  "server": { /* ServerPublic */ }
}
```

**Errors:** `404 NOT_FOUND` if `<id>` does not exist; `400 VALIDATION_ERROR` on invalid fields.

### 4.5 `DELETE /api/servers/<id>`
Delete a server from `servers.json` and close/evict its pooled SSH connection.

**Response `200 OK`:**
```json
{
  "ok": true,
  "deleted_id": "srv_a1b2c3d4e5"
}
```

**Errors:** `404 NOT_FOUND` if `<id>` does not exist.

### 4.6 `POST /api/parse-ssh`
Parse a pasted SSH command (including AutoDL formats such as `ssh -p 38123 root@connect.bjb1.seetacloud.com`, `-p38123`, `-l user`, `user@host:port`, omitted `-p` defaulting to `22`, quotes, and line continuations).

**Request Body:**
```json
{
  "command": "ssh -p 38123 root@connect.bjb1.seetacloud.com"
}
```

**Response `200 OK`:**
```json
{
  "ok": true,
  "parsed": {
    "host": "connect.bjb1.seetacloud.com",
    "port": 38123,
    "username": "root",
    "ssh_command": "ssh -p 38123 root@connect.bjb1.seetacloud.com"
  }
}
```

**Errors:** `400 INVALID_SSH_COMMAND` if command cannot be parsed.

### 4.7 `POST /api/servers/test`
Perform a one-off SSH connectivity & `nvidia-smi` check (does not pollute the persistent SSH pool).

**Request Body (Option A — by saved server ID, optionally overlaid with edited form fields):**
```json
{
  "id": "srv_a1b2c3d4e5"
}
```

**Request Body (Option B — inline unsaved server config):**
```json
{
  "host": "connect.bjb1.seetacloud.com",
  "port": 38123,
  "username": "root",
  "auth_type": "password",
  "password": "secret",
  "key_path": "",
  "key_passphrase": ""
}
```

**Response `200 OK` (both reachable and unreachable hosts return `200` with `online` boolean):**
```json
{
  "ok": true,
  "result": {
    "online": true,
    "latency_ms": 142,
    "error": null,
    "gpu_count": 2
  }
}
```

### 4.8 `GET /api/settings`
Fetch current monitoring & UI threshold settings.

**Response `200 OK`:**
```json
{
  "ok": true,
  "settings": {
    "idle_vram_percent": 10,
    "idle_util_percent": 10,
    "high_temp_c": 80,
    "busy_threshold_percent": 80,
    "refresh_interval_sec": 10,
    "notify_on_idle": false,
    "sound_on_idle": false
  }
}
```

### 4.9 `PUT /api/settings`
Partially or fully update settings and persist atomically to `servers.json`.

**Request Body:** Any subset of `Settings` fields.  
**Response `200 OK`:** Same envelope as `GET /api/settings`.  
**Errors:** `400 VALIDATION_ERROR` if any field has an invalid type or is out of bounds.

### 4.10 `GET /api/status`
Concurrently poll all configured servers (or a single server via optional `?server_id=<id>`) and return live GPU, process, and host metrics plus cluster summary.

#### GPU Status Classification Rules (`status` / `status_label`)
Evaluated in strict precedence order:
1. `temperature_gpu >= high_temp_c` -> `"hot"` (`"🌡️ 温度偏高"`)
2. `memory_percent < idle_vram_percent` AND (`utilization_gpu is null` OR `utilization_gpu < idle_util_percent`) -> `"idle"` (`"💤 空闲可抢"`)
3. `memory_percent >= busy_threshold_percent` OR `utilization_gpu >= busy_threshold_percent` -> `"busy"` (`"🔥 火力全开"`)
4. Otherwise -> `"light"` (`"⚡ 轻度使用"`)

#### Summary Counts & `cluster_mood` Precedence
- `idle_gpus`: count of GPUs with `status == "idle"`
- `busy_gpus`: count of GPUs with `status != "idle"` (`idle_gpus + busy_gpus == total_gpus`)
- `high_temp_gpus`: count of GPUs with `status == "hot"`
- `cluster_mood` precedence:
  1. `total_servers == 0` or `online_servers == 0` -> `"all_offline"`
  2. `high_temp_gpus > 0` -> `"high_temp"`
  3. `idle_gpus > 0` -> `"idle_available"`
  4. Otherwise -> `"training"`

**Response `200 OK`:**
```json
{
  "ok": true,
  "timestamp": "2026-11-29T18:00:00Z",
  "settings": {
    "idle_vram_percent": 10,
    "idle_util_percent": 10,
    "high_temp_c": 80,
    "busy_threshold_percent": 80,
    "refresh_interval_sec": 10,
    "notify_on_idle": false,
    "sound_on_idle": false
  },
  "summary": {
    "total_servers": 2,
    "online_servers": 1,
    "offline_servers": 1,
    "total_gpus": 1,
    "idle_gpus": 1,
    "busy_gpus": 0,
    "high_temp_gpus": 0,
    "cluster_mood": "idle_available"
  },
  "servers": [
    {
      "id": "srv_a1b2c3d4e5",
      "name": "AutoDL RTX 4090",
      "group": "☁️ AutoDL",
      "host": "connect.bjb1.seetacloud.com",
      "port": 38123,
      "username": "root",
      "ssh_command": "ssh -p 38123 root@connect.bjb1.seetacloud.com",
      "online": true,
      "latency_ms": 84,
      "error": null,
      "idle_gpus": 1,
      "total_gpus": 1,
      "host_metrics": {
        "cpu_percent": 12.5,
        "memory_used_mb": 16384,
        "memory_total_mb": 65536,
        "memory_percent": 25.0,
        "disks": [
          {
            "mount": "/",
            "free_gb": 42.5,
            "total_gb": 100.0,
            "used_percent": 57.5
          }
        ]
      },
      "gpus": [
        {
          "index": 0,
          "uuid": "GPU-12345678-1234-1234-1234-1234567890ab",
          "name": "NVIDIA GeForce RTX 4090",
          "memory_used_mb": 120,
          "memory_total_mb": 24564,
          "memory_percent": 0.5,
          "utilization_gpu": 0,
          "temperature_gpu": 38,
          "power_draw_w": 24.5,
          "power_limit_w": 450,
          "status": "idle",
          "status_label": "💤 空闲可抢",
          "processes": []
        }
      ]
    },
    {
      "id": "srv_offline1",
      "name": "Lab A100",
      "group": "🏫 老师服务器",
      "host": "192.168.1.100",
      "port": 22,
      "username": "researcher",
      "ssh_command": "ssh researcher@192.168.1.100",
      "online": false,
      "latency_ms": null,
      "error": "SSH 连接或命令执行超时",
      "idle_gpus": 0,
      "total_gpus": 0,
      "host_metrics": null,
      "gpus": []
    }
  ]
}
```
