# Telegram 群组自动签到和定时发言

这是一个使用 Telegram 用户账号的本地/服务器定时工具。它可以给不同群组设置不同时间，每天自动执行签到命令，也可以按你配置的内容定时发言。

## 功能

- 固定时间执行，例如 `08:20`、`21:35`。
- 循环间隔执行，例如每 `30m` 发一次。
- 随机间隔执行，例如从 `[20, 35, 60]` 中随机选择下一次间隔。
- 固定数量随机执行，例如把 25 次随机散布到 24 小时内。
- `interval` 和 `random_interval` 支持 `chat` 写多个群，任务每次触发时轮流选择一个群发言。
- 多群轮换时，所有群共用同一套 `texts`，文本轮换和群轮换都会随着任务触发向前走。
- 循环和随机间隔可以设置首次计时基准，例如从 `02:30` 开始计时。
- 循环和随机间隔默认在 `00:30` 到 `08:30` 不发言，时间间隔仍然照常计算。
- 同一群组内固定时间发言和其他发言相隔太近时，会临时顺延 3 分钟。
- SQLite 自动迁移数据库，更新代码不会清空原有数据。

## 本地测试

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
New-Item -ItemType Directory -Force config,data
Copy-Item config.example.json config\config.json
```

生成 Telegram 会话字符串：

```powershell
python scripts/create_session.py
```

把输出的 `TG_SESSION` 填回 `.env`，然后校验配置：

```powershell
python scripts/validate_config.py
```

启动：

```powershell
$env:PYTHONPATH="src"
$env:TG_API_ID="你的 API ID"
$env:TG_API_HASH="你的 API HASH"
$env:TG_SESSION="你的 session 字符串"
$env:CONFIG_PATH="config/config.json"
$env:DB_PATH="data/autosign.sqlite3"
python -m autosign.main
```

## chat 配置

旧配置继续有效，`chat` 可以是单个群：

```json
"chat": "-1001111111111"
```

现在 `interval` 和 `random_interval` 任务也支持多个群：

```json
"chat": [
  "-1001111111111",
  "-1002222222222",
  "-1003333333333"
]
```

多群轮换只对 `interval` 和 `random_interval` 生效。`fixed` 固定时间任务不支持多个群，如果固定时间任务写多个群，配置校验会报错。

多群轮换规则：

- 每次任务触发只选择一个群发言。
- 发言成功后，下一次轮到下一个群。
- 如果静默跳过、3 分钟避让、或发送失败，群索引不会推进。
- 只有一个群时行为和旧逻辑完全一致。

例子：

```json
{
  "id": "multi_group_random_message",
  "enabled": true,
  "name": "多群随机间隔轮流发言",
  "chat": ["-1001111111111", "-1002222222222", "-1003333333333"],
  "time": {
    "type": "random_interval",
    "values": [33, 42, 58],
    "unit": "m",
    "start_at": "22:10"
  },
  "actions": [
    {
      "type": "message",
      "texts": ["文本1", "文本2", "文本3", "文本4"],
      "mode": "rotate"
    }
  ]
}
```

执行效果：

```text
第1次 -> 群1 -> 文本1
第2次 -> 群2 -> 文本2
第3次 -> 群3 -> 文本3
第4次 -> 群1 -> 文本4
第5次 -> 群2 -> 文本1
```

## time 配置

固定时间：

```json
"time": "21:35"
```

循环间隔：

```json
"time": {
  "type": "interval",
  "every": 30,
  "unit": "m"
}
```

随机间隔：

```json
"time": {
  "type": "random_interval",
  "values": [20, 35, 60],
  "unit": "m"
}
```

固定数量随机分布：

```json
"time": {
  "type": "quota_random",
  "period": "24h",
  "count": 25,
  "min_gap_minutes": 8
}
```

`quota_random` 含义：

- `period`: 一个周期长度，支持 `10m`、`1h`、`1d`，默认 `24h`。
- `count`: 一个周期内触发次数，默认 `1`。
- `min_gap_minutes`: 两次触发之间的最小间隔，默认 `8`，不能低于 `8`。
- 第一次启用某个 `id` 时，当前启动/首次调度时间会作为周期起点保存到数据库。之后这个 `id` 的周期起点固定，改配置不会重置；如果要重置，换一个新的 `id`。
- 每个周期内会生成 `count` 个随机时间点，不做等分。有些时间段可能多，有些可能少。
- 静默时段仍参与次数分配，但抽到静默时段的概率只有正常时段的 1/50。真正到点后如果仍处于静默时段，会记录为 `skipped`，计入次数但不发言。
- 周期走完后自动生成下一周期的随机时间点。

首次计时基准：

```json
"time": {
  "type": "interval",
  "every": 30,
  "unit": "m",
  "start_at": "02:30"
}
```

这表示第一次计时从 `02:30` 开始，第一次发言会安排在 `03:00`。如果今天的 `02:30` 已经过了，会使用明天的 `02:30` 作为首次基准点。

`unit` 支持：

- `s`: 秒
- `m`: 分钟
- `h`: 小时
- `d`: 天

## 静默时段

循环和随机间隔默认在 `00:30` 到 `08:30` 不发言。到点如果处于静默时段，程序会记录为 `skipped`，然后继续按照间隔配置计算下一次时间，不会补发。

全局配置：

```json
"quiet_period": {
  "enabled": true,
  "start": "00:30",
  "end": "08:30"
}
```

单个任务可以覆盖：

```json
"quiet_period": {
  "enabled": false
}
```

## 同群 3 分钟避让

默认配置：

```json
"fixed_message_gap_minutes": 3
```

规则：

- 固定时间发言到点时，如果同一个群组在前 3 分钟内已经有本程序发过言，这次固定发言会临时延后 3 分钟。
- 如果循环/随机发言在同群刚发言后的 3 分钟内到点，也会临时延后 3 分钟。
- 延后只影响当前这一次。
- 这里只统计本程序发出的 `message` 动作，不包含签到命令。

## Docker 部署

```bash
cp .env.example .env
mkdir -p config data
cp config.example.json config/config.json
docker compose up -d --build
docker compose logs -f autosign
```

如果要在 Docker 里生成 session：

```bash
docker compose run --rm autosign python scripts/create_session.py
```

## 更新时不破坏数据库

不要删除服务器上的 `data/` 目录。数据库默认位于：

```text
./data/autosign.sqlite3
```

升级时通常只需要：

```bash
git pull
docker compose up -d --build
```

程序启动时会自动执行数据库迁移。本次多群轮换新增的 `chat_state` 表也会自动创建，不需要你手动更新数据库。

## 远程 texts-service 文本库

`message` 动作现在支持从独立的 `texts-service` 获取一轮文本。旧的 `texts` 配置继续可用，不需要修改。

先在 `.env` 里配置 texts-service 的 API token：

```env
TEXTS_API_TOKEN=你的_texts-service_ADMIN_TOKEN
```

然后在任务里把 `texts` 换成 `text_source`：

```json
{
  "type": "message",
  "text_source": {
    "type": "remote_library",
    "url": "https://texts.example.com",
    "library_id": "sousuoqun_keywords",
    "count": 20,
    "token_env": "TEXTS_API_TOKEN",
    "client_id": "vps-a-account-1",
    "timeout_seconds": 10
  }
}
```

运行逻辑：

- 第一次执行时，请求 `texts-service` 的 `/api/libraries/{library_id}/lease`，拿到 `count` 条文本。
- 拿到的一轮文本会缓存在本地数据库 `text_cycle_state` 中，并按原来的 rotate 方式逐条发送。
- 一轮用完后，再请求 `texts-service` 获取下一轮。
- 如果远程服务暂时连不上，但本地已有上一轮缓存，会复用上一轮文本，避免任务直接中断。
- 如果从未成功获取过文本，远程服务又不可用，则本次 message 动作会失败并记录错误。

本次新增的 `text_cycle_state` 表会在程序启动时自动迁移创建，不需要手动更新数据库。

## 注意

- Telegram 对用户账号自动化比较敏感，不要高频发言，也不要在大量群组同一分钟集中触发。
- 私密群通常建议使用群组数字 ID。你需要先用自己的账号加入群组。
- 如果群签到没有回复，`success_keywords` 可能会导致失败；这种群可以先去掉关键词，只记录发送成功。
