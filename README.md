# Telegram 群组自动签到和定时发言

这是一个使用 Telegram 用户账号的本地/服务器定时工具。它可以给不同群组设置不同时间，每天自动执行签到命令，也可以按你配置的内容定时发言。

## 功能

- 每个群组可以设置固定时间，例如 `08:20`、`21:35`。
- 支持循环间隔，例如每 `30m` 发一次。
- 支持随机间隔，例如从 `[20, 35, 60]` 里随机选择分钟数作为下一次间隔。
- 循环和随机间隔默认在 `00:30` 到 `08:30` 不发言，时间间隔仍然照常计算。
- 同一群组内固定时间发言和其他发言相隔太近时，会临时顺延 3 分钟。
- 支持同一个任务里先签到再发言。
- 发言内容支持固定、轮换、随机三种模式。
- 使用 SQLite 保存执行记录、轮换状态、下一次运行时间和同群发言记录。
- 数据库有迁移表，后续更新代码不会删除原有数据。
- Docker 部署时 `./data` 挂载为数据卷，升级镜像不会覆盖数据库和会话数据。

## 本地测试

1. 安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

2. 复制配置：

```powershell
Copy-Item .env.example .env
New-Item -ItemType Directory -Force config,data
Copy-Item config.example.json config\config.json
```

3. 编辑 `.env`，填入 `TG_API_ID` 和 `TG_API_HASH`。

4. 生成 Telegram 会话字符串：

```powershell
python scripts/create_session.py
```

把输出的 `TG_SESSION` 填回 `.env`。这个字符串等同于登录态，不要泄露。

5. 编辑 `config/config.json`，设置群组、时间、签到命令和发言内容。

可以先校验配置：

```powershell
python scripts/validate_config.py
```

6. 启动：

```powershell
$env:PYTHONPATH="src"
$env:TG_API_ID="你的 API ID"
$env:TG_API_HASH="你的 API HASH"
$env:TG_SESSION="你的 session 字符串"
$env:CONFIG_PATH="config/config.json"
$env:DB_PATH="data/autosign.sqlite3"
python -m autosign.main
```

## time 配置说明

`time` 支持三种写法。

### 1. 固定时间

每天在指定时间执行一次：

```json
"time": "21:35"
```

也可以写成对象形式：

```json
"time": {
  "type": "fixed",
  "at": "21:35"
}
```

固定时间发言不受 `quiet_period` 限制。

### 2. 循环间隔

比如每 30 分钟执行一次：

```json
"time": {
  "type": "interval",
  "every": 30,
  "unit": "m"
}
```

首次启动时不会立刻执行，而是先安排到 `30m` 后执行。每次到点后，无论发送、跳过还是顺延，都会按规则继续计算。

### 3. 随机间隔

比如每次从 20、35、60 分钟里随机选一个作为下一次间隔：

```json
"time": {
  "type": "random_interval",
  "values": [20, 35, 60],
  "unit": "m"
}
```

`values` 必须是全数字列表，不能写字符串。

### 单位

`unit` 支持：

- `s`: 秒
- `m`: 分钟
- `h`: 小时
- `d`: 天

## 静默时段

循环发言和随机间隔发言默认在 `00:30` 到 `08:30` 不发言。到点如果处于静默时段，程序会记录为 `skipped`，然后继续按照你的间隔配置计算下一次时间，不会等到 `08:30` 补发。

全局配置：

```json
"quiet_period": {
  "enabled": true,
  "start": "00:30",
  "end": "08:30"
}
```

单个任务可以覆盖全局配置：

```json
"quiet_period": {
  "enabled": true,
  "start": "01:00",
  "end": "09:00"
}
```

如果某个循环/随机任务不想限制静默时段：

```json
"quiet_period": {
  "enabled": false
}
```

静默时段支持跨天，例如 `23:30` 到 `07:00`。

## 同群 3 分钟避让

默认配置：

```json
"fixed_message_gap_minutes": 3
```

规则：

