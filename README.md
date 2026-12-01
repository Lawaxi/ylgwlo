# YLG48 Wife Lottery - AstrBot 插件

一个QQ群随机抽奖机插件，支持多群部署、许愿系统、排名统计等功能。

## 🚀 快速开始

### 1. 安装依赖
```bash
pip install -r requirements.txt
```

### 2. 启动 AstrBot
```bash
astrbot run
```

### 3. 配置插件
打开 AstrBot 管理面板（http://localhost:6099），找到 YLG48 Wife Lottery 插件，配置以下必需项：

| 配置项 | 说明 | 示例 |
|--------|------|------|
| target_group | 目标群号（逗号分隔多个） | 764687233 |
| db_host | 数据库地址 | localhost |
| db_port | 数据库端口 | 3306 |
| db_user | 数据库用户 | root |
| db_password | 数据库密码 | password |
| db_name | 数据库名 | lottery |

保存并重启插件。

## 📋 使用指令

默认指令（可在配置中修改）：

| 指令 | 功能 |
|------|------|
| 来个老婆 | 随机抽取一个成员 |
| 换个老婆 | 更换老婆（2小时冷却） |
| 我的老婆 | 查询个人统计数据 |
| 许愿 [名字] | 许愿特定成员 |
| 排名 | 查看群内排名 |

## ⚙️ 核心配置

### 指令配置
```
lottery: 来个老婆,换个老婆      （抽奖指令，逗号分隔）
data: 我的老婆                  （数据查询指令）
wish: 许愿                      （许愿指令）
rank: 排名                      （排名指令）
```

### 功能配置
```
bring_threshold: 80             （"带走"所需的最低情愫值）
anti_recall_qq: 123456,789012   （防撤回监控的QQ号，逗号分隔）
reset_time: 08:00                （每日重置时间，24小时制 HH:MM）
reset_timezone: Asia/Shanghai    （重置所用时区，留空则用服务器本地时区）
```

### 消息文本配置

所有提示消息都可在配置中修改：

- `firstCoinMsg` - 每日第一提示
- `lotteryOut` - 抽奖输出格式
- `dataOut` - 数据查询输出格式
- `dataVoidOut` - 无老婆提示
- `senseQueenMsg` - 情愫王信息格式
- `wishSuccess` - 许愿成功提示
- `errorMsg` - 错误提示
- 等等...（详见 _conf_schema.json）

## 🪙 抽奖次数与兑换 WebUI

- 金币支持一位小数；`users.entries` 为抽奖次数。免费次数冷却中时，若有抽奖次数则直接消耗 1 次抽奖。
- 私聊机器人发送 `兑换`（配置项 `redeem`）获取带 token 的兑换链接：
  - 从群里发起的临时私聊：直接使用该群账号；没有账号回复「无账号」
  - 直接私聊：按 QQ 号查找账号，只有 1 个直接发链接，多个则回复序号选择
- 页面显示 UID、金币、抽奖次数；可用 20 金币（`entry_cost`）兑换 1 次抽奖次数；
  下方为卡牌（每条抽奖记录一张），情愫 ≥ `bring_threshold` 为橙色外框，否则灰色；
  可多选兑换金币（每张 情愫/10 金币），兑换后卡牌标记为已兑换（`lottery_records.redeemed`），不再在 WebUI 与「我的老婆」中显示。
- token 仅存于内存，机器人不重启则一直有效。
- 配置：`web_enable`（默认开启）、`web_host`（0.0.0.0）、`web_port`（5052）、`web_root`（链接前缀，如 `http://1.2.3.4:5052`）。
- 数据库升级自动完成：`users.coins` 改为 DECIMAL(12,1)，新增 `users.entries`、`lottery_records.redeemed`。

## 💎 功能说明

### 情愫值系统
每次抽奖随机获得 0-100% 的情愫值，根据值给出推荐：
- 100%+ → 原地结婚
- 89-99% → 最佳拍档
- 79-89% → 带回家吧
- 69-79% → 约会去吧
- 19-69% → 再努努力
- 19%以下 → 下辈子吧

### 许愿系统
- 发送 `许愿 成员名` 开始许愿
- 有 10 次机会在抽奖中匹配目标
- 成功时情愫值+10，获得 20 币奖励

### 多群支持
配置中用逗号分隔多个群号，可同时在多个群运行，数据独立管理。

### 防撤回功能
监控指定 QQ 的消息，被撤回时自动复原。

### 排名系统
统计群内"带走老婆"（情愫值≥阈值）的次数排名。

## 🗄️ 数据库

自动创建以下表：
- `users` - 用户信息
- `logs` - 抽奖记录
- `coin_log` - 币日志
- `wish` - 许愿信息

## 📁 文件说明

| 文件 | 说明 |
|------|------|
| main.py | AstrBot 插件入口 |
| wife_handler.py | 核心业务逻辑 |
| config.py | 配置管理 |
| database.py | 数据库操作 |
| _conf_schema.json | 配置 Schema |
| metadata.yaml | 插件元数据 |

## ⚡ 性能

- 单次抽奖响应：< 1秒
- 数据库查询：< 100ms
- 支持并发：5+ 用户同时操作

## 🐛 常见问题

### Q: 如何修改抽奖指令？
A: 在管理面板中修改 `lottery` 配置项（逗号分隔多个指令）。

### Q: 如何修改提示文本？
A: 在管理面板中修改对应的消息配置项（如 `lotteryOut`、`dataOut` 等）。

### Q: 怎样支持多个群？
A: 在 `target_group` 配置项中用逗号分隔群号，如 `123456,789012,345678`。

### Q: 防撤回功能如何使用？
A: 在 `anti_recall_qq` 中填入要监控的 QQ 号（逗号分隔），这些 QQ 的消息被撤回时会自动复原。

### Q: 数据库连接失败怎么办？
A: 检查 MySQL 是否运行，确认数据库配置正确（host、user、password、db_name）。

## 📄 许可证

MIT License