- 固定时间发言到点时，如果同一个群组在前 3 分钟内已经有本程序发过言，这次固定发言会临时延后 3 分钟。
- 如果循环/随机发言刚好在固定发言之后 3 分钟内到点，也会临时延后 3 分钟。
- 这个延后只影响当前群组、当前这一次；第二天固定时间仍然按原配置执行。
- 这里统计的是本程序发出的 `message` 动作，不包含签到命令。

如果你不想启用避让，可以设置：

```json
"fixed_message_gap_minutes": 0
```

## 完整配置例子

固定时间发言：

```json
{
  "id": "group_b_evening_say",
  "enabled": true,
  "name": "群B晚间发言",
  "chat": "-1001234567890",
  "time": "21:35",
  "actions": [
    {
      "type": "message",
      "texts": ["今天也来打个卡。", "晚上好，冒个泡。"],
      "mode": "rotate"
    }
  ]
}
```

循环发言：

```json
{
  "id": "group_c_loop_message",
  "enabled": true,
  "name": "群C每30分钟发言",
  "chat": "https://t.me/example_group",
  "time": {
    "type": "interval",
    "every": 30,
    "unit": "m"
  },
  "actions": [
    {
      "type": "message",
      "texts": ["定时冒泡。", "保持活跃。"],
      "mode": "rotate"
    }
  ]
}
```

随机间隔发言：

```json
{
  "id": "group_d_random_message",
  "enabled": true,
  "name": "群D随机间隔发言",
  "chat": "-1009876543210",
  "time": {
    "type": "random_interval",
    "values": [20, 35, 60],
    "unit": "m"
  },
  "actions": [
    {
      "type": "message",
      "texts": ["随机时间发一条。", "这条是随机间隔触发的。"],
      "mode": "random"
    }
  ]
}
```

## 字段说明

- `id`: 你自己定义的任务编号，必须唯一。
- `chat`: 群组用户名、公开链接、或群组数字 ID，例如 `-1001234567890`。
- `time`: 执行时间，可以是固定时间、循环间隔、随机间隔。
- `quiet_period`: 循环/随机任务的禁止发言时间段。
- `actions`: 按顺序执行的动作。
- `checkin.text`: 发送到群里的签到文本，例如 `/sign`、`签到`、`/qd`。
- `checkin.success_keywords`: 如果配置了关键词，必须在群回复中命中才算成功。
- `message.texts`: 你要发言的内容列表。
- `message.mode`: `fixed` 使用第一条，`rotate` 每次轮换，`random` 随机。

## Docker 部署

1. 准备文件：

```bash
cp .env.example .env
mkdir -p config data
cp config.example.json config/config.json
```

2. 编辑 `.env` 和 `config/config.json`。

3. 构建并运行：


```bash
docker compose run --rm autosign python scripts/create_session.py
```

```bash
docker compose up -d --build
```

4. 查看日志：

```bash
docker compose logs -f autosign
```

## 更新时不破坏数据库

不要删除服务器上的 `data/` 目录。`docker-compose.yml` 已经把本机 `./data` 挂载到容器 `/app/data`，数据库文件默认是：

```text
./data/autosign.sqlite3
```

升级时通常只需要：

```bash
git pull
docker compose up -d --build
```

程序启动时会执行数据库迁移。新增表或字段会通过迁移追加，不会重建或清空已有数据库。

本次新增的同群避让记录会写入 `chat_message_events` 表，循环/随机间隔的下一次运行时间仍写入 `schedule_state` 表。

## 注意

- Telegram 对用户账号自动化比较敏感，不要高频发言，也不要在大量群组同一分钟集中触发。
- 私密群通常建议使用群组数字 ID。你需要先用自己的账号加入群组。
- 如果群签到没有回复，`success_keywords` 可能会导致失败；这种群可以先去掉关键词，只记录发送成功。
- 群组里的签到回复如果不是机器人私聊式的直接回复，可能被群内其他消息干扰。遇到这种群，建议把签到和发言时间设在人少的时候，并适当缩短 `wait_seconds`。
